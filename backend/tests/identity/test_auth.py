import asyncio

import httpx
import pytest

from easyquery.api import app
from easyquery.identity.auth import internal_user_id, require_identity, trusted_issuers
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
