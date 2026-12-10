"""ODN-backed IDE sessions, revalidated against ODN on every request."""

import logging
import os
import re
import time
from urllib.parse import urlsplit
from uuid import UUID

import httpx
from fastapi import HTTPException
from pydantic import BaseModel, ConfigDict, ValidationError

from easyquery.identity.oidc import VerifiedToken

_LOG = logging.getLogger(__name__)


class ODNIdentity(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)

    tenant_id: str
    user_id: str
    nonce: str
    expires_at: int
    email: str | None
    email_verified: bool
    name: str | None


def odn_config() -> tuple[str, str]:
    origin = os.environ.get("EASYQUERY_ODN_SSO_ORIGIN", "").rstrip("/")
    secret = os.environ.get("EASYQUERY_ODN_SSO_CLIENT_SECRET", "")
    parsed = urlsplit(origin)
    try:
        _ = parsed.port
    except ValueError:
        raise HTTPException(status_code=503, detail="ODN sign-in is not configured") from None
    loopback = parsed.hostname in {"localhost", "127.0.0.1", "::1"}
    if (
        not parsed.hostname
        or (parsed.scheme != "https" and not (parsed.scheme == "http" and loopback))
        or parsed.username
        or parsed.password
        or parsed.path
        or parsed.query
        or parsed.fragment
        or len(secret) < 32
        or not secret.isascii()
        or not re.fullmatch(r"[A-Za-z0-9_-]+", secret)
    ):
        raise HTTPException(status_code=503, detail="ODN sign-in is not configured")
    return origin, secret


def validate_odn_ticket(ticket: str, verifier: str) -> tuple[VerifiedToken, str, int]:
    origin, secret = odn_config()
    try:
        with httpx.Client(timeout=10, follow_redirects=False) as client:
            response = client.post(
                origin + "/auth/ide/validate",
                headers={"Authorization": "Bearer " + secret},
                json={"ticket": ticket, "verifier": verifier},
            )
        if response.status_code in {401, 403}:
            raise HTTPException(status_code=401, detail="ODN authorization is no longer valid")
        response.raise_for_status()
        data = ODNIdentity.model_validate(response.json())
        tenant_id = UUID(data.tenant_id)
        user_id = UUID(data.user_id)
        if data.expires_at <= int(time.time()) or not re.fullmatch(
            r"[A-Za-z0-9_-]{32,128}", data.nonce
        ):
            raise ValueError("invalid identity response")
    except HTTPException:
        raise
    except (httpx.HTTPError, ValidationError, ValueError) as exc:
        _LOG.warning("ODN authorization unavailable or invalid: %s", type(exc).__name__)
        raise HTTPException(status_code=503, detail="ODN authorization is unavailable") from None
    return (
        VerifiedToken(
            issuer=origin + "/ide-sso",
            subject=f"{tenant_id}:{user_id}",
            external_id="",
            email=data.email,
            email_verified=data.email_verified,
            name=data.name,
        ),
        data.nonce,
        data.expires_at,
    )
