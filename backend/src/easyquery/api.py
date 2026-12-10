"""HTTP API for health and authenticated tenant discovery."""

import base64
import csv
import io
import json
import logging
import os
import re
import secrets
import time
from collections.abc import AsyncIterator, Iterator
from contextlib import asynccontextmanager
from datetime import datetime
from hashlib import sha256
from itertools import chain
from typing import Annotated, Any, Literal
from urllib.parse import urlencode
from uuid import UUID, uuid4

import httpx
import psycopg
from cryptography.exceptions import InvalidTag
from fastapi import Cookie, Depends, FastAPI, HTTPException, Path, Query, Request, Response
from fastapi.responses import JSONResponse, RedirectResponse, StreamingResponse
from psycopg.types.json import Jsonb
from psycopg_pool import ConnectionPool, PoolTimeout
from pydantic import BaseModel, ConfigDict, Field, SecretStr, model_validator

from easyquery.egress import DestinationError, approved_addresses, canonical_host
from easyquery.identity.auth import (
    internal_user_id,
    oidc_login_config,
    require_identity,
    trusted_issuers,
)
from easyquery.identity.odn import odn_config, validate_odn_ticket
from easyquery.identity.oidc import InvalidToken, VerifiedToken
from easyquery.policy import SqlPolicy
from easyquery.results import ResultStore, ResultStoreError, configured_result_store
from easyquery.secrets import (
    EncryptedSecret,
    SecretContext,
    configured_secret_keys,
)
from easyquery.tenancy import (
    TenantAccessDenied,
    TenantContext,
    membership_transaction,
    tenant_transaction,
)


class ConnectionCreate(BaseModel):
    model_config = ConfigDict(extra="forbid")

    name: str = Field(min_length=1, max_length=120)
    dialect: Literal["postgres", "bigquery"]
    host: str | None = Field(default=None, max_length=253)
    port: int | None = Field(default=None, ge=1, le=65535)
    username: str | None = Field(default=None, max_length=256)
    database_name: str | None = Field(default=None, max_length=256)
    allowed_objects: list[str] = Field(default_factory=list, max_length=500)
    project_id: str | None = Field(default=None, max_length=128)
    billing_project: str | None = Field(default=None, max_length=128)
    location: str | None = Field(default=None, max_length=128)
    datasets: list[str] = Field(default_factory=list, max_length=100)
    secret: SecretStr | None = Field(default=None, min_length=1, max_length=16384)

    @model_validator(mode="after")
    def validate_dialect_fields(self) -> "ConnectionCreate":
        self.name = self.name.strip()
        if not self.name:
            raise ValueError("connection name must not be empty")
        if self.dialect == "postgres":
            if not all((self.host, self.port, self.username, self.database_name, self.secret)):
                raise ValueError(
                    "PostgreSQL requires host, port, username, database name, and password"
                )
            if any((self.project_id, self.billing_project, self.location, self.datasets)):
                raise ValueError("BigQuery settings cannot be used for PostgreSQL")
            if not self.allowed_objects or any(
                not re.fullmatch(r"[A-Za-z_][A-Za-z0-9_$]*\.(?:[A-Za-z_][A-Za-z0-9_$]*|\*)", item)
                for item in self.allowed_objects
            ):
                raise ValueError("PostgreSQL requires schema.table object allowlists")
        else:
            if not all((self.project_id, self.billing_project, self.location, self.datasets)):
                raise ValueError(
                    "BigQuery requires project, billing project, location, and allowed datasets"
                )
            if any((self.host, self.port, self.username, self.database_name)):
                raise ValueError("PostgreSQL settings cannot be used for BigQuery")
            if self.secret is not None:
                try:
                    credential = json.loads(self.secret.get_secret_value())
                except json.JSONDecodeError:
                    raise ValueError(
                        "BigQuery secret must be a service account JSON document"
                    ) from None
                if not isinstance(credential, dict) or credential.get("type") != "service_account":
                    raise ValueError("BigQuery secret must be service account credentials")
            if any(not re.fullmatch(r"[A-Za-z0-9_-]+", dataset) for dataset in self.datasets):
                raise ValueError("BigQuery dataset names must be plain identifiers")
            if self.allowed_objects:
                raise ValueError("Use BigQuery datasets instead of PostgreSQL object allowlists")
        return self


class ConnectionView(BaseModel):
    id: UUID
    name: str
    dialect: Literal["postgres", "bigquery"]
    host: str | None
    port: int | None
    username: str | None
    database_name: str | None
    options: dict[str, object]


class ConnectionSecretUpdate(BaseModel):
    model_config = ConfigDict(extra="forbid")

    secret: SecretStr = Field(min_length=1, max_length=16384)


class QueryCreate(BaseModel):
    model_config = ConfigDict(extra="forbid")

    connection_id: UUID
    sql: str = Field(min_length=1, max_length=100_000)
    idempotency_key: str = Field(min_length=1, max_length=200)


class QueryView(BaseModel):
    id: UUID
    status: str
    error_code: str | None = None


@asynccontextmanager
async def lifespan(application: FastAPI) -> AsyncIterator[None]:
    url = os.environ.get("EASYQUERY_DATABASE_URL")
    pool = ConnectionPool(conninfo=url, min_size=1, max_size=10, open=False) if url else None
    application.state.database_pool = pool
    if pool is not None:
        pool.open(wait=True, timeout=10)
    try:
        yield
    finally:
        if pool is not None:
            pool.close()


app = FastAPI(title="EasyQuery Database IDE", lifespan=lifespan)
_LOG = logging.getLogger("easyquery.api")
_BROWSER_SESSION_SECONDS = 12 * 60 * 60


