import asyncio
import time
from uuid import uuid4

import httpx
import pytest
from fastapi import HTTPException

from easyquery.api import app
from easyquery.identity.auth import internal_user_id, require_identity, trusted_issuers
from easyquery.identity.odn import odn_config, validate_odn_ticket
from easyquery.identity.oidc import VerifiedToken


def _identity(issuer: str = "https://id.example", subject: str = "user-1") -> VerifiedToken:
    return VerifiedToken(
        issuer=issuer,
        subject=subject,
        external_id="",
        email=None,
        email_verified=False,
        name=None,
    )


def test_internal_user_id_is_stable_and_issuer_scoped() -> None:
    assert internal_user_id(_identity()) == internal_user_id(_identity())
    assert internal_user_id(_identity()) != internal_user_id(_identity(subject="user-2"))
    assert internal_user_id(_identity()) != internal_user_id(
        _identity(issuer="https://other.example")
    )


def test_oidc_configuration_rejects_invalid_json(monkeypatch: pytest.MonkeyPatch) -> None:
    trusted_issuers.cache_clear()
    monkeypatch.setenv("EASYQUERY_OIDC_ISSUERS", "{")
    with pytest.raises(RuntimeError, match="valid JSON"):
        trusted_issuers()
    trusted_issuers.cache_clear()


def test_api_requires_bearer_authentication() -> None:
    async def request() -> httpx.Response:
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
            return await client.get("/api/me")

    response = asyncio.run(request())
    assert response.status_code == 401


def test_api_me_returns_verified_identity() -> None:
    app.dependency_overrides[require_identity] = lambda: _identity()

    async def request() -> httpx.Response:
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
            return await client.get("/api/me")

    try:
        response = asyncio.run(request())
    finally:
        app.dependency_overrides.clear()
    assert response.status_code == 200
    assert response.json()["id"] == str(internal_user_id(_identity()))


def test_odn_ticket_validation_fails_closed(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("EASYQUERY_ODN_SSO_ORIGIN", "https://odn.example")
    monkeypatch.setenv("EASYQUERY_ODN_SSO_CLIENT_SECRET", "s" * 48)
    tenant_id, user_id = uuid4(), uuid4()
    status = [200]
    original_client = httpx.Client

    def handle(request: httpx.Request) -> httpx.Response:
        assert str(request.url) == "https://odn.example/auth/ide/validate"
        assert request.headers["authorization"] == "Bearer " + "s" * 48
        return httpx.Response(
            status[0],
            json={
                "tenant_id": str(tenant_id),
                "user_id": str(user_id),
                "nonce": "n" * 43,
                "expires_at": int(time.time()) + 600,
                "email": None,
                "email_verified": False,
                "name": None,
            },
        )

    monkeypatch.setattr(
        "easyquery.identity.odn.httpx.Client",
        lambda **kwargs: original_client(transport=httpx.MockTransport(handle), **kwargs),
    )
    identity, nonce, _ = validate_odn_ticket("ticket", "v" * 64)
    assert identity.issuer == "https://odn.example/ide-sso"
    assert identity.subject == f"{tenant_id}:{user_id}"
    assert nonce == "n" * 43
    for remote_status, expected in ((401, 401), (403, 401), (503, 503)):
        status[0] = remote_status
        with pytest.raises(HTTPException) as error:
            validate_odn_ticket("ticket", "v" * 64)
        assert error.value.status_code == expected


@pytest.mark.parametrize(
    "origin",
    ["http://odn.example", "https://user:password@odn.example", "https://odn.example/path"],
)
def test_odn_config_rejects_unsafe_origins(monkeypatch: pytest.MonkeyPatch, origin: str) -> None:
    monkeypatch.setenv("EASYQUERY_ODN_SSO_ORIGIN", origin)
    monkeypatch.setenv("EASYQUERY_ODN_SSO_CLIENT_SECRET", "s" * 48)
    with pytest.raises(HTTPException) as error:
        odn_config()
    assert error.value.status_code == 503
