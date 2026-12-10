"""HTTP bearer authentication and stable internal user identifiers."""

import json
import os
from functools import lru_cache
from hashlib import sha256
from urllib.parse import urlsplit
from uuid import UUID, uuid5

from fastapi import Cookie, Header, HTTPException, Request
from psycopg import Error as PsycopgError
from psycopg_pool import ConnectionPool, PoolTimeout

from easyquery.identity.odn import validate_odn_ticket
from easyquery.identity.oidc import InvalidToken, TokenVerifier, TrustedIssuers, VerifiedToken

_USER_NAMESPACE = UUID("6711e4df-9519-4953-8ceb-640a91134f83")


@lru_cache(maxsize=1)
def trusted_issuers() -> TrustedIssuers:
    """Load explicitly trusted OIDC issuers from deployment configuration."""
    raw = os.environ.get("EASYQUERY_OIDC_ISSUERS", "")
    try:
        config = json.loads(raw) if raw else {}
    except json.JSONDecodeError:
        raise RuntimeError("EASYQUERY_OIDC_ISSUERS must be valid JSON") from None
    if not isinstance(config, dict):
        raise TypeError("EASYQUERY_OIDC_ISSUERS must be a JSON object")
    verifiers = {}
    for issuer, values in config.items():
        if not isinstance(issuer, str) or not isinstance(values, dict):
            raise TypeError("each OIDC issuer must map to an object")
        if not issuer:
            raise ValueError("OIDC issuer must not be empty")
        jwks_url = values.get("jwks_url")
        audience = values.get("audience")
        tenant_claim = values.get("tenant_claim", "")
        if (
            not isinstance(jwks_url, str)
            or not jwks_url
            or not isinstance(audience, str)
            or not audience
        ):
            raise RuntimeError("OIDC issuer requires non-empty jwks_url and audience")
        if not isinstance(tenant_claim, str):
            raise TypeError("OIDC tenant_claim must be a string")
        verifiers[issuer] = TokenVerifier(
            issuer=issuer,
            jwks_url=jwks_url,
            audience=audience,
            tenant_claim=tenant_claim,
            tenant_claim_required=bool(tenant_claim),
        )
    return TrustedIssuers(verifiers)


def internal_user_id(identity: VerifiedToken) -> UUID:
    """Derive a stable non-reversible internal ID from a verified issuer/subject pair."""
    return uuid5(_USER_NAMESPACE, f"{identity.issuer}\x00{identity.subject}")


def oidc_login_config(issuer: str) -> dict[str, str]:
    try:
        configured = json.loads(os.environ["EASYQUERY_OIDC_ISSUERS"])
    except (KeyError, json.JSONDecodeError):
        raise HTTPException(status_code=503, detail="Identity provider is not configured") from None
    if not isinstance(configured, dict):
        raise HTTPException(status_code=503, detail="Identity provider is not configured")
    values = configured.get(issuer)
    if not isinstance(values, dict):
        raise HTTPException(status_code=404, detail="Identity provider is not configured")
    required = ("authorization_endpoint", "token_endpoint", "client_id", "redirect_uri")
    if any(not isinstance(values.get(key), str) or not values[key] for key in required):
        raise HTTPException(status_code=503, detail="OIDC browser login is not configured")
    config = {key: values[key] for key in required}
    for key in ("authorization_endpoint", "token_endpoint", "redirect_uri"):
        parsed = urlsplit(config[key])
        is_loopback = parsed.hostname in {"localhost", "127.0.0.1", "::1"}
        if (
            (parsed.scheme != "https" and not (parsed.scheme == "http" and is_loopback))
            or not parsed.hostname
            or parsed.username
            or parsed.password
            or parsed.fragment
        ):
            raise HTTPException(
                status_code=503, detail="OIDC endpoints must use HTTPS (except local development)"
            )
    optional_secret = values.get("client_secret", "")
    if not isinstance(optional_secret, str):
        raise HTTPException(status_code=503, detail="OIDC browser login is not configured")
    config["client_secret"] = optional_secret
    return config


def require_identity(
    request: Request,
    authorization: str | None = Header(default=None),
    session_cookie: str | None = Cookie(default=None, alias="easyquery_session"),
) -> VerifiedToken:
    if authorization:
        scheme, separator, token = authorization.partition(" ")
        if scheme.lower() != "bearer" or not separator or not token.strip():
            raise HTTPException(status_code=401, detail="Bearer authentication required")
        try:
            return trusted_issuers().verify(token.strip())
        except (RuntimeError, TypeError, ValueError):
            raise HTTPException(
                status_code=503, detail="Identity provider is not configured"
            ) from None
        except InvalidToken:
            raise HTTPException(status_code=401, detail="Invalid bearer token") from None
    if not session_cookie:
        raise HTTPException(status_code=401, detail="Authentication required")
    try:
        pool: ConnectionPool | None = getattr(request.app.state, "database_pool", None)
        if pool is None:
            raise HTTPException(status_code=503, detail="Application database is not configured")
        with pool.connection(timeout=5) as conn:
            row = conn.execute(
                """
                SELECT issuer, subject, external_id, email, email_verified, name, odn_ticket, odn_verifier
                FROM easyquery.browser_sessions
                WHERE session_hash = %s AND expires_at > now() AND revoked_at IS NULL
                """,
                (sha256(session_cookie.encode("ascii")).digest(),),
            ).fetchone()
    except HTTPException:
        raise
    except (PsycopgError, PoolTimeout, UnicodeEncodeError):
        raise HTTPException(status_code=503, detail="Session service is unavailable") from None
    if row is None:
        raise HTTPException(status_code=401, detail="Session is invalid or expired")
    issuer, subject, external_id, email, email_verified, name, odn_ticket, odn_verifier = row
    if odn_ticket is not None:
        if not isinstance(odn_ticket, str) or not isinstance(odn_verifier, str):
            raise HTTPException(status_code=503, detail="Session service is unavailable")
        identity, _, _ = validate_odn_ticket(odn_ticket, odn_verifier)
        if identity.issuer != issuer or identity.subject != subject:
            raise HTTPException(status_code=401, detail="ODN authorization is no longer valid")
        request.state.odn_ticket = odn_ticket
        request.state.odn_verifier = odn_verifier
        return identity
    return VerifiedToken(
        issuer=issuer,
        subject=subject,
        external_id=external_id,
        email=email,
        email_verified=email_verified,
        name=name,
    )