@app.middleware("http")
async def protect_cookie_mutations(request: Request, call_next: Any) -> Response:
    if request.method in {"POST", "PUT", "PATCH", "DELETE"} and request.cookies.get(
        "easyquery_session"
    ):
        origin = request.headers.get("origin", "").rstrip("/")
        public_origin = os.environ.get("EASYQUERY_PUBLIC_ORIGIN", "").rstrip("/")
        if not origin or not public_origin or not secrets.compare_digest(origin, public_origin):
            return JSONResponse(
                status_code=403, content={"detail": "Request origin is not allowed"}
            )
    response: Response = await call_next(request)
    return response


def database_connection(request: Request) -> Iterator[psycopg.Connection[tuple[Any, ...]]]:
    pool: ConnectionPool | None = getattr(request.app.state, "database_pool", None)
    if pool is None:
        raise HTTPException(status_code=503, detail="Application database is not configured")
    try:
        with pool.connection(timeout=5) as conn:
            yield conn
    except (psycopg.Error, PoolTimeout):
        raise HTTPException(status_code=503, detail="Application database is unavailable") from None


@app.get("/healthz")
def health() -> dict[str, str]:
    return {"status": "ok"}


@app.get("/readyz")
def ready(request: Request) -> dict[str, str]:
    pool: ConnectionPool | None = getattr(request.app.state, "database_pool", None)
    if pool is None:
        raise HTTPException(status_code=503, detail="Application database is not configured")
    try:
        with pool.connection(timeout=5) as conn:
            conn.execute("SELECT 1")
    except (psycopg.Error, PoolTimeout):
        raise HTTPException(status_code=503, detail="Application database is unavailable") from None
    return {"status": "ready"}


@app.get("/auth/oidc/start")
def start_oidc_login(
    issuer: Annotated[str, Query(min_length=1, max_length=2048)],
    conn: Annotated[psycopg.Connection[tuple[Any, ...]], Depends(database_connection)],
) -> RedirectResponse:
    config = oidc_login_config(issuer)
    state = secrets.token_urlsafe(32)
    nonce = secrets.token_urlsafe(32)
    verifier = secrets.token_urlsafe(48)
    with conn.transaction():
        conn.execute("DELETE FROM easyquery.oidc_login_transactions WHERE expires_at <= now()")
        active = conn.execute(
            "SELECT count(*) FROM easyquery.oidc_login_transactions WHERE expires_at > now()"
        ).fetchone()
        if active is None or active[0] >= 10_000:
            raise HTTPException(status_code=503, detail="OIDC login capacity is unavailable")
        conn.execute(
            """
            INSERT INTO easyquery.oidc_login_transactions
                (state_hash, issuer, nonce, code_verifier, expires_at)
            VALUES (%s, %s, %s, %s, now() + interval '5 minutes')
            """,
            (sha256(state.encode("ascii")).digest(), issuer, nonce, verifier),
        )
    challenge = (
        base64.urlsafe_b64encode(sha256(verifier.encode("ascii")).digest())
        .rstrip(b"=")
        .decode("ascii")
    )
    query = urlencode(
        {
            "response_type": "code",
            "client_id": config["client_id"],
            "redirect_uri": config["redirect_uri"],
            "scope": "openid email profile",
            "state": state,
            "nonce": nonce,
            "code_challenge": challenge,
            "code_challenge_method": "S256",
        }
    )
    separator = "&" if "?" in config["authorization_endpoint"] else "?"
    response = RedirectResponse(
        config["authorization_endpoint"] + separator + query, status_code=302
    )
    response.set_cookie(
        "__Host-easyquery-oidc-" + sha256(state.encode("ascii")).hexdigest(),
        state,
        max_age=300,
        httponly=True,
        secure=True,
        samesite="lax",
        path="/",
    )
    return response


@app.get("/auth/odn/start")
def start_odn_login(
    conn: Annotated[psycopg.Connection[tuple[Any, ...]], Depends(database_connection)],
) -> RedirectResponse:
    origin, _ = odn_config()
    state = secrets.token_urlsafe(32)
    nonce = secrets.token_urlsafe(32)
    verifier = secrets.token_urlsafe(48)
    state_hash = sha256(state.encode("ascii")).digest()
    with conn.transaction():
        conn.execute("DELETE FROM easyquery.oidc_login_transactions WHERE expires_at <= now()")
        active = conn.execute(
            "SELECT count(*) FROM easyquery.oidc_login_transactions WHERE expires_at > now()"
        ).fetchone()
        if active is None or active[0] >= 10_000:
            raise HTTPException(status_code=503, detail="Login capacity is unavailable")
        conn.execute(
            """
            INSERT INTO easyquery.oidc_login_transactions
                (state_hash, issuer, nonce, code_verifier, expires_at)
            VALUES (%s, %s, %s, %s, now() + interval '5 minutes')
            """,
            (state_hash, origin + "/ide-sso", nonce, verifier),
        )
    challenge = base64.urlsafe_b64encode(sha256(verifier.encode("ascii")).digest()).rstrip(b"=")
    response = RedirectResponse(
        origin
        + "/auth/ide?"
        + urlencode({"state": state, "nonce": nonce, "challenge": challenge.decode("ascii")}),
        status_code=302,
    )
    response.set_cookie(
        "__Host-easyquery-odn-" + state_hash.hex(),
        state,
        max_age=300,
        httponly=True,
        secure=True,
        samesite="lax",
        path="/",
    )
    response.headers["Cache-Control"] = "no-store"
    response.headers["Referrer-Policy"] = "no-referrer"
    return response


@app.get("/auth/odn/callback")
def complete_odn_login(
    ticket: Annotated[str, Query(min_length=1, max_length=16384, pattern=r"^[A-Za-z0-9_-]+$")],
    state: Annotated[str, Query(min_length=32, max_length=128, pattern=r"^[A-Za-z0-9_-]+$")],
    request: Request,
    conn: Annotated[psycopg.Connection[tuple[Any, ...]], Depends(database_connection)],
) -> RedirectResponse:
    state_hash = sha256(state.encode("ascii")).digest()
    cookie_name = "__Host-easyquery-odn-" + state_hash.hex()
    if request.cookies.get(cookie_name) != state:
        raise HTTPException(status_code=400, detail="Login state is invalid or expired")
    with conn.transaction():
        transaction = conn.execute(
            """
            DELETE FROM easyquery.oidc_login_transactions
            WHERE state_hash = %s AND expires_at > now()
            RETURNING issuer, nonce, code_verifier
            """,
            (state_hash,),
        ).fetchone()
    if transaction is None:
        raise HTTPException(status_code=400, detail="Login state is invalid or expired")
    issuer, nonce, verifier = transaction
    identity, actual_nonce, expires_at = validate_odn_ticket(ticket, verifier)
    if identity.issuer != issuer or not secrets.compare_digest(actual_nonce, nonce):
        raise HTTPException(status_code=401, detail="ODN authorization does not match login")
    user_id = internal_user_id(identity)
    with membership_transaction(conn, user_id) as scoped:
        membership = scoped.execute("SELECT id FROM easyquery.organizations LIMIT 1").fetchone()
    if membership is None:
        raise HTTPException(status_code=403, detail="IDE organization membership required")
    max_age = min(_BROWSER_SESSION_SECONDS, expires_at - int(time.time()))
    if max_age <= 0:
        raise HTTPException(status_code=401, detail="ODN authorization has expired")
    raw_session = secrets.token_urlsafe(32)
    with conn.transaction():
        conn.execute(
            "DELETE FROM easyquery.browser_sessions WHERE expires_at <= now() OR revoked_at IS NOT NULL"
        )
        conn.execute(
            """
            INSERT INTO easyquery.browser_sessions
                (session_hash, issuer, subject, user_id, external_id, email, email_verified, name,
                 expires_at, odn_ticket, odn_verifier)
            VALUES (%s, %s, %s, %s, %s, %s, %s, %s,
                    now() + make_interval(secs => %s), %s, %s)
            """,
            (
                sha256(raw_session.encode("ascii")).digest(),
                identity.issuer,
                identity.subject,
                user_id,
                identity.external_id,
                identity.email,
                identity.email_verified,
                identity.name,
                max_age,
                ticket,
                verifier,
            ),
        )
    response = RedirectResponse("/", status_code=303)
    response.set_cookie(
        "easyquery_session",
        raw_session,
        max_age=max_age,
        httponly=True,
        secure=True,
        samesite="lax",
        path="/",
    )
    response.delete_cookie(cookie_name, path="/", httponly=True, secure=True, samesite="lax")
    response.headers["Cache-Control"] = "no-store"
    response.headers["Referrer-Policy"] = "no-referrer"
    return response


@app.get("/auth/oidc/callback")
async def complete_oidc_login(
    code: Annotated[str, Query(min_length=1, max_length=4096)],
    state: Annotated[str, Query(min_length=20, max_length=256)],
    request: Request,
    conn: Annotated[psycopg.Connection[tuple[Any, ...]], Depends(database_connection)],
) -> RedirectResponse:
    try:
        state_hash = sha256(state.encode("ascii")).digest()
    except UnicodeEncodeError:
        raise HTTPException(status_code=400, detail="OIDC state is invalid") from None
    cookie_name = "__Host-easyquery-oidc-" + state_hash.hex()
    if request.cookies.get(cookie_name) != state:
        raise HTTPException(status_code=400, detail="OIDC state is invalid or expired")
    with conn.transaction():
        transaction = conn.execute(
            """
                DELETE FROM easyquery.oidc_login_transactions
                WHERE state_hash = %s AND expires_at > now()
                RETURNING issuer, nonce, code_verifier
            """,
            (state_hash,),
        ).fetchone()
    if transaction is None:
        raise HTTPException(status_code=400, detail="OIDC state is invalid or expired")
    issuer, nonce, verifier = transaction
    config = oidc_login_config(issuer)
    form = {
        "grant_type": "authorization_code",
        "code": code,
        "redirect_uri": config["redirect_uri"],
        "client_id": config["client_id"],
        "code_verifier": verifier,
    }
    if config["client_secret"]:
        form["client_secret"] = config["client_secret"]
    try:
        async with httpx.AsyncClient(timeout=10, follow_redirects=False) as client:
            token_response = await client.post(config["token_endpoint"], data=form)
            token_response.raise_for_status()
            token_data = token_response.json()
    except (httpx.HTTPError, ValueError) as exc:
        _LOG.warning("OIDC token exchange failed: %s", type(exc).__name__)
        raise HTTPException(
            status_code=502, detail="Identity provider token exchange failed"
        ) from None
    if not isinstance(token_data, dict) or not isinstance(token_data.get("id_token"), str):
        raise HTTPException(
            status_code=502, detail="Identity provider returned an invalid response"
        )
    try:
        identity = trusted_issuers().verify(token_data["id_token"], expected_nonce=nonce)
    except (RuntimeError, TypeError, ValueError):
        raise HTTPException(status_code=503, detail="Identity provider is not configured") from None
    except InvalidToken:
        raise HTTPException(status_code=401, detail="Identity provider token is invalid") from None
    if identity.issuer != issuer:
        raise HTTPException(status_code=401, detail="Identity provider issuer does not match login")

    raw_session = secrets.token_urlsafe(32)
    with conn.transaction():
        conn.execute(
            "DELETE FROM easyquery.browser_sessions WHERE expires_at <= now() OR revoked_at IS NOT NULL"
        )
        conn.execute(
            """
            INSERT INTO easyquery.browser_sessions
                (session_hash, issuer, subject, user_id, external_id, email,
                 email_verified, name, expires_at)
            VALUES (%s, %s, %s, %s, %s, %s, %s, %s,
                    now() + make_interval(secs => %s))
            """,
            (
                sha256(raw_session.encode("ascii")).digest(),
                identity.issuer,
                identity.subject,
                internal_user_id(identity),
                identity.external_id,
                identity.email,
                identity.email_verified,
                identity.name,
                _BROWSER_SESSION_SECONDS,
            ),
        )
    response = RedirectResponse("/", status_code=303)
    response.set_cookie(
        "easyquery_session",
        raw_session,
        max_age=_BROWSER_SESSION_SECONDS,
        httponly=True,
        secure=True,
        samesite="lax",
        path="/",
    )
    response.delete_cookie(cookie_name, path="/", httponly=True, secure=True, samesite="lax")
    return response


@app.get("/auth/session")
def browser_session(
    identity: Annotated[VerifiedToken, Depends(require_identity)],
) -> dict[str, object]:
    return {
        "id": str(internal_user_id(identity)),
        "issuer": identity.issuer,
        "email": identity.email,
        "email_verified": identity.email_verified,
        "name": identity.name,
    }


@app.get("/auth/preview", status_code=204)
def preview_access(
    identity: Annotated[VerifiedToken, Depends(require_identity)],
    conn: Annotated[psycopg.Connection[tuple[Any, ...]], Depends(database_connection)],
) -> Response:
    with membership_transaction(conn, internal_user_id(identity)) as scoped:
        membership = scoped.execute("SELECT id FROM easyquery.organizations LIMIT 1").fetchone()
    if membership is None:
        raise HTTPException(status_code=403, detail="IDE organization membership required")
    return Response(status_code=204, headers={"Cache-Control": "no-store"})


@app.post("/auth/logout", status_code=204)
def logout(
    conn: Annotated[psycopg.Connection[tuple[Any, ...]], Depends(database_connection)],
    session_cookie: Annotated[str | None, Cookie(alias="easyquery_session")] = None,
) -> Response:
    if session_cookie:
        with conn.transaction():
            conn.execute(
                "DELETE FROM easyquery.browser_sessions WHERE session_hash = %s",
                (sha256(session_cookie.encode("ascii", errors="ignore")).digest(),),
            )
    response = Response(status_code=204)
    response.delete_cookie(
        "easyquery_session", path="/", httponly=True, secure=True, samesite="lax"
    )
    return response


@app.get("/api/me")
def me(identity: Annotated[VerifiedToken, Depends(require_identity)]) -> dict[str, object]:
    return {
        "id": str(internal_user_id(identity)),
        "issuer": identity.issuer,
        "subject": identity.subject,
        "email": identity.email,
        "email_verified": identity.email_verified,
        "name": identity.name,
    }


@app.get("/api/organizations")
def list_organizations(
    identity: Annotated[VerifiedToken, Depends(require_identity)],
    conn: Annotated[psycopg.Connection[tuple[Any, ...]], Depends(database_connection)],
) -> list[dict[str, str]]:
    with membership_transaction(conn, internal_user_id(identity)) as scoped:
        rows = scoped.execute(
            """
            SELECT o.id, o.name, m.role
            FROM easyquery.memberships m
            JOIN easyquery.organizations o ON o.id = m.tenant_id
            WHERE m.active ORDER BY o.name, o.id
            """
        ).fetchall()
    return [{"id": str(row[0]), "name": row[1], "role": row[2]} for row in rows]


@app.get("/api/organizations/{tenant_id}")
def organization(
    tenant_id: Annotated[UUID, Path()],
    identity: Annotated[VerifiedToken, Depends(require_identity)],
    conn: Annotated[psycopg.Connection[tuple[Any, ...]], Depends(database_connection)],
) -> dict[str, str]:
    context = TenantContext(tenant_id=tenant_id, user_id=internal_user_id(identity))
    try:
        with tenant_transaction(conn, context) as scoped:
            row = scoped.execute(
                """
                SELECT o.id, o.name, m.role
                FROM easyquery.organizations o
                JOIN easyquery.memberships m ON m.tenant_id = o.id
                WHERE o.id = %s AND m.user_id = %s AND m.active
                """,
                (tenant_id, context.user_id),
            ).fetchone()
    except TenantAccessDenied:
        raise HTTPException(
            status_code=403, detail="Active organization membership required"
        ) from None
    if row is None:
        raise HTTPException(status_code=404, detail="Organization not found")
    return {"id": str(row[0]), "name": row[1], "role": row[2]}


def _tenant_context(tenant_id: UUID, identity: VerifiedToken) -> TenantContext:
    return TenantContext(tenant_id=tenant_id, user_id=internal_user_id(identity))


def _result_store() -> ResultStore:
    try:
        return configured_result_store()
    except (RuntimeError, TypeError, ValueError):
        raise HTTPException(
            status_code=503,
            detail="Result storage or encryption is not configured",
        ) from None


def _approved_host(host: str, port: int) -> str:
    try:
        normalized_host = canonical_host(host)
        approved_addresses(
            normalized_host,
            port,
            os.environ.get("EASYQUERY_ALLOWED_DATABASE_ENDPOINTS", ""),
            os.environ.get("EASYQUERY_ALLOWED_DATABASE_CIDRS", ""),
            "database",
        )
    except DestinationError:
        raise HTTPException(
            status_code=403, detail="Database destination is not approved"
        ) from None
    except ValueError:
        raise HTTPException(status_code=422, detail="Database host is invalid") from None
    return normalized_host


@app.get(
    "/api/organizations/{tenant_id}/connections",
    response_model=list[ConnectionView],
)
def list_connections(
    tenant_id: Annotated[UUID, Path()],
    identity: Annotated[VerifiedToken, Depends(require_identity)],
    conn: Annotated[psycopg.Connection[tuple[object, ...]], Depends(database_connection)],
    limit: Annotated[int, Query(ge=1, le=200)] = 100,
) -> list[ConnectionView]:
    context = _tenant_context(tenant_id, identity)
    try:
        with tenant_transaction(conn, context) as scoped:
            rows = scoped.execute(
                """
                SELECT id, name, dialect, host, port, username, database_name, options
                FROM easyquery.connection_profiles
                ORDER BY name, id LIMIT %s
                """,
                (limit,),
            ).fetchall()
    except TenantAccessDenied:
        raise HTTPException(
            status_code=403, detail="Active organization membership required"
        ) from None
    return [
        ConnectionView(**dict(zip(ConnectionView.model_fields, row, strict=True))) for row in rows
    ]


@app.post(
    "/api/organizations/{tenant_id}/connections",
    response_model=ConnectionView,
    status_code=201,
)
def create_connection(
    tenant_id: Annotated[UUID, Path()],
    request: ConnectionCreate,
    identity: Annotated[VerifiedToken, Depends(require_identity)],
    conn: Annotated[psycopg.Connection[tuple[Any, ...]], Depends(database_connection)],
) -> ConnectionView:
    context = _tenant_context(tenant_id, identity)
    if request.dialect == "postgres":
        if request.host is None or request.port is None:
            raise HTTPException(status_code=422, detail="PostgreSQL host and port are required")
        host = _approved_host(request.host, request.port)
    else:
        host = None
    options: dict[str, object]
    if request.dialect == "postgres":
        options = {
            "sslmode": "verify-full",
            "allowed_objects": request.allowed_objects,
        }
    else:
        options = {
            "project_id": request.project_id,
            "billing_project": request.billing_project,
            "location": request.location,
            "datasets": request.datasets,
        }
    encrypted: EncryptedSecret | None = None
    if request.secret is not None:
        try:
            keys, active_key_id = configured_secret_keys()
        except (RuntimeError, TypeError, ValueError):
            raise HTTPException(
                status_code=503, detail="Secret encryption is not configured"
            ) from None
        encrypted = keys[active_key_id].encrypt(
            request.secret.get_secret_value().encode("utf-8"),
            SecretContext(tenant_id, context.user_id, request.dialect, "database-connection"),
        )
    connection_id = uuid4()
    try:
        with tenant_transaction(conn, context) as scoped:
            row = scoped.execute(
                """
                INSERT INTO easyquery.connection_profiles
                    (id, tenant_id, owner_id, name, dialect, host, port, username,
                     database_name, options, secret_key_id, secret_wrapped_key, secret_ciphertext)
                VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
                RETURNING id, name, dialect, host, port, username, database_name, options
                """,
                (
                    connection_id,
                    tenant_id,
                    context.user_id,
                    request.name,
                    request.dialect,
                    host,
                    request.port if request.dialect == "postgres" else None,
                    request.username if request.dialect == "postgres" else None,
                    request.database_name if request.dialect == "postgres" else None,
                    Jsonb(options),
                    encrypted.key_id if encrypted else None,
                    encrypted.wrapped_key if encrypted else None,
                    encrypted.ciphertext if encrypted else None,
                ),
            ).fetchone()
    except TenantAccessDenied:
        raise HTTPException(
            status_code=403, detail="Active organization membership required"
        ) from None
    if row is None:
        raise HTTPException(status_code=500, detail="Connection profile was not created")
    return ConnectionView(**dict(zip(ConnectionView.model_fields, row, strict=True)))


@app.put(
    "/api/organizations/{tenant_id}/connections/{connection_id}/secret",
    status_code=204,
)
def replace_connection_secret(
    tenant_id: Annotated[UUID, Path()],
    connection_id: Annotated[UUID, Path()],
    request: ConnectionSecretUpdate,
    identity: Annotated[VerifiedToken, Depends(require_identity)],
    conn: Annotated[psycopg.Connection[tuple[Any, ...]], Depends(database_connection)],
) -> None:
    context = _tenant_context(tenant_id, identity)
    try:
        keys, active_key_id = configured_secret_keys()
    except (RuntimeError, TypeError, ValueError):
        raise HTTPException(status_code=503, detail="Secret encryption is not configured") from None
    try:
        with tenant_transaction(conn, context) as scoped:
            row = scoped.execute(
                "SELECT dialect FROM easyquery.connection_profiles "
                "WHERE tenant_id = %s AND id = %s",
                (tenant_id, connection_id),
            ).fetchone()
            if row is None:
                raise HTTPException(status_code=404, detail="Connection not found")
            encrypted = keys[active_key_id].encrypt(
                request.secret.get_secret_value().encode("utf-8"),
                SecretContext(tenant_id, context.user_id, row[0], "database-connection"),
            )
            updated = scoped.execute(
                """
                UPDATE easyquery.connection_profiles
                SET secret_key_id = %s, secret_wrapped_key = %s, secret_ciphertext = %s,
                    updated_at = now()
                WHERE tenant_id = %s AND id = %s
                RETURNING id
                """,
                (
                    encrypted.key_id,
                    encrypted.wrapped_key,
                    encrypted.ciphertext,
                    tenant_id,
                    connection_id,
                ),
            ).fetchone()
    except TenantAccessDenied:
        raise HTTPException(
            status_code=403, detail="Active organization membership required"
        ) from None
    if updated is None:
        raise HTTPException(status_code=404, detail="Connection not found")


@app.delete("/api/organizations/{tenant_id}/connections/{connection_id}", status_code=204)
def delete_connection(
    tenant_id: Annotated[UUID, Path()],
    connection_id: Annotated[UUID, Path()],
    identity: Annotated[VerifiedToken, Depends(require_identity)],
    conn: Annotated[psycopg.Connection[tuple[Any, ...]], Depends(database_connection)],
) -> None:
    context = _tenant_context(tenant_id, identity)
    try:
        with tenant_transaction(conn, context) as scoped:
            active = scoped.execute(
                "SELECT count(*) FROM easyquery.query_jobs WHERE connection_id = %s "
                "AND status IN ('queued', 'submitting', 'running', 'cancel_requested')",
                (connection_id,),
            ).fetchone()
            if active is not None and active[0]:
                raise HTTPException(
                    status_code=409,
                    detail={
                        "code": "connection_has_active_queries",
                        "message": "Cancel active queries before deleting this connection",
                    },
                )
            cursor = scoped.execute(
                "DELETE FROM easyquery.connection_profiles WHERE tenant_id = %s AND id = %s",
                (tenant_id, connection_id),
            )
    except TenantAccessDenied:
        raise HTTPException(
            status_code=403, detail="Active organization membership required"
        ) from None
    if cursor.rowcount == 0:
        raise HTTPException(status_code=404, detail="Connection not found")


@app.post(
    "/api/organizations/{tenant_id}/queries",
    response_model=QueryView,
    status_code=202,
)
def submit_query(
    tenant_id: Annotated[UUID, Path()],
    request: QueryCreate,
    identity: Annotated[VerifiedToken, Depends(require_identity)],
    conn: Annotated[psycopg.Connection[tuple[Any, ...]], Depends(database_connection)],
) -> QueryView:
    context = _tenant_context(tenant_id, identity)
    try:
        with tenant_transaction(conn, context) as scoped:
            profile = scoped.execute(
                "SELECT dialect, options FROM easyquery.connection_profiles "
                "WHERE tenant_id = %s AND id = %s",
                (tenant_id, request.connection_id),
            ).fetchone()
            if profile is None:
                raise HTTPException(status_code=404, detail="Connection not found")
            dialect, options = profile
            allowed_objects = options.get("allowed_objects", [])
            if dialect == "bigquery":
                allowed_objects = [
                    f"{options['project_id']}.{dataset}.*" for dataset in options["datasets"]
                ]
            decision = SqlPolicy(
                dialect=dialect,
                allowed_objects=frozenset(allowed_objects),
            ).validate(request.sql)
            if not decision.allowed:
                raise HTTPException(
                    status_code=422,
                    detail={"code": "sql_policy_denied", "message": decision.reason},
                )
            scoped.execute(
                "SELECT pg_advisory_xact_lock(hashtext(%s), hashtext(%s))",
                (str(tenant_id), str(context.user_id)),
            )
            existing = scoped.execute(
                "SELECT id, connection_id, sql_text, status, error_code "
                "FROM easyquery.query_jobs WHERE tenant_id = %s AND owner_id = %s "
                "AND idempotency_key = %s",
                (tenant_id, context.user_id, request.idempotency_key),
            ).fetchone()
            if existing is not None:
                if existing[1] != request.connection_id or existing[2] != request.sql:
                    raise HTTPException(
                        status_code=409,
                        detail={
                            "code": "idempotency_key_reused",
                            "message": "Use a new key for a different query request",
                        },
                    )
                return QueryView(id=existing[0], status=existing[3], error_code=existing[4])
            rate_limit = scoped.execute(
                """
                    INSERT INTO easyquery.tenant_user_limits
                        (tenant_id, user_id)
                    VALUES (%s, %s)
                    ON CONFLICT (tenant_id, user_id) DO UPDATE
                    SET request_count = CASE
                            WHEN easyquery.tenant_user_limits.window_started_at
                                 <= now() - interval '1 minute' THEN 1
                            ELSE easyquery.tenant_user_limits.request_count + 1
                        END,
                        window_started_at = CASE
                            WHEN easyquery.tenant_user_limits.window_started_at
                                 <= now() - interval '1 minute' THEN now()
                            ELSE easyquery.tenant_user_limits.window_started_at
                        END
                    WHERE easyquery.tenant_user_limits.window_started_at
                              <= now() - interval '1 minute'
                       OR easyquery.tenant_user_limits.request_count < 60
                    RETURNING request_count
                    """,
                (tenant_id, context.user_id),
            ).fetchone()
            if rate_limit is None:
                raise HTTPException(
                    status_code=429,
                    detail={"code": "request_rate_limit", "message": "Query request limit reached"},
                )
            quota_row = scoped.execute(
                "SELECT count(*) FROM easyquery.query_jobs "
                "WHERE owner_id = %s AND status IN "
                "('queued', 'submitting', 'running', 'cancel_requested')",
                (context.user_id,),
            ).fetchone()
            if quota_row is None:
                raise HTTPException(status_code=503, detail="Unable to evaluate query quota")
            active_count = quota_row[0]
            if active_count >= 3:
                raise HTTPException(
                    status_code=429,
                    detail={"code": "user_concurrency_limit", "message": "Too many active queries"},
                )
            scoped.execute(
                "INSERT INTO easyquery.tenant_usage (tenant_id) VALUES (%s) "
                "ON CONFLICT (tenant_id) DO NOTHING",
                (tenant_id,),
            )
            tenant_quota = scoped.execute(
                "UPDATE easyquery.tenant_usage SET active_jobs = active_jobs + 1, "
                "updated_at = now() WHERE tenant_id = %s "
                "AND active_jobs < max_active_jobs RETURNING active_jobs",
                (tenant_id,),
            ).fetchone()
            if tenant_quota is None:
                raise HTTPException(
                    status_code=429,
                    detail={
                        "code": "tenant_concurrency_limit",
                        "message": "Organization is at capacity",
                    },
                )
            job_id = uuid4()
            inserted = scoped.execute(
                """
                INSERT INTO easyquery.query_jobs
                    (id, tenant_id, owner_id, connection_id, idempotency_key,
                     sql_text, status, state)
                VALUES (%s, %s, %s, %s, %s, %s, 'queued', %s)
                ON CONFLICT (tenant_id, owner_id, idempotency_key) DO NOTHING
                RETURNING id
                """,
                (
                    job_id,
                    tenant_id,
                    context.user_id,
                    request.connection_id,
                    request.idempotency_key,
                    request.sql,
                    Jsonb(
                        {
                            "row_limit": 10_000,
                            "byte_limit": 16 * 1024 * 1024,
                            "timeout_seconds": 300,
                            "validated_tables": list(decision.tables),
                        }
                    ),
                ),
            ).fetchone()
            if inserted is None:
                scoped.execute(
                    "UPDATE easyquery.tenant_usage SET active_jobs = "
                    "GREATEST(active_jobs - 1, 0), updated_at = now() WHERE tenant_id = %s",
                    (tenant_id,),
                )
                existing = scoped.execute(
                    "SELECT id, connection_id, sql_text, status, error_code "
                    "FROM easyquery.query_jobs WHERE tenant_id = %s AND owner_id = %s "
                    "AND idempotency_key = %s",
                    (tenant_id, context.user_id, request.idempotency_key),
                ).fetchone()
                if existing is None:
                    raise HTTPException(
                        status_code=503, detail="Unable to resolve query idempotency"
                    )
                if existing[1] != request.connection_id or existing[2] != request.sql:
                    raise HTTPException(
                        status_code=409,
                        detail={
                            "code": "idempotency_key_reused",
                            "message": "Use a new key for a different query request",
                        },
                    )
                return QueryView(id=existing[0], status=existing[3], error_code=existing[4])
            scoped.execute(
                "INSERT INTO easyquery.job_claim_queue (job_id, tenant_id, owner_id) "
                "VALUES (%s, %s, %s)",
                (job_id, tenant_id, context.user_id),
            )
    except TenantAccessDenied:
        raise HTTPException(
            status_code=403, detail="Active organization membership required"
        ) from None
    return QueryView(id=job_id, status="queued")


@app.get(
    "/api/organizations/{tenant_id}/queries/{job_id}",
    response_model=QueryView,
)
def get_query(
    tenant_id: Annotated[UUID, Path()],
    job_id: Annotated[UUID, Path()],
    identity: Annotated[VerifiedToken, Depends(require_identity)],
    conn: Annotated[psycopg.Connection[tuple[Any, ...]], Depends(database_connection)],
) -> QueryView:
    context = _tenant_context(tenant_id, identity)
    try:
        with tenant_transaction(conn, context) as scoped:
            row = scoped.execute(
                "SELECT id, status, error_code FROM easyquery.query_jobs "
                "WHERE tenant_id = %s AND id = %s",
                (tenant_id, job_id),
            ).fetchone()
    except TenantAccessDenied:
        raise HTTPException(
            status_code=403, detail="Active organization membership required"
        ) from None
    if row is None:
        raise HTTPException(status_code=404, detail="Query job not found")
    return QueryView(id=row[0], status=row[1], error_code=row[2])


def _read_result_snapshot(
    tenant_id: UUID,
    job_id: UUID,
    identity: VerifiedToken,
    conn: psycopg.Connection[tuple[Any, ...]],
) -> tuple[list[dict[str, str]], list[list[object]], int, int, bool, datetime]:
    context = _tenant_context(tenant_id, identity)
    try:
        with tenant_transaction(conn, context) as scoped:
            row = scoped.execute(
                """
                SELECT s.id, s.object_key, s.schema, s.row_count, s.byte_count, s.expires_at
                FROM easyquery.result_snapshots s
                JOIN easyquery.query_jobs j ON j.tenant_id = s.tenant_id AND j.id = s.job_id
                JOIN easyquery.connection_profiles p
                  ON p.tenant_id = j.tenant_id AND p.id = j.connection_id
                WHERE s.tenant_id = %s AND s.job_id = %s AND s.expires_at > now()
                """,
                (tenant_id, job_id),
            ).fetchone()
    except TenantAccessDenied:
        raise HTTPException(
            status_code=403, detail="Active organization membership required"
        ) from None
    if row is None:
        raise HTTPException(status_code=404, detail="Result snapshot not found")
    snapshot_id, object_key, schema, row_count, byte_count, expires_at = row
    if object_key != snapshot_id.hex:
        raise HTTPException(status_code=500, detail="Result snapshot metadata is invalid")
    store = _result_store()
    try:
        payload = json.loads(store.read(snapshot_id, tenant_id, context.user_id, job_id))
    except (
        FileNotFoundError,
        InvalidTag,
        ResultStoreError,
        UnicodeDecodeError,
        ValueError,
    ) as exc:
        _LOG.error("Unable to read result snapshot %s: %s", snapshot_id, type(exc).__name__)
        raise HTTPException(
            status_code=503, detail="Stored result snapshot is unavailable"
        ) from None
    if (
        not isinstance(payload, dict)
        or payload.get("schema") != schema
        or not isinstance(schema, list)
        or any(
            not isinstance(column, dict)
            or not isinstance(column.get("name"), str)
            or not isinstance(column.get("type"), str)
            for column in schema
        )
        or not isinstance(payload.get("rows"), list)
        or len(payload["rows"]) != row_count
        or any(not isinstance(item, list) or len(item) != len(schema) for item in payload["rows"])
        or not isinstance(payload.get("truncated"), bool)
        or not isinstance(expires_at, datetime)
    ):
        raise HTTPException(status_code=500, detail="Stored result snapshot is invalid")
    return schema, payload["rows"], row_count, byte_count, payload["truncated"], expires_at


@app.get("/api/organizations/{tenant_id}/queries/{job_id}/rows")
def get_query_rows(
    tenant_id: Annotated[UUID, Path()],
    job_id: Annotated[UUID, Path()],
    identity: Annotated[VerifiedToken, Depends(require_identity)],
    conn: Annotated[psycopg.Connection[tuple[Any, ...]], Depends(database_connection)],
    offset: Annotated[int, Query(ge=0, le=10_000_000)] = 0,
    limit: Annotated[int, Query(ge=1, le=1000)] = 200,
) -> dict[str, object]:
    schema, rows, row_count, byte_count, truncated, _ = _read_result_snapshot(
        tenant_id, job_id, identity, conn
    )
    return {
        "job_id": str(job_id),
        "schema": schema,
        "rows": rows[offset : offset + limit],
        "offset": offset,
        "row_count": row_count,
        "byte_count": byte_count,
        "truncated": truncated,
        "has_more": offset + limit < len(rows),
    }


@app.get("/api/organizations/{tenant_id}/queries/{job_id}/export")
def export_query_results(
    tenant_id: Annotated[UUID, Path()],
    job_id: Annotated[UUID, Path()],
    identity: Annotated[VerifiedToken, Depends(require_identity)],
    conn: Annotated[psycopg.Connection[tuple[Any, ...]], Depends(database_connection)],
) -> StreamingResponse:
    schema, rows, _, _, truncated, expires_at = _read_result_snapshot(
        tenant_id, job_id, identity, conn
    )

    def csv_rows() -> Iterator[str]:
        output = io.StringIO(newline="")
        writer = csv.writer(output)
        header: list[object] = [column["name"] for column in schema]
        for values in chain((header,), rows):
            writer.writerow(
                [
                    json.dumps(value, ensure_ascii=False, separators=(",", ":"), allow_nan=False)
                    if isinstance(value, (dict, list, bool))
                    else value
                    for value in values
                ]
            )
            yield output.getvalue()
            output.seek(0)
            output.truncate(0)

    return StreamingResponse(
        csv_rows(),
        media_type="text/csv; charset=utf-8",
        headers={
            "Content-Disposition": f'attachment; filename="easyquery-{job_id}.csv"',
            "Cache-Control": "no-store",
            "X-EasyQuery-Result-Truncated": str(truncated).lower(),
            "X-EasyQuery-Result-Expires-At": expires_at.isoformat(),
            "X-Content-Type-Options": "nosniff",
        },
    )


@app.post(
    "/api/organizations/{tenant_id}/queries/{job_id}/cancel",
    response_model=QueryView,
)
def cancel_query(
    tenant_id: Annotated[UUID, Path()],
    job_id: Annotated[UUID, Path()],
    identity: Annotated[VerifiedToken, Depends(require_identity)],
    conn: Annotated[psycopg.Connection[tuple[Any, ...]], Depends(database_connection)],
) -> QueryView:
    context = _tenant_context(tenant_id, identity)
    try:
        with tenant_transaction(conn, context) as scoped:
            row = scoped.execute(
                "SELECT status, error_code FROM easyquery.query_jobs "
                "WHERE tenant_id = %s AND id = %s FOR UPDATE",
                (tenant_id, job_id),
            ).fetchone()
            if row is None:
                raise HTTPException(status_code=404, detail="Query job not found")
            status, error_code = row
            if status == "queued":
                status = "cancelled"
                scoped.execute(
                    "UPDATE easyquery.query_jobs SET status = 'cancelled', "
                    "cancel_requested = true, updated_at = now() "
                    "WHERE tenant_id = %s AND id = %s",
                    (tenant_id, job_id),
                )
                scoped.execute(
                    "DELETE FROM easyquery.job_claim_queue WHERE job_id = %s",
                    (job_id,),
                )
                scoped.execute(
                    "UPDATE easyquery.tenant_usage SET active_jobs = "
                    "GREATEST(active_jobs - 1, 0), updated_at = now() WHERE tenant_id = %s",
                    (tenant_id,),
                )
            elif status in {"submitting", "running", "cancel_requested"}:
                status = "cancel_requested"
                scoped.execute(
                    "UPDATE easyquery.query_jobs SET status = 'cancel_requested', "
                    "cancel_requested = true, updated_at = now() "
                    "WHERE tenant_id = %s AND id = %s",
                    (tenant_id, job_id),
                )
    except TenantAccessDenied:
        raise HTTPException(
            status_code=403, detail="Active organization membership required"
        ) from None
    return QueryView(id=job_id, status=status, error_code=error_code)
