"""Integration tests require a disposable PostgreSQL database named easyquery_test."""

import asyncio
import csv
import hashlib
import io
import json
import os
import shutil
import threading
import time
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path
from typing import Any, Literal, Self
from unittest.mock import Mock
from urllib.parse import parse_qs, urlsplit
from uuid import UUID, uuid4

import httpx
import jwt
import psycopg
import pytest
from cryptography.hazmat.primitives.asymmetric import rsa
from fastapi import Request
from google.api_core.exceptions import ServiceUnavailable
from psycopg import sql
from psycopg.conninfo import conninfo_to_dict, make_conninfo
from psycopg.types.json import Jsonb
from psycopg_pool import ConnectionPool

from easyquery import api
from easyquery.api import app, database_connection
from easyquery.catalog import postgres_catalog
from easyquery.connectors.postgres import SourceQueryError, stream_query
from easyquery.db_roles import (
    ROLE_PASSWORD_ENV,
    apply_application_grants,
    bootstrap_database,
    provision_roles,
)
from easyquery.identity.auth import internal_user_id, require_identity
from easyquery.identity.oidc import TokenVerifier, TrustedIssuers, VerifiedToken
from easyquery.identity.provision import provision_member
from easyquery.migrate import MIGRATIONS_DIR, migrate
from easyquery.policy import SqlPolicy
from easyquery.policy.sql_policy import PolicyDecision
from easyquery.result_service import (
    JobFenceLost,
    ResultQuotaExceeded,
    cleanup_expired_snapshots,
    persist_result_snapshot,
)
from easyquery.results import FileResultStore, ResultStoreError, encode_snapshot
from easyquery.secrets import (
    EncryptedSecret,
    LocalKeyEncryptionKey,
    SecretContext,
    SecretKeyProviderError,
    configured_secret_keys,
    rotate_connection_secrets,
)
from easyquery.tenancy import (
    TenantAccessDenied,
    TenantContext,
    membership_transaction,
    tenant_transaction,
)
from easyquery.worker import _watch_job_cancellation, claim_job, run_once


@pytest.fixture
def database() -> Iterator[tuple[psycopg.Connection[Any], psycopg.Connection[Any], str]]:
    dsn = os.environ.get("EASYQUERY_TEST_DATABASE_URL")
    if not dsn:
        pytest.skip("set EASYQUERY_TEST_DATABASE_URL to an isolated easyquery_test database")
    if conninfo_to_dict(dsn).get("dbname") != "easyquery_test":
        pytest.fail("integration tests require a dedicated database named easyquery_test")

    role = f"eq_test_{uuid4().hex}"
    password = uuid4().hex + uuid4().hex
    with psycopg.connect(dsn, autocommit=True) as owner:
        if owner.execute("SELECT to_regnamespace('easyquery')").fetchone()[0] is not None:
            pytest.fail("refusing to alter a database with an existing easyquery schema")
        try:
            migrate(owner)
            owner.execute(
                sql.SQL("CREATE ROLE {} LOGIN PASSWORD {}").format(
                    sql.Identifier(role), sql.Literal(password)
                )
            )
            owner.execute(
                sql.SQL("GRANT USAGE ON SCHEMA easyquery TO {}").format(sql.Identifier(role))
            )
            owner.execute(
                sql.SQL(
                    "GRANT SELECT ON easyquery.organizations, easyquery.memberships TO {}"
                ).format(sql.Identifier(role))
            )
            owner.execute(
                sql.SQL(
                    "GRANT SELECT, INSERT, UPDATE, DELETE ON easyquery.saved_queries TO {}"
                ).format(sql.Identifier(role))
            )
            owner.execute(
                sql.SQL(
                    "GRANT SELECT, INSERT, UPDATE, DELETE ON easyquery.saved_query_versions TO {}"
                ).format(sql.Identifier(role))
            )
            owner.execute(
                sql.SQL("GRANT SELECT, INSERT, UPDATE ON easyquery.ai_settings TO {}").format(
                    sql.Identifier(role)
                )
            )
            owner.execute(
                sql.SQL(
                    "GRANT SELECT, INSERT, UPDATE, DELETE ON "
                    "easyquery.connection_profiles, easyquery.connection_grants, "
                    "easyquery.query_jobs, easyquery.result_snapshots TO {}"
                ).format(sql.Identifier(role))
            )
            owner.execute(
                sql.SQL(
                    "GRANT SELECT, INSERT, UPDATE, DELETE ON easyquery.job_claim_queue TO {}"
                ).format(sql.Identifier(role))
            )
            owner.execute(
                sql.SQL(
                    "GRANT SELECT, INSERT, DELETE ON "
                    "easyquery.oidc_login_transactions, easyquery.browser_sessions TO {}"
                ).format(sql.Identifier(role))
            )
            owner.execute(
                sql.SQL(
                    "GRANT SELECT, INSERT, UPDATE ON "
                    "easyquery.tenant_usage, easyquery.tenant_user_limits TO {}"
                ).format(sql.Identifier(role))
            )
            owner.execute(
                sql.SQL(
                    "GRANT SELECT, INSERT, UPDATE, DELETE ON easyquery.job_claim_queue TO {}"
                ).format(sql.Identifier(role))
            )
            owner.execute(
                sql.SQL(
                    "GRANT EXECUTE ON FUNCTION "
                    "easyquery.fail_revoked_query_job(uuid, uuid, uuid, text, bigint) TO {}"
                ).format(sql.Identifier(role))
            )
            owner.execute(
                sql.SQL(
                    "GRANT EXECUTE ON FUNCTION "
                    "easyquery.renew_query_job_lease(uuid, uuid, text, bigint, integer) TO {}"
                ).format(sql.Identifier(role))
            )
            app_dsn = make_conninfo(dsn, user=role, password=password)
            with psycopg.connect(app_dsn) as app:
                yield owner, app, app_dsn
        finally:
            owner.execute("DROP SCHEMA IF EXISTS easyquery CASCADE")
            owner.execute(sql.SQL("DROP ROLE IF EXISTS {}").format(sql.Identifier(role)))


def test_tenant_owner_isolation_and_revocation(
    database: tuple[psycopg.Connection[Any], psycopg.Connection[Any], str],
) -> None:
    owner, app, _ = database
    tenant_a, tenant_b, user_a, user_b, user_c = (uuid4() for _ in range(5))
    owner.execute(
        "INSERT INTO easyquery.organizations VALUES (%s, 'a'), (%s, 'b')", (tenant_a, tenant_b)
    )
    owner.execute(
        "INSERT INTO easyquery.memberships (tenant_id, user_id, role) "
        "VALUES (%s, %s, 'member'), (%s, %s, 'member'), (%s, %s, 'member')",
        (tenant_a, user_a, tenant_b, user_b, tenant_a, user_c),
    )
    a = TenantContext(tenant_a, user_a)
    b = TenantContext(tenant_b, user_b)
    c = TenantContext(tenant_a, user_c)
    query_id = uuid4()
    with tenant_transaction(app, a) as conn:
        conn.execute(
            "INSERT INTO easyquery.saved_queries VALUES (%s, %s, %s, 'test', 'SELECT 1')",
            (query_id, tenant_a, user_a),
        )
    with tenant_transaction(app, b) as conn:
        assert conn.execute("SELECT id FROM easyquery.saved_queries").fetchall() == []
        with pytest.raises(psycopg.errors.InsufficientPrivilege):
            conn.execute(
                "INSERT INTO easyquery.saved_queries VALUES (%s, %s, %s, 'x', 'SELECT 1')",
                (uuid4(), tenant_a, user_a),
            )
    with tenant_transaction(app, c) as conn:
        assert conn.execute("SELECT id FROM easyquery.saved_queries").fetchall() == []
    with app.transaction():
        assert app.execute("SELECT id FROM easyquery.saved_queries").fetchall() == []
    owner.execute(
        "UPDATE easyquery.memberships SET active = false WHERE tenant_id = %s AND user_id = %s",
        (tenant_a, user_a),
    )
    with pytest.raises(TenantAccessDenied), tenant_transaction(app, a):
        pass
    assert owner.execute(
        "SELECT id FROM easyquery.saved_queries WHERE id = %s", (query_id,)
    ).fetchone()


def test_saved_sql_api_is_private_versioned_and_bounded(
    database: tuple[psycopg.Connection[Any], psycopg.Connection[Any], str],
) -> None:
    owner, _, app_dsn = database
    tenant_id, other_tenant, private_connection = (uuid4() for _ in range(3))
    identity = VerifiedToken(
        issuer="https://id.example",
        subject="saved-owner",
        external_id="",
        email=None,
        email_verified=False,
        name=None,
    )
    other_identity = VerifiedToken(
        issuer="https://id.example",
        subject="another-user",
        external_id="",
        email=None,
        email_verified=False,
        name=None,
    )
    user_id = internal_user_id(identity)
    other_user_id = internal_user_id(other_identity)
    owner.execute(
        "INSERT INTO easyquery.organizations VALUES (%s, 'a'), (%s, 'b')",
        (tenant_id, other_tenant),
    )
    owner.execute(
        "INSERT INTO easyquery.memberships (tenant_id, user_id, role) "
        "VALUES (%s, %s, 'member'), (%s, %s, 'member'), (%s, %s, 'member')",
        (tenant_id, user_id, tenant_id, other_user_id, other_tenant, user_id),
    )
    owner.execute(
        "INSERT INTO easyquery.connection_profiles "
        "(id, tenant_id, owner_id, name, dialect, host, port, username, database_name) "
        "VALUES (%s, %s, %s, 'other', 'postgres', 'db.example', 5432, 'readonly', 'sales')",
        (private_connection, tenant_id, other_user_id),
    )
    current_identity = [identity]
    pool = ConnectionPool(conninfo=app_dsn, min_size=1, max_size=1, open=False)
    pool.open(wait=True, timeout=10)

    def pooled_connection() -> Iterator[psycopg.Connection[Any]]:
        with pool.connection() as conn:
            yield conn

    app.dependency_overrides[require_identity] = lambda: current_identity[0]
    app.dependency_overrides[database_connection] = pooled_connection

    async def exercise() -> None:
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
            base = f"/api/organizations/{tenant_id}/saved-queries"
            body = {
                "name": "Sales Report.sql",
                "sql": "WITH s AS (SELECT * FROM analytics.sales) SELECT * FROM s",
                "dialect": "postgres",
            }
            denied = await client.post(
                base, json={**body, "connection_id": str(private_connection)}
            )
            assert denied.status_code == 404
            created = await client.post(base, json=body)
            assert created.status_code == 201
            saved = created.json()
            assert saved["name"] == "sales_report"
            assert saved["tables"] == ["analytics.sales"]
            assert saved["version"] == 1
            query_path = f"{base}/{saved['id']}"
            assert (await client.post(base, json=body)).status_code == 409
            assert (await client.post(base, json={**body, "name": "!!!"})).status_code == 422
            listed = await client.get(base)
            assert len(listed.json()) == 1 and "sql" not in listed.json()[0]

            updated = await client.put(query_path, json={"version": 1, "sql": "SELECT 2"})
            assert updated.status_code == 200 and updated.json()["version"] == 2
            stale = await client.put(query_path, json={"version": 1, "sql": "SELECT 3"})
            assert stale.status_code == 409 and stale.json()["detail"]["version"] == 2
            for version in range(2, 22):
                result = await client.put(
                    query_path, json={"version": version, "sql": f"SELECT {version + 1}"}
                )
                assert result.status_code == 200
            history = (await client.get(f"{query_path}/versions")).json()
            assert len(history) == 20
            assert [entry["version"] for entry in history] == list(range(22, 2, -1))
            renamed = await client.put(query_path, json={"version": 22, "name": "renamed"})
            assert renamed.status_code == 200 and renamed.json()["version"] == 23
            stale_metadata = await client.put(
                query_path, json={"version": 22, "description": "concurrent edit"}
            )
            assert stale_metadata.status_code == 409

            current_identity[0] = other_identity
            assert (await client.get(base)).json() == []
            assert (await client.get(query_path)).status_code == 404
            assert (await client.get(f"{query_path}/versions")).status_code == 404
            assert (await client.delete(query_path)).status_code == 404
            current_identity[0] = identity
            assert (
                await client.get(f"/api/organizations/{other_tenant}/saved-queries/{saved['id']}")
            ).status_code == 404
            owner.execute(
                "UPDATE easyquery.memberships SET active = false WHERE tenant_id = %s AND user_id = %s",
                (tenant_id, user_id),
            )
            assert (await client.get(query_path)).status_code == 403
            owner.execute(
                "UPDATE easyquery.memberships SET active = true WHERE tenant_id = %s AND user_id = %s",
                (tenant_id, user_id),
            )
            assert (await client.delete(query_path)).status_code == 204
            assert (await client.get(query_path)).status_code == 404
            assert owner.execute(
                "SELECT count(*) FROM easyquery.saved_query_versions WHERE query_id = %s",
                (saved["id"],),
            ).fetchone() == (0,)

    try:
        asyncio.run(exercise())
    finally:
        app.dependency_overrides.clear()
        pool.close()


def test_postgres_catalog_pages_and_hides_unallowed_objects(
    database: tuple[psycopg.Connection[Any], psycopg.Connection[Any], str],
) -> None:
    owner, _, _ = database
    schema = f"catalog_{uuid4().hex}"
    owner.execute(sql.SQL("CREATE SCHEMA {}").format(sql.Identifier(schema)))
    try:
        for name in ("alpha", "beta", "private"):
            owner.execute(
                sql.SQL("CREATE TABLE {}.{} (id bigint NOT NULL, label text)").format(
                    sql.Identifier(schema), sql.Identifier(name)
                )
            )
        patterns = [f"{schema}.alpha", f"{schema}.beta"]
        root = postgres_catalog(owner, patterns, [], None, 1)
        assert [node["name"] for node in root["nodes"]] == [schema]
        first = postgres_catalog(owner, patterns, [schema], None, 1)
        second = postgres_catalog(owner, patterns, [schema], first["next_page_token"], 1)
        assert [node["name"] for node in first["nodes"]] == ["alpha"]
        assert [node["name"] for node in second["nodes"]] == ["beta"]
        assert second["next_page_token"] is None
        columns = postgres_catalog(owner, patterns, [schema, "alpha"], None, 1)
        assert columns["nodes"][0]["name"] == "id"
        assert columns["nodes"][0]["nullable"] is False
        assert columns["next_page_token"] == "1"
        with pytest.raises(ValueError):
            postgres_catalog(owner, patterns, [schema, "private"], None, 10)
    finally:
        owner.execute(sql.SQL("DROP SCHEMA {} CASCADE").format(sql.Identifier(schema)))


def test_bigquery_estimates_require_authorized_matching_confirmed_receipts(
    database: tuple[psycopg.Connection[Any], psycopg.Connection[Any], str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    owner, _, app_dsn = database
    tenant_id = uuid4()
    identity = VerifiedToken(
        issuer="https://id.example",
        subject="estimate-owner",
        external_id="",
        email=None,
        email_verified=False,
        name=None,
    )
    other = VerifiedToken(
        issuer="https://id.example",
        subject="estimate-other",
        external_id="",
        email=None,
        email_verified=False,
        name=None,
    )
    user_id = internal_user_id(identity)
    owner.execute("INSERT INTO easyquery.organizations VALUES (%s, 'test')", (tenant_id,))
    owner.execute(
        "INSERT INTO easyquery.memberships (tenant_id, user_id, role) "
        "VALUES (%s, %s, 'member'), (%s, %s, 'member')",
        (tenant_id, user_id, tenant_id, internal_user_id(other)),
    )
    monkeypatch.setenv("EASYQUERY_SECRET_KEYS", json.dumps({"key-1": bytes(range(32)).hex()}))
    monkeypatch.setenv("EASYQUERY_ACTIVE_SECRET_KEY_ID", "key-1")
    configured_secret_keys.cache_clear()
    estimate_value: list[int | None] = [11 * 1024**3]
    revoke = [False]
    revoke_catalog = [False]
    catalog_calls: list[bool] = []
    provider_job = Mock(state="DONE", error_result=None)
    provider_lookup: list[str] = []
    revoke_provider = [False]

    class FakeBigQuery:
        def __init__(self, *args: object) -> None:
            self.client = Mock()
            self.client.get_job.side_effect = self.get_job

        def get_job(self, job_id: str, **kwargs: object) -> Mock:
            provider_lookup.append(job_id)
            if revoke_provider[0]:
                owner.execute(
                    "UPDATE easyquery.memberships SET active = false "
                    "WHERE tenant_id = %s AND user_id = %s",
                    (tenant_id, user_id),
                )
            return provider_job

        def estimate(self, statement: str) -> int | None:
            if revoke[0]:
                owner.execute(
                    "UPDATE easyquery.memberships SET active = false "
                    "WHERE tenant_id = %s AND user_id = %s",
                    (tenant_id, user_id),
                )
            return estimate_value[0]

        def close(self) -> None:
            pass

    monkeypatch.setattr(api, "BigQueryConnector", FakeBigQuery)
    monkeypatch.setattr(api, "service_account_credentials", lambda secret: None)

    def fake_catalog(*args: object) -> dict[str, object]:
        catalog_calls.append(True)
        if revoke_catalog[0]:
            owner.execute(
                "DELETE FROM easyquery.connection_grants WHERE tenant_id = %s AND user_id = %s",
                (tenant_id, internal_user_id(other)),
            )
        return {"nodes": [], "next_page_token": None}

    monkeypatch.setattr(api, "bigquery_catalog", fake_catalog)
    current_identity = [identity]
    pool = ConnectionPool(conninfo=app_dsn, min_size=1, max_size=1, open=False)
    pool.open(wait=True, timeout=10)

    def pooled_connection() -> Iterator[psycopg.Connection[Any]]:
        with pool.connection() as conn:
            yield conn

    app.dependency_overrides[require_identity] = lambda: current_identity[0]
    app.dependency_overrides[database_connection] = pooled_connection

    async def exercise() -> None:
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app), base_url="http://test"
        ) as client:
            base = f"/api/organizations/{tenant_id}"
            created = await client.post(
                f"{base}/connections",
                json={
                    "name": "BQ",
                    "dialect": "bigquery",
                    "project_id": "test-project",
                    "billing_project": "billing-project",
                    "location": "US",
                    "datasets": ["sales"],
                    "secret": '{"type":"service_account"}',
                },
            )
            assert created.status_code == 201
            connection_id = created.json()["id"]
            sql_text = "SELECT * FROM `test-project.sales.orders`"
            body = {"connection_id": connection_id, "sql": sql_text, "idempotency_key": "one"}
            assert (await client.post(f"{base}/queries", json=body)).status_code == 409
            endpoint = f"{base}/connections/{connection_id}/estimate"
            denied_sql = await client.post(
                endpoint, json={"sql": "SELECT * FROM `other.data.table`"}
            )
            assert denied_sql.status_code == 422
            estimated = await client.post(endpoint, json={"sql": sql_text})
            assert estimated.status_code == 200
            data = estimated.json()
            assert data["confirmation_required"] is True
            assert data["bytes_processed"] == 11 * 1024**3
            receipt = data["receipt"]
            current_identity[0] = other
            assert (await client.post(endpoint, json={"sql": sql_text})).status_code == 404
            catalog_endpoint = f"{base}/connections/{connection_id}/catalog"
            assert (await client.get(catalog_endpoint)).status_code == 404
            assert not catalog_calls
            assert (
                await client.post(f"{base}/queries", json={**body, "estimate_receipt": receipt})
            ).status_code == 404
            current_identity[0] = identity
            assert (await client.get(catalog_endpoint)).status_code == 200
            owner.execute(
                "INSERT INTO easyquery.connection_grants (tenant_id, connection_id, user_id, granted_by) "
                "VALUES (%s, %s, %s, %s)",
                (tenant_id, connection_id, internal_user_id(other), user_id),
            )
            current_identity[0] = other
            revoke_catalog[0] = True
            assert (await client.get(catalog_endpoint)).status_code == 409
            current_identity[0] = identity
            different = await client.post(
                f"{base}/queries",
                json={**body, "sql": "SELECT 1", "estimate_receipt": receipt, "confirmed": True},
            )
            assert different.status_code == 409
            unconfirmed = await client.post(
                f"{base}/queries", json={**body, "estimate_receipt": receipt}
            )
            assert unconfirmed.status_code == 409
            assert unconfirmed.json()["detail"]["code"] == "confirmation_required"
            submitted = await client.post(
                f"{base}/queries", json={**body, "estimate_receipt": receipt, "confirmed": True}
            )
            assert submitted.status_code == 202
            assert (
                await client.post(
                    f"{base}/queries", json={**body, "estimate_receipt": receipt, "confirmed": True}
                )
            ).json()["id"] == submitted.json()["id"]
            query_id = submitted.json()["id"]
            provider_endpoint = f"{base}/queries/{query_id}/provider-status"
            assert (await client.get(provider_endpoint)).status_code == 409
            owner.execute(
                "UPDATE easyquery.query_jobs SET status = 'unknown', "
                "state = state || %s WHERE id = %s",
                (Jsonb({"provider_job_id": f"easyquery_{UUID(query_id).hex}"}), query_id),
            )
            status = await client.get(provider_endpoint)
            assert status.status_code == 200 and status.json()["status"] == "succeeded"
            assert provider_lookup[-1] == f"easyquery_{UUID(query_id).hex}"
            provider_job.error_result = {"reason": "stopped"}
            assert (await client.get(provider_endpoint)).json()["status"] == "cancelled"
            provider_job.error_result = {}
            assert (await client.get(provider_endpoint)).json()["status"] == "failed"
            provider_job.error_result = None
            current_identity[0] = other
            assert (await client.get(provider_endpoint)).status_code == 404
            current_identity[0] = identity
            revoke_provider[0] = True
            assert (await client.get(provider_endpoint)).status_code == 403
            revoke_provider[0] = False
            owner.execute(
                "UPDATE easyquery.memberships SET active = true WHERE tenant_id = %s AND user_id = %s",
                (tenant_id, user_id),
            )
            estimate_value[0] = None
            unknown = (await client.post(endpoint, json={"sql": sql_text})).json()
            assert unknown["bytes_processed"] is None and unknown["receipt"] is None
            estimate_value[0] = 0
            hidden = (await client.post(endpoint, json={"sql": sql_text})).json()
            assert hidden["bytes_processed"] is None and hidden["receipt"] is None
            scalar = (await client.post(endpoint, json={"sql": "SELECT 1"})).json()
            assert scalar["bytes_processed"] == 0 and scalar["receipt"] is not None
            estimate_value[0] = 1
            small = (await client.post(endpoint, json={"sql": sql_text})).json()
            assert small["confirmation_required"] is True
            small_unconfirmed = await client.post(
                f"{base}/queries",
                json={**body, "idempotency_key": "small", "estimate_receipt": small["receipt"]},
            )
            assert small_unconfirmed.status_code == 409
            assert small_unconfirmed.json()["detail"]["code"] == "confirmation_required"
            owner.execute(
                "UPDATE easyquery.tenant_usage SET max_bigquery_bytes = 5 WHERE tenant_id = %s",
                (tenant_id,),
            )
            estimate_value[0] = 6
            limited = (await client.post(endpoint, json={"sql": sql_text})).json()
            assert limited["maximum_bytes_billed"] == 5 and limited["receipt"] is None
            estimate_value[0] = 5
            limited_receipt = (await client.post(endpoint, json={"sql": sql_text})).json()[
                "receipt"
            ]
            owner.execute(
                "UPDATE easyquery.tenant_usage SET max_bigquery_bytes = 4 WHERE tenant_id = %s",
                (tenant_id,),
            )
            stale_limit = await client.post(
                f"{base}/queries",
                json={
                    **body,
                    "idempotency_key": "stale-limit",
                    "estimate_receipt": limited_receipt,
                    "confirmed": True,
                },
            )
            assert stale_limit.status_code == 409
            owner.execute(
                "UPDATE easyquery.tenant_usage SET max_bigquery_bytes = NULL WHERE tenant_id = %s",
                (tenant_id,),
            )
            estimate_value[0] = 100 * 10**9 + 1
            over_cap = (await client.post(endpoint, json={"sql": sql_text})).json()
            assert (
                over_cap["receipt"] is None
                and over_cap["bytes_processed"] > over_cap["maximum_bytes_billed"]
            )
            estimate_value[0] = 1
            old_receipt = (await client.post(endpoint, json={"sql": sql_text})).json()["receipt"]
            replaced = await client.put(
                f"{base}/connections/{connection_id}/secret",
                json={"secret": '{"type":"service_account"}'},
            )
            assert replaced.status_code == 204
            changed = await client.post(
                f"{base}/queries",
                json={**body, "idempotency_key": "two", "estimate_receipt": old_receipt},
            )
            assert changed.status_code == 409
            revoke[0] = True
            assert (await client.post(endpoint, json={"sql": sql_text})).status_code == 403

    try:
        asyncio.run(exercise())
    finally:
        app.dependency_overrides.clear()
        pool.close()
        configured_secret_keys.cache_clear()


@pytest.mark.parametrize(
    ("scenario", "expected_status", "expected_error"),
    [
        ("success", "succeeded", None),
        ("changed", "failed", "estimate_changed"),
        ("unknown_estimate", "failed", "estimate_unavailable"),
        ("hidden_estimate", "failed", "estimate_unavailable"),
        ("tenant_cap_changed", "failed", "estimate_invalid"),
        ("uncertain_submission", "unknown", "execution_outcome_unknown"),
        ("no_monitor", "failed", "cancellation_monitor_unavailable"),
        ("expired", "failed", "estimate_expired"),
        ("cancel_before_submit", "cancelled", "cancelled"),
        ("cancel_during_submit", "cancelled", "cancelled"),
        ("cancel_running", "cancelled", "cancelled"),
        ("grant_revoked", "failed", "connection_access_revoked"),
        ("grant_revoked_at_publication", "unknown", "connection_access_revoked"),
    ],
)
def test_bigquery_worker_rechecks_estimates_and_fences_submission(
    database: tuple[psycopg.Connection[Any], psycopg.Connection[Any], str],
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    scenario: str,
    expected_status: str,
    expected_error: str | None,
) -> None:
    from easyquery import worker

    owner, app_conn, app_dsn = database
    tenant_id, user_id, connection_id, job_id = (uuid4() for _ in range(4))
    profile_owner = (
        uuid4() if scenario in {"grant_revoked", "grant_revoked_at_publication"} else user_id
    )
    owner.execute("INSERT INTO easyquery.organizations VALUES (%s, 'test')", (tenant_id,))
    owner.execute(
        "INSERT INTO easyquery.memberships (tenant_id, user_id, role) VALUES (%s, %s, 'member')",
        (tenant_id, user_id),
    )
    if profile_owner != user_id:
        owner.execute(
            "INSERT INTO easyquery.memberships (tenant_id, user_id, role) VALUES (%s, %s, 'member')",
            (tenant_id, profile_owner),
        )
    key = bytes(range(32))
    encryption_key = LocalKeyEncryptionKey("test", key)
    encrypted = encryption_key.encrypt(
        b'{"type":"service_account"}',
        SecretContext(tenant_id, profile_owner, "bigquery", "database-connection"),
    )
    updated_at = owner.execute(
        """
        INSERT INTO easyquery.connection_profiles
            (id, tenant_id, owner_id, name, dialect, options,
             secret_key_id, secret_wrapped_key, secret_ciphertext)
        VALUES (%s, %s, %s, 'BQ', 'bigquery', %s, %s, %s, %s)
        RETURNING updated_at
        """,
        (
            connection_id,
            tenant_id,
            profile_owner,
            Jsonb(
                {
                    "project_id": "test-project",
                    "billing_project": "billing-project",
                    "location": "US",
                    "datasets": ["sales"],
                }
            ),
            encrypted.key_id,
            encrypted.wrapped_key,
            encrypted.ciphertext,
        ),
    ).fetchone()[0]
    if profile_owner != user_id:
        owner.execute(
            "INSERT INTO easyquery.connection_grants (tenant_id, connection_id, user_id, granted_by) "
            "VALUES (%s, %s, %s, %s)",
            (tenant_id, connection_id, user_id, profile_owner),
        )
    owner.execute(
        "INSERT INTO easyquery.tenant_usage (tenant_id, active_jobs) VALUES (%s, 1)", (tenant_id,)
    )
    if scenario == "tenant_cap_changed":
        owner.execute(
            "UPDATE easyquery.tenant_usage SET max_bigquery_bytes = 99 WHERE tenant_id = %s",
            (tenant_id,),
        )
    owner.execute(
        """
        INSERT INTO easyquery.query_jobs
            (id, tenant_id, owner_id, connection_id, idempotency_key, sql_text, status, state)
        VALUES (%s, %s, %s, %s, 'bq-job', %s, 'queued', %s)
        """,
        (
            job_id,
            tenant_id,
            user_id,
            connection_id,
            "SELECT * FROM `test-project.sales.orders`",
            Jsonb(
                {
                    "estimated_bytes": 0 if scenario == "hidden_estimate" else 100,
                    "maximum_bytes_billed": 100 * 10**9,
                    "estimate_expires_at": int(time.time())
                    + (-1 if scenario == "expired" else 300),
                    "profile_updated_at": updated_at.isoformat(),
                }
            ),
        ),
    )
    owner.execute(
        "INSERT INTO easyquery.job_claim_queue (job_id, tenant_id, owner_id) VALUES (%s, %s, %s)",
        (job_id, tenant_id, user_id),
    )
    monkeypatch.setenv("EASYQUERY_SECRET_KEYS", json.dumps({"test": key.hex()}))
    monkeypatch.setenv("EASYQUERY_ACTIVE_SECRET_KEY_ID", "test")
    configured_secret_keys.cache_clear()
    submissions: list[dict[str, object]] = []
    cancellation_seen = threading.Event()
    monkeypatch.setattr(
        worker, "_CANCEL_POLL_SECONDS", 60 if scenario == "grant_revoked_at_publication" else 0.01
    )

    class ObservedCancellation(worker._BigQueryCancellation):
        def cancel_safe(self, *, timeout: float) -> None:
            super().cancel_safe(timeout=timeout)
            cancellation_seen.set()

    monkeypatch.setattr(worker, "_BigQueryCancellation", ObservedCancellation)

    def request_cancel() -> None:
        owner.execute(
            "UPDATE easyquery.query_jobs SET status = 'cancel_requested', cancel_requested = true "
            "WHERE id = %s",
            (job_id,),
        )
        assert cancellation_seen.wait(5)

    class FakeBigQuery:
        def __init__(self, *args: object) -> None:
            pass

        def estimate(self, statement: str) -> int | None:
            if scenario == "cancel_before_submit":
                request_cancel()
            if scenario == "grant_revoked":
                owner.execute(
                    "DELETE FROM easyquery.connection_grants "
                    "WHERE tenant_id = %s AND connection_id = %s AND user_id = %s",
                    (tenant_id, connection_id, user_id),
                )
                assert cancellation_seen.wait(5)
            return {"changed": 101, "unknown_estimate": None}.get(scenario, 100)

        def submit(self, statement: str, **kwargs: object) -> Mock:
            submissions.append(kwargs)
            if scenario == "uncertain_submission":
                raise ServiceUnavailable("synthetic transport failure")
            if scenario == "cancel_during_submit":
                request_cancel()
                return Mock(error_result={"reason": "stopped"})
            if scenario == "cancel_running":
                return Mock(error_result={"reason": "stopped"})
            return Mock(error_result=None)

        def results(
            self, job: object, timeout_seconds: int
        ) -> tuple[list[dict[str, str]], Iterator[list[object]]]:
            if scenario == "cancel_during_submit":
                assert isinstance(job, Mock) and job.cancel.called
                raise ServiceUnavailable("synthetic cancelled query")
            if scenario == "cancel_running":
                request_cancel()
                assert isinstance(job, Mock) and job.cancel.called
                raise ServiceUnavailable("synthetic cancelled query")
            if scenario == "grant_revoked_at_publication":
                owner.execute(
                    "DELETE FROM easyquery.connection_grants "
                    "WHERE tenant_id = %s AND connection_id = %s AND user_id = %s",
                    (tenant_id, connection_id, user_id),
                )
            return [{"name": "value", "type": "INT64"}], iter([["9007199254740992"]])

        def close(self) -> None:
            pass

    monkeypatch.setattr("easyquery.worker.BigQueryConnector", FakeBigQuery)
    monkeypatch.setattr("easyquery.worker.service_account_credentials", lambda secret: None)
    store = FileResultStore(tmp_path / "bigquery-results", {"test": encryption_key}, "test", 4096)
    try:
        assert run_once(
            app_conn,
            app_conn,
            "bq-worker",
            store,
            application_dsn=None if scenario == "no_monitor" else app_dsn,
        )
        status, error, state = owner.execute(
            "SELECT status, error_code, state FROM easyquery.query_jobs WHERE id = %s", (job_id,)
        ).fetchone()
        assert (status, error) == (expected_status, expected_error)
        assert state["provider_job_id"] == f"easyquery_{job_id.hex}"
        assert bool(submissions) == (
            scenario
            in {
                "success",
                "uncertain_submission",
                "cancel_during_submit",
                "cancel_running",
                "grant_revoked_at_publication",
            }
        )
        if submissions:
            assert submissions[0]["job_id"] == state["provider_job_id"]
            assert submissions[0]["max_bytes_billed"] == 100 * 10**9
        snapshots = owner.execute(
            "SELECT id FROM easyquery.result_snapshots WHERE job_id = %s", (job_id,)
        ).fetchall()
        assert len(snapshots) == (1 if scenario == "success" else 0)
        if snapshots:
            assert b"9007199254740992" in store.read(snapshots[0][0], tenant_id, user_id, job_id)
        assert owner.execute(
            "SELECT active_jobs FROM easyquery.tenant_usage WHERE tenant_id = %s", (tenant_id,)
        ).fetchone() == (0,)
    finally:
        configured_secret_keys.cache_clear()


def test_resource_rls_shares_connections_but_keeps_jobs_and_results_private(
    database: tuple[psycopg.Connection[Any], psycopg.Connection[Any], str],
) -> None:
    owner, app, _ = database
    tenant_a, tenant_b, user_a, user_b, user_c = (uuid4() for _ in range(5))
    owner.execute(
        "INSERT INTO easyquery.organizations VALUES (%s, 'a'), (%s, 'b')", (tenant_a, tenant_b)
    )
    owner.execute(
        "INSERT INTO easyquery.memberships (tenant_id, user_id, role) "
        "VALUES (%s, %s, 'member'), (%s, %s, 'member'), (%s, %s, 'member')",
        (tenant_a, user_a, tenant_b, user_b, tenant_a, user_c),
    )
    connection_id, job_id, result_id = uuid4(), uuid4(), uuid4()
    with tenant_transaction(app, TenantContext(tenant_a, user_a)) as conn:
        conn.execute(
            "INSERT INTO easyquery.connection_profiles "
            "(id, tenant_id, owner_id, name, dialect, host, port, username, database_name) "
            "VALUES (%s, %s, %s, 'private', 'postgres', 'db.example', 5432, 'readonly', 'sales')",
            (connection_id, tenant_a, user_a),
        )
        conn.execute(
            "INSERT INTO easyquery.connection_grants "
            "(tenant_id, connection_id, user_id, granted_by) VALUES (%s, %s, %s, %s)",
            (tenant_a, connection_id, user_c, user_a),
        )
        conn.execute(
            "INSERT INTO easyquery.query_jobs "
            "(id, tenant_id, owner_id, connection_id, idempotency_key, sql_text, status) "
            "VALUES (%s, %s, %s, %s, 'job-a', 'SELECT 1', 'succeeded')",
            (job_id, tenant_a, user_a, connection_id),
        )
        conn.execute(
            "INSERT INTO easyquery.result_snapshots "
            "(id, tenant_id, owner_id, job_id, object_key, schema, row_count, byte_count, expires_at) "
            "VALUES (%s, %s, %s, %s, 'private/a/result', '[]', 1, 8, now() + interval '1 hour')",
            (result_id, tenant_a, user_a, job_id),
        )
    with tenant_transaction(app, TenantContext(tenant_a, user_c)) as conn:
        assert conn.execute(
            "SELECT id FROM easyquery.connection_profiles WHERE id = %s", (connection_id,)
        ).fetchone() == (connection_id,)
        assert (
            conn.execute("SELECT id FROM easyquery.query_jobs WHERE id = %s", (job_id,)).fetchall()
            == []
        )
        assert (
            conn.execute(
                "SELECT id FROM easyquery.result_snapshots WHERE id = %s", (result_id,)
            ).fetchall()
            == []
        )
    with tenant_transaction(app, TenantContext(tenant_b, user_b)) as conn:
        assert (
            conn.execute(
                "SELECT id FROM easyquery.connection_profiles WHERE id = %s", (connection_id,)
            ).fetchall()
            == []
        )
    with tenant_transaction(app, TenantContext(tenant_a, user_a)) as conn:
        conn.execute(
            "DELETE FROM easyquery.connection_grants "
            "WHERE tenant_id = %s AND connection_id = %s AND user_id = %s",
            (tenant_a, connection_id, user_c),
        )
    with tenant_transaction(app, TenantContext(tenant_a, user_c)) as conn:
        assert (
            conn.execute(
                "SELECT id FROM easyquery.connection_profiles WHERE id = %s", (connection_id,)
            ).fetchall()
            == []
        )


def test_result_publication_is_fenced_paged_and_cleaned_up(
    database: tuple[psycopg.Connection[Any], psycopg.Connection[Any], str],
    tmp_path: Path,
) -> None:
    owner, app_conn, _ = database
    tenant_id, user_id, connection_id, job_id = (uuid4() for _ in range(4))
    owner.execute("INSERT INTO easyquery.organizations VALUES (%s, 'results')", (tenant_id,))
    owner.execute(
        "INSERT INTO easyquery.memberships (tenant_id, user_id, role) VALUES (%s, %s, 'member')",
        (tenant_id, user_id),
    )
    owner.execute(
        "INSERT INTO easyquery.connection_profiles "
        "(id, tenant_id, owner_id, name, dialect, host, port, username, database_name) "
        "VALUES (%s, %s, %s, 'source', 'postgres', 'db.example', 5432, 'readonly', 'sales')",
        (connection_id, tenant_id, user_id),
    )
    owner.execute("INSERT INTO easyquery.tenant_usage (tenant_id) VALUES (%s)", (tenant_id,))
    owner.execute(
        "INSERT INTO easyquery.query_jobs "
        "(id, tenant_id, owner_id, connection_id, idempotency_key, sql_text, status, "
        "lease_owner, lease_generation, lease_expires_at) "
        "VALUES (%s, %s, %s, %s, 'result-job', 'SELECT 1', 'running', "
        "'worker-1', 1, now() + interval '1 minute')",
        (job_id, tenant_id, user_id, connection_id),
    )
    store = FileResultStore(
        tmp_path / "results",
        {"test-key": LocalKeyEncryptionKey("test-key", bytes(range(32)))},
        "test-key",
        4096,
    )
    context = TenantContext(tenant_id, user_id)
    snapshot_id = persist_result_snapshot(
        app_conn,
        store,
        context,
        job_id,
        "worker-1",
        1,
        [{"name": "value", "type": "STRING"}],
        [["first"], ["second"]],
        max_rows=10,
        max_bytes=1024,
        ttl_seconds=3600,
    )
    assert store.read(snapshot_id, tenant_id, user_id, job_id).find(b"first") >= 0
    with tenant_transaction(app_conn, context) as scoped:
        snapshot = scoped.execute(
            "SELECT byte_count FROM easyquery.result_snapshots WHERE id = %s",
            (snapshot_id,),
        ).fetchone()
        job = scoped.execute(
            "SELECT status, lease_owner FROM easyquery.query_jobs WHERE id = %s", (job_id,)
        ).fetchone()
    assert snapshot is not None
    assert job == ("succeeded", None)
    assert (
        owner.execute(
            "SELECT result_bytes FROM easyquery.tenant_usage WHERE tenant_id = %s", (tenant_id,)
        ).fetchone()
        == snapshot
    )

    expired = owner.execute(
        "UPDATE easyquery.result_snapshots SET expires_at = now() - interval '1 second' "
        "WHERE id = %s RETURNING object_key",
        (snapshot_id,),
    ).fetchone()
    assert expired == (snapshot_id.hex,)
    assert cleanup_expired_snapshots(owner, store) == 1
    assert owner.execute(
        "SELECT result_bytes FROM easyquery.tenant_usage WHERE tenant_id = %s", (tenant_id,)
    ).fetchone() == (0,)
    assert not (tmp_path / "results" / snapshot_id.hex).exists()

    stale_job_id = uuid4()
    owner.execute(
        "INSERT INTO easyquery.query_jobs "
        "(id, tenant_id, owner_id, connection_id, idempotency_key, sql_text, status, "
        "lease_owner, lease_generation, lease_expires_at) "
        "VALUES (%s, %s, %s, %s, 'stale-result-job', 'SELECT 1', 'running', "
        "'worker-1', 1, now() + interval '1 minute')",
        (stale_job_id, tenant_id, user_id, connection_id),
    )
    with pytest.raises(JobFenceLost):
        persist_result_snapshot(
            app_conn,
            store,
            context,
            stale_job_id,
            "worker-1",
            2,
            [{"name": "value", "type": "STRING"}],
            [["stale"]],
            max_rows=10,
            max_bytes=1024,
            ttl_seconds=3600,
        )
    assert owner.execute(
        "SELECT count(*) FROM easyquery.result_snapshots WHERE job_id = %s",
        (stale_job_id,),
    ).fetchone() == (0,)

    quota_job_id = uuid4()
    owner.execute(
        "UPDATE easyquery.tenant_usage SET max_result_bytes = 1 WHERE tenant_id = %s",
        (tenant_id,),
    )
    owner.execute(
        "INSERT INTO easyquery.query_jobs "
        "(id, tenant_id, owner_id, connection_id, idempotency_key, sql_text, status, "
        "lease_owner, lease_generation, lease_expires_at) "
        "VALUES (%s, %s, %s, %s, 'quota-result-job', 'SELECT 1', 'running', "
        "'worker-1', 1, now() + interval '1 minute')",
        (quota_job_id, tenant_id, user_id, connection_id),
    )
    with pytest.raises(ResultQuotaExceeded):
        persist_result_snapshot(
            app_conn,
            store,
            context,
            quota_job_id,
            "worker-1",
            1,
            [{"name": "value", "type": "STRING"}],
            [["quota"]],
            max_rows=10,
            max_bytes=1024,
            ttl_seconds=3600,
        )
    assert owner.execute(
        "SELECT status, error_code FROM easyquery.query_jobs WHERE id = %s",
        (quota_job_id,),
    ).fetchone() == ("failed", "result_quota_exceeded")
    assert owner.execute(
        "SELECT count(*) FROM easyquery.result_snapshots WHERE job_id = %s",
        (quota_job_id,),
    ).fetchone() == (0,)


def test_result_rows_api_pages_only_the_owning_user_snapshot(
    database: tuple[psycopg.Connection[Any], psycopg.Connection[Any], str],
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    owner, _, app_dsn = database
    tenant_id, other_tenant_id, connection_id, job_id, snapshot_id = (uuid4() for _ in range(5))
    identity = VerifiedToken(
        issuer="https://id.example",
        subject="result-owner",
        external_id="",
        email=None,
        email_verified=False,
        name=None,
    )
    other_identity = VerifiedToken(
        issuer="https://id.example",
        subject="other-result-user",
        external_id="",
        email=None,
        email_verified=False,
        name=None,
    )
    user_id = internal_user_id(identity)
    other_user_id = internal_user_id(other_identity)
    owner.execute("INSERT INTO easyquery.organizations VALUES (%s, 'result-api')", (tenant_id,))
    owner.execute("INSERT INTO easyquery.organizations VALUES (%s, 'other')", (other_tenant_id,))
    owner.execute(
        "INSERT INTO easyquery.memberships (tenant_id, user_id, role) "
        "VALUES (%s, %s, 'member'), (%s, %s, 'member')",
        (tenant_id, user_id, tenant_id, other_user_id),
    )
    owner.execute(
        "INSERT INTO easyquery.memberships (tenant_id, user_id, role) VALUES (%s, %s, 'member')",
        (other_tenant_id, user_id),
    )
    owner.execute(
        "INSERT INTO easyquery.connection_profiles "
        "(id, tenant_id, owner_id, name, dialect, host, port, username, database_name) "
        "VALUES (%s, %s, %s, 'source', 'postgres', 'db.example', 5432, 'readonly', 'sales')",
        (connection_id, tenant_id, other_user_id),
    )
    owner.execute(
        "INSERT INTO easyquery.connection_grants "
        "(tenant_id, connection_id, user_id, granted_by) VALUES (%s, %s, %s, %s)",
        (tenant_id, connection_id, user_id, other_user_id),
    )
    owner.execute(
        "INSERT INTO easyquery.query_jobs "
        "(id, tenant_id, owner_id, connection_id, idempotency_key, sql_text, status) "
        "VALUES (%s, %s, %s, %s, 'result-api-job', 'SELECT 1', 'succeeded')",
        (job_id, tenant_id, user_id, connection_id),
    )
    schema = [
        {"name": "value", "type": "STRING"},
        {"name": "value", "type": "JSON"},
        {"name": "=header", "type": "NUMERIC"},
    ]
    payload, row_count, _, _ = encode_snapshot(
        schema,
        [
            ["=SUM(1,2)", {"a": [1, None]}, "12345678901234567890.123"],
            ['second,\n"quoted"', None, ""],
            ["not captured", [], "0"],
        ],
        max_rows=2,
        max_bytes=1024,
    )
    key = bytes(range(32))
    monkeypatch.setenv("EASYQUERY_SECRET_KEYS", json.dumps({"result-key": key.hex()}))
    monkeypatch.setenv("EASYQUERY_ACTIVE_SECRET_KEY_ID", "result-key")
    monkeypatch.setenv("EASYQUERY_RESULT_DIR", str(tmp_path / "results"))
    configured_secret_keys.cache_clear()
    store = FileResultStore(
        tmp_path / "results",
        {"result-key": LocalKeyEncryptionKey("result-key", key)},
        "result-key",
        4096,
    )
    byte_count = store.write(snapshot_id, tenant_id, user_id, job_id, payload)
    owner.execute(
        "INSERT INTO easyquery.result_snapshots "
        "(id, tenant_id, owner_id, job_id, object_key, schema, row_count, byte_count, expires_at) "
        "VALUES (%s, %s, %s, %s, %s, %s, %s, %s, now() + interval '1 hour')",
        (
            snapshot_id,
            tenant_id,
            user_id,
            job_id,
            snapshot_id.hex,
            Jsonb(schema),
            row_count,
            byte_count,
        ),
    )
    current_identity = [identity]
    pool = ConnectionPool(conninfo=app_dsn, min_size=1, max_size=1, open=False)
    pool.open(wait=True, timeout=10)

    def pooled_connection() -> Iterator[psycopg.Connection[Any]]:
        with pool.connection() as conn:
            yield conn

    app.dependency_overrides[require_identity] = lambda: current_identity[0]
    app.dependency_overrides[database_connection] = pooled_connection

    async def request() -> None:
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
            path = f"/api/organizations/{tenant_id}/queries/{job_id}"
            page = await client.get(
                f"{path}/rows",
                params={"offset": 1, "limit": 1},
            )
            exported = await client.get(f"{path}/export")
            profile = await client.get(f"{path}/profile")
            sorted_page = await client.get(
                f"{path}/rows", params={"sort_index": 0, "sort_direction": "desc", "limit": 1}
            )
            chart = await client.post(
                f"{path}/chart", json={"group_index": 1, "aggregation": "count"}
            )
            assert page.status_code == 200
            assert page.json()["rows"] == [['second,\n"quoted"', None, ""]]
            assert page.json()["has_more"] is False
            assert sorted_page.status_code == 200
            assert sorted_page.json()["rows"] == [['second,\n"quoted"', None, ""]]
            assert (await client.get(f"{path}/rows", params={"sort_index": 3})).status_code == 422
            assert exported.status_code == 200
            assert exported.headers["content-type"].startswith("text/csv")
            assert exported.headers["content-disposition"].endswith(f'{job_id}.csv"')
            assert exported.headers["cache-control"] == "no-store"
            assert exported.headers["x-easyquery-result-truncated"] == "true"
            assert exported.headers["x-easyquery-result-expires-at"]
            assert profile.status_code == 200
            assert chart.status_code == 200
            assert chart.headers["cache-control"] == "no-store"
            assert chart.json()["truncated"] is True
            assert chart.json()["points"] == [
                {"category": {"a": [1, None]}, "value": "1", "rows": 1},
                {"category": None, "value": "1", "rows": 1},
            ]
            assert (
                await client.post(
                    f"{path}/chart",
                    json={"group_index": 5, "aggregation": "count"},
                )
            ).status_code == 422
            assert profile.headers["cache-control"] == "no-store"
            assert profile.json()["row_count"] == 2
            assert profile.json()["truncated"] is True
            assert profile.json()["fields"] == [
                {
                    "index": 0,
                    "name": "value",
                    "type": "STRING",
                    "null_count": 0,
                    "distinct_values": 2,
                },
                {
                    "index": 1,
                    "name": "value",
                    "type": "JSON",
                    "null_count": 1,
                    "distinct_values": 1,
                },
                {
                    "index": 2,
                    "name": "=header",
                    "type": "NUMERIC",
                    "null_count": 0,
                    "distinct_values": 2,
                },
            ]
            assert list(csv.reader(io.StringIO(exported.text, newline=""))) == [
                ["value", "value", "=header"],
                ["=SUM(1,2)", '{"a":[1,null]}', "12345678901234567890.123"],
                ['second,\n"quoted"', "", ""],
            ]
            empty_id = uuid4()
            empty_payload, _, _, _ = encode_snapshot(schema, [], max_rows=2, max_bytes=1024)
            empty_bytes = store.write(empty_id, tenant_id, user_id, job_id, empty_payload)
            owner.execute(
                "UPDATE easyquery.result_snapshots "
                "SET id = %s, object_key = %s, row_count = 0, byte_count = %s WHERE id = %s",
                (empty_id, empty_id.hex, empty_bytes, snapshot_id),
            )
            empty = await client.get(f"{path}/export")
            empty_profile = await client.get(f"{path}/profile")
            assert empty.status_code == 200
            assert empty.headers["x-easyquery-result-truncated"] == "false"
            assert list(csv.reader(io.StringIO(empty.text, newline=""))) == [
                ["value", "value", "=header"]
            ]
            assert empty_profile.json()["row_count"] == 0
            assert all(field["distinct_values"] == 0 for field in empty_profile.json()["fields"])
            owner.execute(
                "UPDATE easyquery.result_snapshots "
                "SET id = %s, object_key = %s, row_count = %s, byte_count = %s WHERE id = %s",
                (snapshot_id, snapshot_id.hex, row_count, byte_count, empty_id),
            )
            assert (
                await client.get(f"/api/organizations/{other_tenant_id}/queries/{job_id}/export")
            ).status_code == 404
            current_identity[0] = other_identity
            assert (await client.get(f"{path}/rows")).status_code == 404
            assert (await client.get(f"{path}/export")).status_code == 404
            assert (await client.get(f"{path}/profile")).status_code == 404
            assert (
                await client.post(f"{path}/chart", json={"group_index": 0, "aggregation": "count"})
            ).status_code == 404
            current_identity[0] = identity
            owner.execute(
                "DELETE FROM easyquery.connection_grants "
                "WHERE tenant_id = %s AND connection_id = %s AND user_id = %s",
                (tenant_id, connection_id, user_id),
            )
            assert (await client.get(f"{path}/rows")).status_code == 404
            assert (await client.get(f"{path}/export")).status_code == 404
            assert (await client.get(f"{path}/profile")).status_code == 404
            assert (
                await client.post(f"{path}/chart", json={"group_index": 0, "aggregation": "count"})
            ).status_code == 404
            owner.execute(
                "INSERT INTO easyquery.connection_grants "
                "(tenant_id, connection_id, user_id, granted_by) VALUES (%s, %s, %s, %s)",
                (tenant_id, connection_id, user_id, other_user_id),
            )
            owner.execute(
                "UPDATE easyquery.memberships SET active = false WHERE tenant_id = %s AND user_id = %s",
                (tenant_id, user_id),
            )
            assert (await client.get(f"{path}/export")).status_code == 403
            assert (await client.get(f"{path}/profile")).status_code == 403
            assert (
                await client.post(f"{path}/chart", json={"group_index": 0, "aggregation": "count"})
            ).status_code == 403
            owner.execute(
                "UPDATE easyquery.memberships SET active = true WHERE tenant_id = %s AND user_id = %s",
                (tenant_id, user_id),
            )
            owner.execute(
                "UPDATE easyquery.result_snapshots SET expires_at = now() - interval '1 second' "
                "WHERE id = %s",
                (snapshot_id,),
            )
            assert (await client.get(f"{path}/export")).status_code == 404
            assert (await client.get(f"{path}/profile")).status_code == 404
            assert (
                await client.post(f"{path}/chart", json={"group_index": 0, "aggregation": "count"})
            ).status_code == 404
            owner.execute(
                "UPDATE easyquery.result_snapshots SET expires_at = now() + interval '1 hour' "
                "WHERE id = %s",
                (snapshot_id,),
            )
            unavailable_store = Mock()
            unavailable_store.read.side_effect = ResultStoreError("storage unavailable")
            monkeypatch.setattr(api, "_result_store", lambda: unavailable_store)
            assert (await client.get(f"{path}/rows")).status_code == 503
            assert (await client.get(f"{path}/export")).status_code == 503
            assert (await client.get(f"{path}/profile")).status_code == 503
            assert (
                await client.post(f"{path}/chart", json={"group_index": 0, "aggregation": "count"})
            ).status_code == 503

    try:
        asyncio.run(request())
    finally:
        app.dependency_overrides.clear()
        pool.close()
        configured_secret_keys.cache_clear()


def test_ai_chat_requires_opt_in_and_active_membership(
    database: tuple[psycopg.Connection[Any], psycopg.Connection[Any], str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    owner, app_conn, app_dsn = database
    tenant_id = uuid4()
    identity = VerifiedToken(
        issuer="https://id.example",
        subject="ai-user",
        external_id="",
        email=None,
        email_verified=False,
        name=None,
    )
    user_id = internal_user_id(identity)
    owner.execute("INSERT INTO easyquery.organizations VALUES (%s, 'ai-test')", (tenant_id,))
    owner.execute(
        "INSERT INTO easyquery.memberships (tenant_id, user_id, role) VALUES (%s, %s, 'admin')",
        (tenant_id, user_id),
    )
    member = VerifiedToken(
        issuer="https://id.example",
        subject="ai-member",
        external_id="",
        email=None,
        email_verified=False,
        name=None,
    )
    owner.execute(
        "INSERT INTO easyquery.memberships (tenant_id, user_id, role) VALUES (%s, %s, 'member')",
        (tenant_id, internal_user_id(member)),
    )
    calls: list[tuple[object, ...]] = []
    revoke = [False]

    def fake_complete(*args: object) -> tuple[str, bool]:
        calls.append(args)
        if revoke[0]:
            owner.execute(
                "UPDATE easyquery.memberships SET active = false WHERE tenant_id = %s AND user_id = %s",
                (tenant_id, user_id),
            )
        return "Suggested SQL", False

    monkeypatch.setattr(api.ai, "complete", fake_complete)
    monkeypatch.delenv("EASYQUERY_AI_ENABLED", raising=False)
    monkeypatch.setenv("EASYQUERY_AI_ALLOWED_PROVIDERS", "openai")
    pool = ConnectionPool(conninfo=app_dsn, min_size=1, max_size=1, open=False)
    pool.open(wait=True, timeout=10)

    def pooled_connection() -> Iterator[psycopg.Connection[Any]]:
        with pool.connection() as conn:
            yield conn

    current_identity = [identity]
    app.dependency_overrides[require_identity] = lambda: current_identity[0]
    app.dependency_overrides[database_connection] = pooled_connection

    async def exercise() -> None:
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app), base_url="http://test"
        ) as client:
            base = f"/api/organizations/{tenant_id}/ai"
            body = {
                "provider": "openai",
                "model": "test-model",
                "api_key": "fake-secret-for-test",
                "consent": True,
                "messages": [{"role": "user", "content": "explain this"}],
                "editor_sql": "SELECT 1",
            }
            config = (await client.get(f"{base}/config")).json()
            assert config == {
                "providers": [],
                "available_providers": [],
                "enabled": False,
                "can_manage": True,
                "shared_available": False,
            }
            assert (await client.post(f"{base}/chat", json=body)).status_code == 403
            assert (await client.put(f"{base}/config", json={"enabled": True})).status_code == 409
            assert not calls
            monkeypatch.setenv("EASYQUERY_AI_ENABLED", "true")
            assert (await client.post(f"{base}/chat", json=body)).status_code == 403
            current_identity[0] = member
            assert (await client.put(f"{base}/config", json={"enabled": True})).status_code == 403
            current_identity[0] = identity
            assert (await client.put(f"{base}/config", json={"enabled": True})).status_code == 200
            current_identity[0] = member
            assert (await client.get(f"{base}/config")).json() == {
                "providers": ["openai"],
                "available_providers": ["openai"],
                "enabled": True,
                "can_manage": False,
                "shared_available": False,
            }
            current_identity[0] = identity
            invalid = await client.post(f"{base}/chat", json={**body, "consent": False})
            assert invalid.status_code == 422
            assert "fake-secret-for-test" not in invalid.text
            assert (
                await client.post(f"{base}/chat", json={**body, "provider": "gemini"})
            ).status_code == 403
            assert not calls
            assert api._AI_SLOTS.acquire(blocking=False)
            assert api._AI_SLOTS.acquire(blocking=False)
            try:
                busy = await client.post(f"{base}/chat", json=body)
                assert busy.status_code == 429
                assert busy.headers["retry-after"] == "5"
                assert not calls
            finally:
                api._AI_SLOTS.release()
                api._AI_SLOTS.release()
            answered = await client.post(f"{base}/chat", json=body)
            assert answered.status_code == 200
            assert answered.headers["cache-control"] == "no-store"
            assert answered.json()["text"] == "Suggested SQL"
            assert "fake-secret-for-test" not in answered.text
            assert len(calls) == 1
            assert (await client.put(f"{base}/config", json={"enabled": False})).status_code == 200
            assert (await client.post(f"{base}/chat", json=body)).status_code == 403
            assert (await client.put(f"{base}/config", json={"enabled": True})).status_code == 200
            revoke[0] = True
            assert (await client.post(f"{base}/chat", json=body)).status_code == 403
            assert (await client.get(f"{base}/config")).status_code == 403
            assert (await client.post(f"{base}/chat", json=body)).status_code == 403
            assert len(calls) == 2

    try:
        asyncio.run(exercise())
    finally:
        app.dependency_overrides.clear()
        pool.close()
    with tenant_transaction(app_conn, TenantContext(tenant_id, internal_user_id(member))) as scoped:
        assert scoped.execute("UPDATE easyquery.ai_settings SET enabled = false").rowcount == 0


def test_shared_ai_uses_bound_session_and_organization_authorization(
    database: tuple[psycopg.Connection[Any], psycopg.Connection[Any], str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    owner, _, app_dsn = database
    tenant_id = uuid4()
    identity = VerifiedToken("https://id.example", "shared-user", "", None, False, None)
    owner.execute("INSERT INTO easyquery.organizations VALUES (%s, 'shared-ai-test')", (tenant_id,))
    owner.execute(
        "INSERT INTO easyquery.memberships (tenant_id, user_id, role) VALUES (%s, %s, 'admin')",
        (tenant_id, internal_user_id(identity)),
    )
    saved: dict[str, object] = {}
    calls: list[str] = []

    def fake_forward(request: Request, operation: str, data: dict[str, object]) -> object:
        assert request.state.odn_ticket == "bound-ticket"
        assert request.state.odn_verifier == "bound-verifier"
        calls.append(operation)
        if operation == "settings/save":
            settings = data["settings"]
            assert isinstance(settings, dict)
            assert settings["api_key"] == "synthetic-secret"
            saved.update(provider=settings["provider"], model=settings["model"], key_hint="…cret")
        if operation == "chat":
            return {
                "text": "SELECT 1",
                "model": "shared-model",
                "key_source": "user",
                "truncated": None,
            }
        return saved or None

    monkeypatch.setenv("EASYQUERY_SHARED_AI_ENABLED", "true")
    monkeypatch.delenv("EASYQUERY_AI_ENABLED", raising=False)
    monkeypatch.setattr(api.shared_ai, "forward", fake_forward)
    pool = ConnectionPool(conninfo=app_dsn, min_size=1, max_size=1, open=False)
    pool.open(wait=True, timeout=10)

    def pooled_connection() -> Iterator[psycopg.Connection[Any]]:
        with pool.connection() as conn:
            yield conn

    def bound_identity(request: Request) -> VerifiedToken:
        request.state.odn_ticket = "bound-ticket"
        request.state.odn_verifier = "bound-verifier"
        return identity

    app.dependency_overrides[require_identity] = bound_identity
    app.dependency_overrides[database_connection] = pooled_connection

    async def exercise() -> None:
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app), base_url="http://test"
        ) as client:
            base = f"/api/organizations/{tenant_id}/ai"
            assert (await client.get(f"{base}/config")).json()["shared_available"] is True
            body = {
                "settings": {
                    "provider": "openai",
                    "model": "shared-model",
                    "api_key": "synthetic-secret",
                }
            }
            result = await client.post(f"{base}/shared/settings/save", json=body)
            assert result.status_code == 200 and "synthetic-secret" not in result.text
            assert (await client.post(f"{base}/shared/settings", json={})).json()[
                "model"
            ] == "shared-model"
            chat = {"consent": True, "messages": [{"role": "user", "content": "hello"}]}
            assert (await client.post(f"{base}/shared-chat", json=chat)).status_code == 403
            assert (await client.put(f"{base}/config", json={"enabled": True})).status_code == 200
            assert (
                await client.post(f"{base}/shared-chat", json={**chat, "consent": False})
            ).status_code == 422
            assert (await client.post(f"{base}/shared-chat", json=chat)).json()[
                "text"
            ] == "SELECT 1"
            owner.execute(
                "UPDATE easyquery.memberships SET active = false WHERE tenant_id = %s AND user_id = %s",
                (tenant_id, internal_user_id(identity)),
            )
            assert (await client.post(f"{base}/shared/settings", json={})).status_code == 403
            assert calls == ["settings/save", "settings", "chat"]

    try:
        asyncio.run(exercise())
    finally:
        app.dependency_overrides.clear()
        pool.close()


def test_membership_directory_and_pooled_context_reset(
    database: tuple[psycopg.Connection[Any], psycopg.Connection[Any], str],
) -> None:
    owner, app, app_dsn = database
    tenant_a, tenant_b, tenant_c, user_a, user_b = (uuid4() for _ in range(5))
    owner.execute(
        "INSERT INTO easyquery.organizations VALUES (%s, 'a'), (%s, 'b'), (%s, 'c')",
        (tenant_a, tenant_b, tenant_c),
    )
    owner.execute(
        "INSERT INTO easyquery.memberships (tenant_id, user_id, role) "
        "VALUES (%s, %s, 'member'), (%s, %s, 'admin'), (%s, %s, 'member')",
        (tenant_a, user_a, tenant_b, user_a, tenant_c, user_b),
    )
    with membership_transaction(app, user_a) as conn:
        rows = conn.execute(
            "SELECT o.id, o.name, m.role FROM easyquery.memberships m "
            "JOIN easyquery.organizations o ON o.id = m.tenant_id ORDER BY o.name"
        ).fetchall()
    assert rows == [(tenant_a, "a", "member"), (tenant_b, "b", "admin")]

    pool = ConnectionPool(conninfo=app_dsn, min_size=1, max_size=1, open=False)
    pool.open(wait=True, timeout=10)
    try:
        with pool.connection() as conn, tenant_transaction(conn, TenantContext(tenant_a, user_a)):
            pass
        with pool.connection() as conn:
            assert conn.execute(
                "SELECT current_setting('easyquery.tenant_id', true), "
                "current_setting('easyquery.user_id', true)"
            ).fetchone() in {(None, None), ("", "")}
    finally:
        pool.close()


def test_connection_api_encrypts_and_never_returns_credentials(
    database: tuple[psycopg.Connection[Any], psycopg.Connection[Any], str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    owner, _, app_dsn = database
    tenant_id = uuid4()
    identity = VerifiedToken(
        issuer="https://id.example",
        subject="connection-api-user",
        external_id="",
        email=None,
        email_verified=False,
        name=None,
    )
    user_id = internal_user_id(identity)
    owner.execute("INSERT INTO easyquery.organizations VALUES (%s, 'api')", (tenant_id,))
    owner.execute(
        "INSERT INTO easyquery.memberships (tenant_id, user_id, role) VALUES (%s, %s, 'member')",
        (tenant_id, user_id),
    )
    key = bytes(range(32))
    monkeypatch.setenv("EASYQUERY_SECRET_KEYS", json.dumps({"key-1": key.hex()}))
    monkeypatch.setenv("EASYQUERY_ACTIVE_SECRET_KEY_ID", "key-1")
    configured_secret_keys.cache_clear()
    monkeypatch.setattr(
        "easyquery.api.approved_addresses",
        lambda host, port, endpoints, cidrs, label: ["192.0.2.1"],
    )
    current_identity = [identity]
    pool = ConnectionPool(conninfo=app_dsn, min_size=1, max_size=1, open=False)
    pool.open(wait=True, timeout=10)

    def pooled_connection() -> Iterator[psycopg.Connection[Any]]:
        with pool.connection() as conn:
            yield conn

    app.dependency_overrides[require_identity] = lambda: current_identity[0]
    app.dependency_overrides[database_connection] = pooled_connection

    async def request() -> tuple[
        httpx.Response,
        httpx.Response,
        httpx.Response,
        httpx.Response,
        httpx.Response,
        httpx.Response,
        httpx.Response,
        httpx.Response,
        httpx.Response,
    ]:
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
            created = await client.post(
                f"/api/organizations/{tenant_id}/connections",
                json={
                    "name": "production",
                    "dialect": "postgres",
                    "host": "db.example",
                    "port": 5432,
                    "username": "readonly",
                    "database_name": "analytics",
                    "allowed_objects": ["analytics.orders"],
                    "secret": "very-secret-password",
                },
            )
            listed = await client.get(f"/api/organizations/{tenant_id}/connections")
            connection_id = created.json()["id"]
            query_body = {
                "connection_id": connection_id,
                "sql": "SELECT * FROM analytics.orders",
                "idempotency_key": "request-1",
            }
            submitted = await client.post(
                f"/api/organizations/{tenant_id}/queries", json=query_body
            )
            replayed = await client.post(f"/api/organizations/{tenant_id}/queries", json=query_body)
            rejected = await client.post(
                f"/api/organizations/{tenant_id}/queries",
                json={
                    **query_body,
                    "sql": "SELECT * FROM payroll.employees",
                    "idempotency_key": "request-2",
                },
            )
            conflict = await client.post(
                f"/api/organizations/{tenant_id}/queries",
                json={**query_body, "sql": "SELECT 1"},
            )
            cancelled = await client.post(
                f"/api/organizations/{tenant_id}/queries/{submitted.json()['id']}/cancel"
            )
            current_identity[0] = VerifiedToken(
                issuer="https://id.example",
                subject="unauthorized-user",
                external_id="",
                email=None,
                email_verified=False,
                name=None,
            )
            denied = await client.get(f"/api/organizations/{tenant_id}/connections")
            current_identity[0] = identity
            updated = await client.put(
                f"/api/organizations/{tenant_id}/connections/{connection_id}/secret",
                json={"secret": "replacement-secret"},
            )
            return (
                created,
                listed,
                denied,
                updated,
                submitted,
                replayed,
                rejected,
                conflict,
                cancelled,
            )

    async def delete_profile(profile_id: str) -> httpx.Response:
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
            return await client.delete(f"/api/organizations/{tenant_id}/connections/{profile_id}")

    try:
        (
            created,
            listed,
            denied,
            updated,
            submitted,
            replayed,
            rejected,
            conflict,
            cancelled,
        ) = asyncio.run(request())
        key2 = bytes(reversed(range(32)))
        assert (
            rotate_connection_secrets(
                owner,
                {
                    "key-1": LocalKeyEncryptionKey("key-1", key),
                    "key-2": LocalKeyEncryptionKey("key-2", key2),
                },
                "key-2",
            )
            == 1
        )
        profile_id = created.json()["id"]
        row = owner.execute(
            "SELECT tenant_id, owner_id, dialect, secret_key_id, "
            "secret_wrapped_key, secret_ciphertext FROM easyquery.connection_profiles "
            "WHERE id = %s",
            (profile_id,),
        ).fetchone()
        stored = EncryptedSecret(row[3], row[4], row[5])
        assert row[3] == "key-2"
        assert (
            LocalKeyEncryptionKey("key-2", key2).decrypt(
                stored, SecretContext(tenant_id, user_id, row[2], "database-connection")
            )
            == b"replacement-secret"
        )
        removed = asyncio.run(delete_profile(created.json()["id"]))
        unused_id = uuid4()
        owner.execute(
            "INSERT INTO easyquery.connection_profiles "
            "(id, tenant_id, owner_id, name, dialect) VALUES (%s, %s, %s, 'unused', 'bigquery')",
            (unused_id, tenant_id, user_id),
        )
        unused_removed = asyncio.run(delete_profile(str(unused_id)))
    finally:
        app.dependency_overrides.clear()
        pool.close()
        configured_secret_keys.cache_clear()
    assert created.status_code == 201
    assert listed.status_code == 200
    assert denied.status_code == 403
    assert updated.status_code == 204
    assert removed.status_code == 409
    assert removed.json()["detail"]["code"] == "connection_has_jobs"
    assert unused_removed.status_code == 204
    assert submitted.status_code == 202
    assert replayed.status_code == 202
    assert submitted.json()["id"] == replayed.json()["id"]
    assert submitted.json()["status"] == "queued"
    assert rejected.status_code == 422
    assert rejected.json()["detail"]["code"] == "sql_policy_denied"
    assert conflict.status_code == 409
    assert cancelled.status_code == 200
    assert cancelled.json()["status"] == "cancelled"
    assert b"very-secret-password" not in created.content
    assert b"very-secret-password" not in listed.content
    profile_id = created.json()["id"]
    assert (
        owner.execute(
            "SELECT 1 FROM easyquery.connection_profiles WHERE id = %s", (profile_id,)
        ).fetchone()
        is not None
    )


def test_query_elapsed_time_tracks_queue_and_freezes_at_terminal_state(
    database: tuple[psycopg.Connection[Any], psycopg.Connection[Any], str],
) -> None:
    owner, _, app_dsn = database
    identity = VerifiedToken(
        issuer="https://id.example",
        subject="timing-user",
        external_id="",
        email=None,
        email_verified=False,
        name=None,
    )
    tenant_id, connection_id, job_id = (uuid4() for _ in range(3))
    user_id = internal_user_id(identity)
    owner.execute("INSERT INTO easyquery.organizations VALUES (%s, 'test')", (tenant_id,))
    owner.execute(
        "INSERT INTO easyquery.memberships (tenant_id, user_id, role) VALUES (%s, %s, 'member')",
        (tenant_id, user_id),
    )
    owner.execute(
        "INSERT INTO easyquery.connection_profiles "
        "(id, tenant_id, owner_id, name, dialect, host, port, username) "
        "VALUES (%s, %s, %s, 'test', 'postgres', 'example.test', 5432, 'readonly')",
        (connection_id, tenant_id, user_id),
    )
    owner.execute(
        "INSERT INTO easyquery.query_jobs "
        "(id, tenant_id, owner_id, connection_id, idempotency_key, sql_text, status, created_at) "
        "VALUES (%s, %s, %s, %s, 'timing', 'SELECT 1', 'queued', "
        "clock_timestamp() - interval '20 seconds')",
        (job_id, tenant_id, user_id, connection_id),
    )
    pool = ConnectionPool(conninfo=app_dsn, min_size=1, max_size=1, open=False)
    pool.open(wait=True, timeout=10)

    def pooled_connection() -> Iterator[psycopg.Connection[Any]]:
        with pool.connection() as conn:
            yield conn

    app.dependency_overrides[require_identity] = lambda: identity
    app.dependency_overrides[database_connection] = pooled_connection

    async def exercise() -> None:
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app), base_url="http://test"
        ) as client:
            base = f"/api/organizations/{tenant_id}/queries"
            active = await client.get(f"{base}/{job_id}")
            assert active.status_code == 200
            assert 20_000 <= active.json()["elapsed_ms"] < 30_000
            cancelled = await client.post(f"{base}/{job_id}/cancel")
            assert cancelled.status_code == 200
            elapsed = cancelled.json()["elapsed_ms"]
            assert elapsed >= active.json()["elapsed_ms"]
            assert (await client.get(f"{base}/{job_id}")).json()["elapsed_ms"] == elapsed
            replay = await client.post(
                base,
                json={
                    "connection_id": str(connection_id),
                    "sql": "SELECT 1",
                    "idempotency_key": "timing",
                },
            )
            assert replay.status_code == 202
            assert replay.json()["elapsed_ms"] == elapsed
            owner.execute(
                "UPDATE easyquery.query_jobs SET status = 'unknown', "
                "created_at = '2001-01-01 00:00:00+00', "
                "updated_at = '2001-01-01 00:00:10.5+00' WHERE id = %s",
                (job_id,),
            )
            unknown = await client.get(f"{base}/{job_id}")
            assert unknown.json()["elapsed_ms"] == 10_500

    try:
        asyncio.run(exercise())
    finally:
        app.dependency_overrides.clear()
        pool.close()


def test_connection_deletion_preserves_other_users_jobs(
    database: tuple[psycopg.Connection[Any], psycopg.Connection[Any], str],
) -> None:
    owner, _, app_dsn = database
    identity = VerifiedToken(
        issuer="https://id.example",
        subject="connection-owner",
        external_id="",
        email=None,
        email_verified=False,
        name=None,
    )
    other_identity = VerifiedToken(
        issuer="https://id.example",
        subject="connection-recipient",
        external_id="",
        email=None,
        email_verified=False,
        name=None,
    )
    tenant_id, connection_id, job_id = (uuid4() for _ in range(3))
    other_id = internal_user_id(other_identity)
    owner_id = internal_user_id(identity)
    owner.execute("INSERT INTO easyquery.organizations VALUES (%s, 'test')", (tenant_id,))
    owner.execute(
        "INSERT INTO easyquery.memberships (tenant_id, user_id, role) "
        "VALUES (%s, %s, 'member'), (%s, %s, 'member')",
        (tenant_id, owner_id, tenant_id, other_id),
    )
    owner.execute(
        "INSERT INTO easyquery.connection_profiles (id, tenant_id, owner_id, name, dialect) "
        "VALUES (%s, %s, %s, 'shared', 'bigquery')",
        (connection_id, tenant_id, owner_id),
    )
    owner.execute(
        "INSERT INTO easyquery.connection_grants (tenant_id, connection_id, user_id, granted_by) "
        "VALUES (%s, %s, %s, %s)",
        (tenant_id, connection_id, other_id, owner_id),
    )
    owner.execute(
        "INSERT INTO easyquery.query_jobs "
        "(id, tenant_id, owner_id, connection_id, idempotency_key, sql_text, status) "
        "VALUES (%s, %s, %s, %s, 'shared-job', 'SELECT 1', 'running')",
        (job_id, tenant_id, other_id, connection_id),
    )
    pool = ConnectionPool(conninfo=app_dsn, min_size=1, max_size=1, open=False)
    pool.open(wait=True, timeout=10)

    def pooled_connection() -> Iterator[psycopg.Connection[Any]]:
        with pool.connection() as conn:
            yield conn

    current_identity = [identity]
    app.dependency_overrides[require_identity] = lambda: current_identity[0]
    app.dependency_overrides[database_connection] = pooled_connection

    async def exercise() -> None:
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app), base_url="http://test"
        ) as client:
            path = f"/api/organizations/{tenant_id}/connections"
            assert (await client.get(path)).json()[0]["can_manage"] is True
            current_identity[0] = other_identity
            assert (await client.get(path)).json()[0]["can_manage"] is False
            assert (await client.delete(f"{path}/{connection_id}")).status_code == 404
            current_identity[0] = identity
            result = await client.delete(
                f"/api/organizations/{tenant_id}/connections/{connection_id}"
            )
            assert result.status_code == 409
            assert result.json()["detail"]["code"] == "connection_has_jobs"

    try:
        asyncio.run(exercise())
        assert owner.execute(
            "SELECT status FROM easyquery.query_jobs WHERE id = %s", (job_id,)
        ).fetchone() == ("running",)
    finally:
        app.dependency_overrides.clear()
        pool.close()


def test_worker_fences_claims_and_never_retries_uncertain_execution(
    database: tuple[psycopg.Connection[Any], psycopg.Connection[Any], str],
) -> None:
    owner, app, _ = database
    tenant_id, user_id = uuid4(), uuid4()
    connection_id, job_id, uncertain_id = uuid4(), uuid4(), uuid4()
    owner.execute("INSERT INTO easyquery.organizations VALUES (%s, 'worker')", (tenant_id,))
    owner.execute(
        "INSERT INTO easyquery.memberships (tenant_id, user_id, role) VALUES (%s, %s, 'member')",
        (tenant_id, user_id),
    )
    owner.execute(
        "INSERT INTO easyquery.connection_profiles "
        "(id, tenant_id, owner_id, name, dialect, host, port, username, database_name) "
        "VALUES (%s, %s, %s, 'c', 'postgres', 'db.example', 5432, 'readonly', 'sales')",
        (connection_id, tenant_id, user_id),
    )
    owner.execute(
        "INSERT INTO easyquery.query_jobs "
        "(id, tenant_id, owner_id, connection_id, idempotency_key, sql_text, status) "
        "VALUES (%s, %s, %s, %s, 'queued', 'SELECT 1', 'queued'), "
        "(%s, %s, %s, %s, 'uncertain', 'SELECT 1', 'running')",
        (
            job_id,
            tenant_id,
            user_id,
            connection_id,
            uncertain_id,
            tenant_id,
            user_id,
            connection_id,
        ),
    )
    owner.execute(
        "INSERT INTO easyquery.job_claim_queue (job_id, tenant_id, owner_id) "
        "VALUES (%s, %s, %s), (%s, %s, %s)",
        (job_id, tenant_id, user_id, uncertain_id, tenant_id, user_id),
    )
    assert run_once(app, app, "worker-a")
    assert run_once(app, app, "worker-a")
    states = owner.execute(
        "SELECT id, status, error_code FROM easyquery.query_jobs WHERE id IN (%s, %s) ORDER BY id",
        (job_id, uncertain_id),
    ).fetchall()
    assert {row[1:] for row in states} == {
        ("failed", "connector_unavailable"),
        ("unknown", "execution_outcome_unknown"),
    }
    assert owner.execute("SELECT count(*) FROM easyquery.job_claim_queue").fetchone()[0] == 0
    assert not run_once(app, app, "worker-b")


def test_worker_reconciles_revoked_membership_jobs_and_quota(
    database: tuple[psycopg.Connection[Any], psycopg.Connection[Any], str],
) -> None:
    owner, app, _ = database
    tenant_id, user_id, connection_id, job_id = (uuid4() for _ in range(4))
    owner.execute("INSERT INTO easyquery.organizations VALUES (%s, 'revoked-worker')", (tenant_id,))
    owner.execute(
        "INSERT INTO easyquery.memberships (tenant_id, user_id, role) VALUES (%s, %s, 'member')",
        (tenant_id, user_id),
    )
    owner.execute(
        "INSERT INTO easyquery.connection_profiles "
        "(id, tenant_id, owner_id, name, dialect, host, port, username, database_name) "
        "VALUES (%s, %s, %s, 'c', 'postgres', 'db.example', 5432, 'readonly', 'sales')",
        (connection_id, tenant_id, user_id),
    )
    owner.execute(
        "INSERT INTO easyquery.tenant_usage (tenant_id, active_jobs) VALUES (%s, 1)",
        (tenant_id,),
    )
    owner.execute(
        "INSERT INTO easyquery.query_jobs "
        "(id, tenant_id, owner_id, connection_id, idempotency_key, sql_text, status, "
        "lease_generation) VALUES (%s, %s, %s, %s, 'revoked', 'SELECT 1', 'queued', 1)",
        (job_id, tenant_id, user_id, connection_id),
    )
    owner.execute(
        "INSERT INTO easyquery.job_claim_queue (job_id, tenant_id, owner_id) VALUES (%s, %s, %s)",
        (job_id, tenant_id, user_id),
    )
    owner.execute(
        "UPDATE easyquery.memberships SET active = false WHERE tenant_id = %s AND user_id = %s",
        (tenant_id, user_id),
    )

    assert run_once(app, app, "worker-a")
    assert owner.execute(
        "SELECT status, error_code FROM easyquery.query_jobs WHERE id = %s",
        (job_id,),
    ).fetchone() == ("failed", "membership_revoked")
    assert owner.execute(
        "SELECT active_jobs FROM easyquery.tenant_usage WHERE tenant_id = %s",
        (tenant_id,),
    ).fetchone() == (0,)
    assert owner.execute(
        "SELECT count(*) FROM easyquery.job_claim_queue WHERE job_id = %s",
        (job_id,),
    ).fetchone() == (0,)


def test_postgres_worker_reconciles_expired_execution_lease(
    database: tuple[psycopg.Connection[Any], psycopg.Connection[Any], str],
    tmp_path: Path,
) -> None:
    owner, app, _ = database
    tenant_id, user_id, connection_id, job_id = (uuid4() for _ in range(4))
    owner.execute("INSERT INTO easyquery.organizations VALUES (%s, 'expired-worker')", (tenant_id,))
    owner.execute(
        "INSERT INTO easyquery.memberships (tenant_id, user_id, role) VALUES (%s, %s, 'member')",
        (tenant_id, user_id),
    )
    owner.execute(
        "INSERT INTO easyquery.connection_profiles "
        "(id, tenant_id, owner_id, name, dialect, host, port, username, database_name) "
        "VALUES (%s, %s, %s, 'c', 'postgres', 'db.example', 5432, 'readonly', 'sales')",
        (connection_id, tenant_id, user_id),
    )
    owner.execute(
        "INSERT INTO easyquery.tenant_usage (tenant_id, active_jobs) VALUES (%s, 1)",
        (tenant_id,),
    )
    owner.execute(
        """
        INSERT INTO easyquery.query_jobs
            (id, tenant_id, owner_id, connection_id, idempotency_key, sql_text, status,
             lease_owner, lease_generation, lease_expires_at)
        VALUES (%s, %s, %s, %s, 'expired', 'SELECT 1', 'running',
                'worker-old', 1, now() - interval '1 second')
        """,
        (job_id, tenant_id, user_id, connection_id),
    )
    owner.execute(
        """
        INSERT INTO easyquery.job_claim_queue
            (job_id, tenant_id, owner_id, lease_owner, lease_generation, lease_expires_at)
        VALUES (%s, %s, %s, 'worker-old', 1, now() - interval '1 second')
        """,
        (job_id, tenant_id, user_id),
    )
    store = FileResultStore(
        tmp_path / "expired-results",
        {"test-key": LocalKeyEncryptionKey("test-key", bytes(range(32)))},
        "test-key",
        4096,
    )

    assert run_once(app, app, "worker-new", store)
    assert owner.execute(
        "SELECT status, error_code FROM easyquery.query_jobs WHERE id = %s", (job_id,)
    ).fetchone() == ("unknown", "execution_outcome_unknown")
    assert owner.execute(
        "SELECT active_jobs FROM easyquery.tenant_usage WHERE tenant_id = %s",
        (tenant_id,),
    ).fetchone() == (0,)
    assert owner.execute(
        "SELECT count(*) FROM easyquery.job_claim_queue WHERE job_id = %s",
        (job_id,),
    ).fetchone() == (0,)


def test_postgres_worker_renews_active_execution_lease(
    database: tuple[psycopg.Connection[Any], psycopg.Connection[Any], str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from easyquery import worker

    owner, app, app_dsn = database
    tenant_id, user_id, connection_id, job_id = (uuid4() for _ in range(4))
    owner.execute("INSERT INTO easyquery.organizations VALUES (%s, 'lease-renewal')", (tenant_id,))
    owner.execute(
        "INSERT INTO easyquery.memberships (tenant_id, user_id, role) VALUES (%s, %s, 'member')",
        (tenant_id, user_id),
    )
    owner.execute(
        "INSERT INTO easyquery.connection_profiles "
        "(id, tenant_id, owner_id, name, dialect, host, port, username, database_name) "
        "VALUES (%s, %s, %s, 'source', 'postgres', 'db.example', 5432, 'readonly', 'sales')",
        (connection_id, tenant_id, user_id),
    )
    owner.execute(
        "INSERT INTO easyquery.query_jobs "
        "(id, tenant_id, owner_id, connection_id, idempotency_key, sql_text, status) "
        "VALUES (%s, %s, %s, %s, 'lease-renewal', 'SELECT 1', 'queued')",
        (job_id, tenant_id, user_id, connection_id),
    )
    owner.execute(
        "INSERT INTO easyquery.job_claim_queue (job_id, tenant_id, owner_id) VALUES (%s, %s, %s)",
        (job_id, tenant_id, user_id),
    )
    claim = claim_job(app, "worker-renewal", lease_seconds=60)
    assert claim is not None
    owner.execute(
        "UPDATE easyquery.query_jobs SET status = 'running', lease_owner = %s, "
        "lease_generation = %s, lease_expires_at = %s WHERE id = %s",
        (claim.lease_owner, claim.lease_generation, claim.lease_expires_at, job_id),
    )
    monkeypatch.setattr(worker, "_CANCEL_POLL_SECONDS", 0.01)
    monkeypatch.setattr(worker, "_LEASE_RENEWAL_INTERVAL_SECONDS", 0)
    query_started = threading.Event()
    query_started.set()
    stop_monitor = threading.Event()
    outcome: list[str] = []
    source = Mock()
    monitor = threading.Thread(
        target=_watch_job_cancellation,
        args=(
            app_dsn,
            TenantContext(tenant_id, user_id),
            claim,
            source,
            query_started,
            stop_monitor,
            outcome,
        ),
    )
    monitor.start()
    previous_expiry = claim.lease_expires_at
    deadline = time.monotonic() + 3
    while time.monotonic() < deadline:
        renewed_expiry = owner.execute(
            "SELECT lease_expires_at FROM easyquery.query_jobs WHERE id = %s",
            (job_id,),
        ).fetchone()[0]
        if renewed_expiry > previous_expiry:
            break
        time.sleep(0.01)
    else:
        stop_monitor.set()
        monitor.join(timeout=3)
        pytest.fail("active query lease was not renewed")
    stop_monitor.set()
    monitor.join(timeout=3)
    assert not monitor.is_alive()
    assert outcome == []
    source.cancel_safe.assert_not_called()
    assert owner.execute(
        "SELECT j.lease_expires_at = q.lease_expires_at "
        "FROM easyquery.query_jobs j JOIN easyquery.job_claim_queue q ON q.job_id = j.id "
        "WHERE j.id = %s",
        (job_id,),
    ).fetchone() == (True,)
    assert app.execute(
        "SELECT easyquery.renew_query_job_lease(%s, %s, %s, %s, %s)",
        (tenant_id, job_id, claim.lease_owner, claim.lease_generation + 1, 360),
    ).fetchone() == (False,)


@pytest.mark.parametrize(
    "failure",
    ["none", "connection-secret", "result-encryption", "result-storage"],
)
def test_postgres_worker_executes_and_publishes_bounded_results(
    database: tuple[psycopg.Connection[Any], psycopg.Connection[Any], str],
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    failure: Literal["none", "connection-secret", "result-encryption", "result-storage"],
) -> None:
    owner, app, _ = database
    tenant_id, user_id, connection_id, job_id = (uuid4() for _ in range(4))
    owner.execute(
        "INSERT INTO easyquery.organizations VALUES (%s, 'postgres-worker')", (tenant_id,)
    )
    owner.execute(
        "INSERT INTO easyquery.memberships (tenant_id, user_id, role) VALUES (%s, %s, 'member')",
        (tenant_id, user_id),
    )
    key = bytes(range(32))
    encryption_key = LocalKeyEncryptionKey("worker-key", key)
    encrypted = encryption_key.encrypt(
        b"source-password",
        SecretContext(tenant_id, user_id, "postgres", "database-connection"),
    )
    owner.execute(
        """
        INSERT INTO easyquery.connection_profiles
            (id, tenant_id, owner_id, name, dialect, host, port, username, database_name,
             options, secret_key_id, secret_wrapped_key, secret_ciphertext)
        VALUES (%s, %s, %s, 'source', 'postgres', 'db.example', 5432, 'readonly',
                'analytics', %s, %s, %s, %s)
        """,
        (
            connection_id,
            tenant_id,
            user_id,
            Jsonb({"allowed_objects": ["analytics.orders"]}),
            encrypted.key_id,
            encrypted.wrapped_key,
            encrypted.ciphertext,
        ),
    )
    owner.execute(
        "INSERT INTO easyquery.tenant_usage (tenant_id, active_jobs) VALUES (%s, 1)", (tenant_id,)
    )
    owner.execute(
        """
        INSERT INTO easyquery.query_jobs
            (id, tenant_id, owner_id, connection_id, idempotency_key, sql_text, status, state)
        VALUES (%s, %s, %s, %s, 'worker-query', 'SELECT * FROM analytics.orders', 'queued', %s)
        """,
        (
            job_id,
            tenant_id,
            user_id,
            connection_id,
            Jsonb({"row_limit": 10, "byte_limit": 2048, "timeout_seconds": 30}),
        ),
    )
    owner.execute(
        "INSERT INTO easyquery.job_claim_queue (job_id, tenant_id, owner_id) VALUES (%s, %s, %s)",
        (job_id, tenant_id, user_id),
    )
    monkeypatch.setenv("EASYQUERY_SECRET_KEYS", json.dumps({"worker-key": key.hex()}))
    monkeypatch.setenv("EASYQUERY_ACTIVE_SECRET_KEY_ID", "worker-key")
    configured_secret_keys.cache_clear()

    class UnavailableSecretKey(LocalKeyEncryptionKey):
        def decrypt(self, secret: EncryptedSecret, context: SecretContext) -> bytes:
            raise SecretKeyProviderError("Google Cloud KMS decrypt operation failed")

    if failure == "connection-secret":

        def unavailable_secret_keys() -> tuple[dict[str, LocalKeyEncryptionKey], str]:
            return {"worker-key": UnavailableSecretKey("worker-key", key)}, "worker-key"

        monkeypatch.setattr("easyquery.worker.configured_secret_keys", unavailable_secret_keys)

    class FakeSource:
        def __enter__(self) -> Self:
            return self

        def __exit__(self, *args: object) -> None:
            return None

        def close(self) -> None:
            return None

    connect_args: list[dict[str, object]] = []

    def connect_source(**kwargs: object) -> FakeSource:
        connect_args.append(kwargs)
        return FakeSource()

    @contextmanager
    def stream_source(
        source: object,
        statement: str,
        timeout_seconds: int,
        on_started: Any = None,
    ) -> Iterator[tuple[list[dict[str, str]], Iterator[list[object]]]]:
        assert statement == "SELECT * FROM analytics.orders"
        assert timeout_seconds == 30
        assert on_started is not None
        on_started()
        yield [{"name": "order_id", "type": "int8"}], iter([[101], [102]])

    monkeypatch.setattr("easyquery.worker.connect_postgres", connect_source)
    monkeypatch.setattr("easyquery.worker.stream_query", stream_source)

    class UnavailableResultKey(LocalKeyEncryptionKey):
        def encrypt(self, plaintext: bytes, context: SecretContext) -> EncryptedSecret:
            raise SecretKeyProviderError("Google Cloud KMS encrypt operation failed")

    result_key = (
        UnavailableResultKey("worker-key", key)
        if failure == "result-encryption"
        else encryption_key
    )
    store = FileResultStore(
        tmp_path / "worker-results",
        {"worker-key": result_key},
        "worker-key",
        4096,
    )
    if failure == "result-storage":
        store.root.mkdir(mode=0o755)
        store.root.chmod(0o755)

    assert run_once(app, app, "worker-test", store)
    job = owner.execute(
        "SELECT status, error_code FROM easyquery.query_jobs WHERE id = %s",
        (job_id,),
    ).fetchone()
    if failure == "connection-secret":
        assert job == ("failed", "connection_secret_unavailable")
        assert connect_args == []
        assert owner.execute(
            "SELECT count(*) FROM easyquery.result_snapshots WHERE job_id = %s",
            (job_id,),
        ).fetchone() == (0,)
    elif failure in {"result-encryption", "result-storage"}:
        code = (
            "result_encryption_unavailable"
            if failure == "result-encryption"
            else "result_storage_unavailable"
        )
        assert job == ("failed", code)
        assert owner.execute(
            "SELECT count(*) FROM easyquery.result_snapshots WHERE job_id = %s",
            (job_id,),
        ).fetchone() == (0,)
    else:
        assert job == ("succeeded", None)
        snapshot = owner.execute(
            "SELECT id, byte_count FROM easyquery.result_snapshots WHERE job_id = %s",
            (job_id,),
        ).fetchone()
        assert snapshot is not None
        assert store.read(snapshot[0], tenant_id, user_id, job_id).find(b"[101]") >= 0
    if failure == "connection-secret":
        assert connect_args == []
    else:
        assert connect_args[0]["password"] == "source-password"
        assert connect_args[0]["host"] == "db.example"
    assert owner.execute(
        "SELECT active_jobs FROM easyquery.tenant_usage WHERE tenant_id = %s",
        (tenant_id,),
    ).fetchone() == (0,)
    configured_secret_keys.cache_clear()


def test_postgres_result_stream_is_server_read_only(
    database: tuple[psycopg.Connection[Any], psycopg.Connection[Any], str],
) -> None:
    _, app, _ = database
    with stream_query(app, "SELECT generate_series(1, 5)", timeout_seconds=10) as (
        schema,
        rows,
    ):
        assert schema == [{"name": "generate_series", "type": "integer"}]
        assert list(rows) == [[1], [2], [3], [4], [5]]

    with (
        pytest.raises(SourceQueryError),
        stream_query(app, "CREATE TEMP TABLE easyquery_write_probe (id int)", 10),
    ):
        pass


@pytest.mark.parametrize(
    ("cancel_query", "timeout_seconds"),
    [(True, 30), (False, 1)],
    ids=["user-cancel", "statement-timeout"],
)
def test_postgres_query_termination_releases_quota(
    database: tuple[psycopg.Connection[Any], psycopg.Connection[Any], str],
    monkeypatch: pytest.MonkeyPatch,
    request: pytest.FixtureRequest,
    tmp_path: Path,
    cancel_query: bool,
    timeout_seconds: int,
) -> None:
    owner, app, app_dsn = database
    tenant_id, user_id, connection_id, job_id = (uuid4() for _ in range(4))
    owner.execute("INSERT INTO easyquery.organizations VALUES (%s, 'cancel-query')", (tenant_id,))
    owner.execute(
        "INSERT INTO easyquery.memberships (tenant_id, user_id, role) VALUES (%s, %s, 'member')",
        (tenant_id, user_id),
    )
    encryption_key = LocalKeyEncryptionKey("cancel-key", bytes(range(32)))
    encrypted = encryption_key.encrypt(
        b"source-password",
        SecretContext(tenant_id, user_id, "postgres", "database-connection"),
    )
    owner.execute(
        """
        INSERT INTO easyquery.connection_profiles
            (id, tenant_id, owner_id, name, dialect, host, port, username, database_name,
             options, secret_key_id, secret_wrapped_key, secret_ciphertext)
        VALUES (%s, %s, %s, 'source', 'postgres', 'db.example', 5432, 'readonly',
                'analytics', %s, %s, %s, %s)
        """,
        (
            connection_id,
            tenant_id,
            user_id,
            Jsonb({"allowed_objects": []}),
            encrypted.key_id,
            encrypted.wrapped_key,
            encrypted.ciphertext,
        ),
    )
    owner.execute(
        "INSERT INTO easyquery.tenant_usage (tenant_id, active_jobs) VALUES (%s, 1)",
        (tenant_id,),
    )
    owner.execute(
        """
        INSERT INTO easyquery.query_jobs
            (id, tenant_id, owner_id, connection_id, idempotency_key, sql_text, status, state)
        VALUES (%s, %s, %s, %s, 'cancel-query', 'SELECT pg_sleep(30)', 'queued', %s)
        """,
        (
            job_id,
            tenant_id,
            user_id,
            connection_id,
            Jsonb({"timeout_seconds": timeout_seconds}),
        ),
    )
    owner.execute(
        "INSERT INTO easyquery.job_claim_queue (job_id, tenant_id, owner_id) VALUES (%s, %s, %s)",
        (job_id, tenant_id, user_id),
    )
    monkeypatch.setenv("EASYQUERY_SECRET_KEYS", json.dumps({"cancel-key": bytes(range(32)).hex()}))
    monkeypatch.setenv("EASYQUERY_ACTIVE_SECRET_KEY_ID", "cancel-key")
    request.addfinalizer(configured_secret_keys.cache_clear)
    configured_secret_keys.cache_clear()

    def allow_sleep(policy: SqlPolicy, statement: str) -> PolicyDecision:
        assert statement == "SELECT pg_sleep(30)"
        return PolicyDecision(allowed=True)

    def connect_source(**kwargs: object) -> psycopg.Connection[Any]:
        return psycopg.connect(app_dsn)

    monkeypatch.setattr(SqlPolicy, "validate", allow_sleep)
    monkeypatch.setattr("easyquery.worker.connect_postgres", connect_source)
    store = FileResultStore(
        tmp_path / "cancel-results",
        {"cancel-key": encryption_key},
        "cancel-key",
        4096,
    )
    outcomes: list[bool] = []
    worker = threading.Thread(
        target=lambda: outcomes.append(
            run_once(app, app, "worker-cancel", store, application_dsn=app_dsn)
        ),
        daemon=True,
    )
    worker.start()
    deadline = time.monotonic() + 10
    while time.monotonic() < deadline:
        status = owner.execute(
            "SELECT status FROM easyquery.query_jobs WHERE id = %s", (job_id,)
        ).fetchone()
        if status is not None and status[0] == "running":
            if cancel_query:
                owner.execute(
                    "UPDATE easyquery.query_jobs SET status = 'cancel_requested', "
                    "cancel_requested = true WHERE id = %s",
                    (job_id,),
                )
            break
        time.sleep(0.025)
    else:
        pytest.fail("worker did not start the PostgreSQL query")
    worker.join(timeout=10)
    assert not worker.is_alive(), "worker did not stop after query termination"
    assert outcomes == [True]
    expected_status = ("cancelled", "cancelled") if cancel_query else ("failed", "query_timeout")
    assert (
        owner.execute(
            "SELECT status, error_code FROM easyquery.query_jobs WHERE id = %s", (job_id,)
        ).fetchone()
        == expected_status
    )
    assert owner.execute(
        "SELECT active_jobs FROM easyquery.tenant_usage WHERE tenant_id = %s",
        (tenant_id,),
    ).fetchone() == (0,)
    assert owner.execute(
        "SELECT count(*) FROM easyquery.result_snapshots WHERE job_id = %s", (job_id,)
    ).fetchone() == (0,)


def test_odn_handoff_is_browser_bound_and_revalidates_access(
    database: tuple[psycopg.Connection[Any], psycopg.Connection[Any], str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    owner, _, app_dsn = database
    origin = "https://odn.example"
    monkeypatch.setenv("EASYQUERY_ODN_SSO_ORIGIN", origin)
    monkeypatch.setenv("EASYQUERY_ODN_SSO_CLIENT_SECRET", "s" * 48)
    monkeypatch.setenv("EASYQUERY_PUBLIC_ORIGIN", "https://easyquery.test")
    odn_tenant, odn_user, ide_tenant = uuid4(), uuid4(), uuid4()
    identity = VerifiedToken(
        issuer=origin + "/ide-sso",
        subject=f"{odn_tenant}:{odn_user}",
        external_id="",
        email="user@example.test",
        email_verified=True,
        name="User",
    )
    expected_nonce = [""]
    revoked = [False]
    calls: list[tuple[str, str]] = []

    def validate(ticket: str, verifier: str) -> tuple[VerifiedToken, str, int]:
        calls.append((ticket, verifier))
        if revoked[0]:
            raise api.HTTPException(status_code=401, detail="ODN authorization is no longer valid")
        return identity, expected_nonce[0], int(time.time()) + 600

    monkeypatch.setattr(api, "validate_odn_ticket", validate)
    monkeypatch.setattr("easyquery.identity.auth.validate_odn_ticket", validate)
    pool = ConnectionPool(conninfo=app_dsn, min_size=1, max_size=1, open=False)
    pool.open(wait=True, timeout=10)

    def pooled_connection() -> Iterator[psycopg.Connection[Any]]:
        with pool.connection() as conn:
            yield conn

    app.dependency_overrides.clear()
    app.dependency_overrides[database_connection] = pooled_connection
    app.state.database_pool = pool

    async def flow() -> None:
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(
            transport=transport, base_url="https://easyquery.test"
        ) as client:

            async def begin() -> str:
                start = await client.get("/auth/odn/start", follow_redirects=False)
                assert start.status_code == 302
                assert start.headers["location"].startswith(origin + "/auth/ide?")
                params = parse_qs(urlsplit(start.headers["location"]).query)
                expected_nonce[0] = params["nonce"][0]
                state = params["state"][0]
                assert "HttpOnly" in start.headers["set-cookie"]
                assert "Secure" in start.headers["set-cookie"]
                return state

            state = await begin()
            async with httpx.AsyncClient(
                transport=transport, base_url="https://easyquery.test"
            ) as other:
                wrong_browser = await other.get(
                    "/auth/odn/callback", params={"state": state, "ticket": "ticket"}
                )
                assert wrong_browser.status_code == 400
                assert calls == []
            no_membership = await client.get(
                "/auth/odn/callback", params={"state": state, "ticket": "ticket"}
            )
            assert no_membership.status_code == 403
            assert (
                await client.get("/auth/odn/callback", params={"state": state, "ticket": "ticket"})
            ).status_code == 400

            owner.execute("INSERT INTO easyquery.organizations VALUES (%s, 'ide')", (ide_tenant,))
            owner.execute(
                "INSERT INTO easyquery.memberships (tenant_id, user_id, role) VALUES (%s, %s, 'member')",
                (ide_tenant, internal_user_id(identity)),
            )
            state = await begin()
            mismatch = expected_nonce[0]
            expected_nonce[0] = "wrong" * 9
            assert (
                await client.get("/auth/odn/callback", params={"state": state, "ticket": "ticket"})
            ).status_code == 401
            expected_nonce[0] = mismatch

            state = await begin()
            owner.execute(
                "UPDATE easyquery.oidc_login_transactions SET expires_at = now() - interval '1 second' "
                "WHERE state_hash = %s",
                (hashlib.sha256(state.encode("ascii")).digest(),),
            )
            assert (
                await client.get("/auth/odn/callback", params={"state": state, "ticket": "ticket"})
            ).status_code == 400

            state = await begin()
            callback = await client.get(
                "/auth/odn/callback", params={"state": state, "ticket": "ticket"}
            )
            assert callback.status_code == 303
            assert (
                await client.get("/auth/odn/callback", params={"state": state, "ticket": "ticket"})
            ).status_code == 400
            session = await client.get("/auth/session")
            assert session.status_code == 200
            assert session.json()["id"] == str(internal_user_id(identity))
            assert (await client.get("/auth/preview")).status_code == 204
            owner.execute(
                "UPDATE easyquery.memberships SET active = false WHERE tenant_id = %s AND user_id = %s",
                (ide_tenant, internal_user_id(identity)),
            )
            assert (await client.get("/auth/preview")).status_code == 403
            owner.execute(
                "UPDATE easyquery.memberships SET active = true WHERE tenant_id = %s AND user_id = %s",
                (ide_tenant, internal_user_id(identity)),
            )
            revoked[0] = True
            assert (await client.get("/auth/session")).status_code == 401
            logout = await client.post("/auth/logout", headers={"Origin": "https://easyquery.test"})
            assert logout.status_code == 204
            assert owner.execute("SELECT count(*) FROM easyquery.browser_sessions").fetchone() == (
                0,
            )

    try:
        asyncio.run(flow())
    finally:
        app.dependency_overrides.clear()
        pool.close()
        app.state.database_pool = None


def test_oidc_browser_login_uses_pkce_nonce_and_revocable_sessions(
    database: tuple[psycopg.Connection[Any], psycopg.Connection[Any], str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    owner, _, app_dsn = database
    issuer = "https://id.example"
    client_id = "easyquery-client"
    monkeypatch.setenv(
        "EASYQUERY_OIDC_ISSUERS",
        json.dumps(
            {
                issuer: {
                    "jwks_url": "https://id.example/.well-known/jwks.json",
                    "audience": client_id,
                    "tenant_claim": "",
                    "authorization_endpoint": "https://id.example/authorize",
                    "token_endpoint": "https://id.example/token",
                    "client_id": client_id,
                    "redirect_uri": "https://easyquery.test/auth/oidc/callback",
                }
            }
        ),
    )
    monkeypatch.setenv("EASYQUERY_PUBLIC_ORIGIN", "https://easyquery.test")
    private_key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    verifier = TokenVerifier(
        issuer=issuer,
        jwks_url="unused",
        audience=client_id,
        tenant_claim="",
        tenant_claim_required=False,
    )

    class FakeJwks:
        def get_signing_key_from_jwt(self, token: str) -> jwt.PyJWK:
            return jwt.PyJWK.from_dict(
                {
                    **jwt.algorithms.RSAAlgorithm.to_jwk(private_key.public_key(), as_dict=True),
                    "alg": "RS256",
                }
            )

    verifier.__dict__["_jwks"] = FakeJwks()
    monkeypatch.setattr(
        "easyquery.api.trusted_issuers",
        lambda: TrustedIssuers({issuer: verifier}),
    )
    original_async_client = httpx.AsyncClient
    token_responses: list[dict[str, str]] = []
    token_exchange_forms: list[dict[str, str]] = []

    class FakeTokenResponse:
        def raise_for_status(self) -> None:
            return None

        def json(self) -> dict[str, str]:
            return {"id_token": token_responses[-1]["id_token"]}

    class FakeIdentityClient:
        def __init__(self, *, timeout: int, follow_redirects: bool) -> None:
            assert timeout == 10
            assert not follow_redirects

        async def __aenter__(self) -> Self:
            return self

        async def __aexit__(self, *args: object) -> None:
            return None

        async def post(self, url: str, data: dict[str, str]) -> FakeTokenResponse:
            assert url == "https://id.example/token"
            assert data["grant_type"] == "authorization_code"
            assert data["client_id"] == client_id
            assert data["code_verifier"]
            token_exchange_forms.append(data)
            return FakeTokenResponse()

    monkeypatch.setattr("easyquery.api.httpx.AsyncClient", FakeIdentityClient)
    pool = ConnectionPool(conninfo=app_dsn, min_size=1, max_size=1, open=False)
    pool.open(wait=True, timeout=10)

    def pooled_connection() -> Iterator[psycopg.Connection[Any]]:
        with pool.connection() as conn:
            yield conn

    app.dependency_overrides.clear()
    app.dependency_overrides[database_connection] = pooled_connection
    app.state.database_pool = pool

    async def request_flow() -> tuple[
        httpx.Response, httpx.Response, httpx.Response, httpx.Response, httpx.Response
    ]:
        transport = httpx.ASGITransport(app=app)
        async with original_async_client(
            transport=transport, base_url="https://easyquery.test"
        ) as client:
            start = await client.get(
                "/auth/oidc/start",
                params={"issuer": issuer},
                follow_redirects=False,
            )
            state_cookie = start.headers["set-cookie"]
            assert "__Host-easyquery-oidc-" in state_cookie
            assert "HttpOnly" in state_cookie and "Secure" in state_cookie
            assert "SameSite=lax" in state_cookie and "Path=/" in state_cookie
            assert "Domain=" not in state_cookie
            params = parse_qs(urlsplit(start.headers["location"]).query)
            state = params["state"][0]
            nonce = params["nonce"][0]
            verifier_row = owner.execute(
                "SELECT code_verifier FROM easyquery.oidc_login_transactions WHERE state_hash = %s",
                (hashlib.sha256(state.encode("ascii")).digest(),),
            ).fetchone()
            assert verifier_row is not None
            token_responses.append(
                {
                    "id_token": jwt.encode(
                        {
                            "iss": issuer,
                            "sub": "browser-user",
                            "aud": client_id,
                            "iat": int(time.time()),
                            "exp": int(time.time()) + 300,
                            "nonce": nonce,
                            "email": "browser@example.test",
                            "email_verified": True,
                        },
                        private_key,
                        algorithm="RS256",
                    )
                }
            )
            async with original_async_client(
                transport=transport, base_url="https://easyquery.test"
            ) as other_browser:
                misplaced = await other_browser.get(
                    "/auth/oidc/callback",
                    params={"code": "authorization-code", "state": state},
                    follow_redirects=False,
                )
                assert misplaced.status_code == 400
                assert token_exchange_forms == []
            callback = await client.get(
                "/auth/oidc/callback",
                params={"code": "authorization-code", "state": state},
                follow_redirects=False,
            )
            assert token_exchange_forms[-1]["code_verifier"] == verifier_row[0]
            replay = await client.get(
                "/auth/oidc/callback",
                params={"code": "authorization-code", "state": state},
                follow_redirects=False,
            )
            session = await client.get("/auth/session")
            denied_logout = await client.post(
                "/auth/logout", headers={"origin": "https://attacker.test"}
            )
            logout = await client.post("/auth/logout", headers={"origin": "https://easyquery.test"})
            return callback, replay, session, denied_logout, logout

    try:
        callback, replay, session, denied_logout, logout = asyncio.run(request_flow())
        assert callback.status_code == 303
        assert callback.headers["location"] == "/"
        assert replay.status_code == 400
        cookie = callback.headers["set-cookie"]
        assert "HttpOnly" in cookie and "Secure" in cookie and "SameSite=lax" in cookie
        assert session.status_code == 200
        assert session.json()["email"] == "browser@example.test"
        assert denied_logout.status_code == 403
        assert logout.status_code == 204
        assert owner.execute("SELECT count(*) FROM easyquery.browser_sessions").fetchone() == (0,)
        assert owner.execute(
            "SELECT count(*) FROM easyquery.oidc_login_transactions"
        ).fetchone() == (0,)
    finally:
        app.dependency_overrides.clear()
        del app.state.database_pool
        pool.close()


def test_database_role_bootstrap_uses_least_privilege(
    database: tuple[psycopg.Connection[Any], psycopg.Connection[Any], str],
    tmp_path: Path,
) -> None:
    owner, _, _ = database
    names = list(ROLE_PASSWORD_ENV)
    existing = owner.execute(
        "SELECT rolname FROM pg_catalog.pg_roles WHERE rolname = ANY(%s)",
        (names,),
    ).fetchall()
    assert existing == [], "dedicated PostgreSQL test cluster already has service roles"
    passwords = {role: f"test-only-{uuid4().hex}" for role in names}
    try:
        provision_roles(owner, passwords)
        apply_application_grants(owner)
        attributes = {
            row[0]: (row[1], row[2], row[3])
            for row in owner.execute(
                "SELECT rolname, rolsuper, rolbypassrls, rolcanlogin "
                "FROM pg_catalog.pg_roles WHERE rolname = ANY(%s)",
                (names,),
            )
        }
        assert attributes["easyquery_api"] == (False, False, True)
        assert attributes["easyquery_worker"] == (False, False, True)
        assert attributes["easyquery_worker_queue"] == (False, False, True)
        assert attributes["easyquery_provisioner"] == (False, False, True)
        assert attributes["easyquery_migrations"] == (False, True, True)
        assert attributes["easyquery_result_maintenance"] == (False, True, True)
        assert owner.execute(
            "SELECT has_table_privilege('easyquery_api', "
            "'easyquery.oidc_login_transactions', 'UPDATE')"
        ).fetchone() == (False,)
        for role in ("easyquery_api", "easyquery_worker"):
            assert owner.execute(
                "SELECT has_column_privilege(%s, 'easyquery.tenant_usage', "
                "'max_bigquery_bytes', 'UPDATE')",
                (role,),
            ).fetchone() == (False,)
        assert owner.execute(
            "SELECT has_function_privilege('easyquery_worker_queue', "
            "'easyquery.fail_revoked_query_job(uuid,uuid,uuid,text,bigint)', 'EXECUTE')"
        ).fetchone() == (True,)
        assert owner.execute(
            "SELECT has_function_privilege('easyquery_worker', "
            "'easyquery.renew_query_job_lease(uuid,uuid,text,bigint,integer)', 'EXECUTE')"
        ).fetchone() == (True,)
        assert owner.execute(
            "SELECT has_function_privilege('easyquery_api', "
            "'easyquery.renew_query_job_lease(uuid,uuid,text,bigint,integer)', 'EXECUTE')"
        ).fetchone() == (False,)
        assert owner.execute(
            "SELECT has_table_privilege('easyquery_provisioner', "
            "'easyquery.organizations', 'INSERT')"
        ).fetchone() == (False,)
        assert owner.execute(
            "SELECT has_function_privilege('easyquery_provisioner', "
            "'easyquery.provision_member(uuid,text,uuid,text)', 'EXECUTE')"
        ).fetchone() == (True,)
        api_dsn = make_conninfo(
            os.environ["EASYQUERY_TEST_DATABASE_URL"],
            user="easyquery_api",
            password=passwords["easyquery_api"],
        )
        with psycopg.connect(api_dsn) as api:
            assert api.execute("SELECT current_user").fetchone() == ("easyquery_api",)
        maintenance_dsn = make_conninfo(
            os.environ["EASYQUERY_TEST_DATABASE_URL"],
            user="easyquery_result_maintenance",
            password=passwords["easyquery_result_maintenance"],
        )
        store = FileResultStore(
            tmp_path / "results",
            {"test-key": LocalKeyEncryptionKey("test-key", bytes(range(32)))},
            "test-key",
            4096,
        )
        with psycopg.connect(maintenance_dsn, autocommit=True) as maintenance:
            assert cleanup_expired_snapshots(maintenance, store) == 0
        provisioner_dsn = make_conninfo(
            os.environ["EASYQUERY_TEST_DATABASE_URL"],
            user="easyquery_provisioner",
            password=passwords["easyquery_provisioner"],
        )
        tenant_id = uuid4()
        with psycopg.connect(provisioner_dsn, autocommit=True) as provisioner:
            with pytest.raises(psycopg.errors.InsufficientPrivilege):
                provisioner.execute(
                    "INSERT INTO easyquery.organizations (id, name) VALUES (%s, 'direct')",
                    (uuid4(),),
                )
            user_id = provision_member(
                provisioner,
                tenant_id,
                "Example organization",
                "https://id.example",
                "local-subject",
                "admin",
            )
        assert owner.execute(
            "SELECT name FROM easyquery.organizations WHERE id = %s",
            (tenant_id,),
        ).fetchone() == ("Example organization",)
        assert owner.execute(
            "SELECT role, active FROM easyquery.memberships WHERE tenant_id = %s AND user_id = %s",
            (tenant_id, user_id),
        ).fetchone() == ("admin", True)
    finally:
        for role in names:
            if owner.execute(
                "SELECT 1 FROM pg_catalog.pg_roles WHERE rolname = %s", (role,)
            ).fetchone():
                owner.execute(sql.SQL("DROP OWNED BY {}").format(sql.Identifier(role)))
                owner.execute(sql.SQL("DROP ROLE {}").format(sql.Identifier(role)))


def test_database_bootstrap_runs_migrations_as_restricted_role(
    database: tuple[psycopg.Connection[Any], psycopg.Connection[Any], str],
) -> None:
    owner, _, _ = database
    test_database = "easyquery_bootstrap_test"
    dsn = make_conninfo(os.environ["EASYQUERY_TEST_DATABASE_URL"], dbname=test_database)
    assert owner.execute(
        "SELECT EXISTS (SELECT 1 FROM pg_catalog.pg_database WHERE datname = %s)",
        (test_database,),
    ).fetchone() == (False,)
    role_names = list(ROLE_PASSWORD_ENV)
    assert (
        owner.execute(
            "SELECT rolname FROM pg_catalog.pg_roles WHERE rolname = ANY(%s)",
            (role_names,),
        ).fetchall()
        == []
    )
    passwords = {role: f"test-only-{uuid4().hex}" for role in role_names}
    owner.execute(sql.SQL("CREATE DATABASE {}").format(sql.Identifier(test_database)))
    try:
        applied = bootstrap_database(dsn, passwords)
        assert set(applied) == {path.stem for path in MIGRATIONS_DIR.glob("*.sql")}
        with psycopg.connect(dsn, autocommit=True) as bootstrapped:
            assert bootstrapped.execute(
                "SELECT count(*) FROM easyquery.schema_migrations"
            ).fetchone() == (len(applied),)
            assert bootstrapped.execute(
                "SELECT has_database_privilege('easyquery_api', current_database(), 'CONNECT')"
            ).fetchone() == (True,)
            assert bootstrapped.execute(
                "SELECT has_database_privilege('easyquery_migrations', "
                "current_database(), 'CREATE')"
            ).fetchone() == (False,)
            assert bootstrapped.execute(
                "SELECT has_table_privilege('easyquery_api', "
                "'easyquery.browser_sessions', 'SELECT')"
            ).fetchone() == (True,)
    finally:
        owner.execute(
            sql.SQL("DROP DATABASE IF EXISTS {} WITH (FORCE)").format(sql.Identifier(test_database))
        )
        for role in role_names:
            if owner.execute(
                "SELECT 1 FROM pg_catalog.pg_roles WHERE rolname = %s", (role,)
            ).fetchone():
                owner.execute(sql.SQL("DROP ROLE {}").format(sql.Identifier(role)))


def test_database_role_bootstrap_rejects_non_superusers(
    database: tuple[psycopg.Connection[Any], psycopg.Connection[Any], str],
) -> None:
    _, app, _ = database
    passwords = {role: f"test-only-{uuid4().hex}" for role in ROLE_PASSWORD_ENV}
    with pytest.raises(PermissionError, match="requires a superuser"):
        provision_roles(app, passwords)


def test_rejects_privileged_role_and_nested_context(
    database: tuple[psycopg.Connection[Any], psycopg.Connection[Any], str],
) -> None:
    owner, app, _ = database
    context = TenantContext(uuid4(), uuid4())
    with (
        pytest.raises(RuntimeError, match="must not own or bypass"),
        tenant_transaction(owner, context),
    ):
        pass
    with (
        app.transaction(),
        pytest.raises(ValueError, match="idle connection"),
        tenant_transaction(app, context),
    ):
        pass


def test_stale_session_settings_are_rejected(
    database: tuple[psycopg.Connection[Any], psycopg.Connection[Any], str],
) -> None:
    _, app, _ = database
    app.execute("SELECT set_config('easyquery.tenant_id', %s, false)", (str(uuid4()),))
    app.commit()
    with (
        pytest.raises(RuntimeError, match="stale tenant context"),
        tenant_transaction(app, TenantContext(uuid4(), uuid4())),
    ):
        pass


def test_migrations_are_idempotent_and_reject_history_changes(
    database: tuple[psycopg.Connection[Any], psycopg.Connection[Any], str], tmp_path: Path
) -> None:
    owner, _, _ = database
    for migration in MIGRATIONS_DIR.glob("*.sql"):
        shutil.copy(migration, tmp_path / migration.name)
    migration = tmp_path / "0001_tenancy.sql"
    assert migrate(owner, tmp_path) == []
    migration.write_text(migration.read_text() + "\n-- changed\n")
    with pytest.raises(ValueError, match="missing or changed"):
        migrate(owner, tmp_path)
    shutil.copy(MIGRATIONS_DIR / migration.name, migration)
    next_number = max(int(path.stem[:4]) for path in MIGRATIONS_DIR.glob("*.sql")) + 1
    later = f"{next_number:04d}_later"
    (tmp_path / f"{later}.sql").write_text("SELECT 1;")
    assert migrate(owner, tmp_path) == [later]
    (tmp_path / "0000_earlier.sql").write_text("SELECT 1;")
    with pytest.raises(ValueError, match="out-of-order"):
        migrate(owner, tmp_path)


def test_saved_query_upgrade_backfills_history_and_rejects_duplicate_names(
    database: tuple[psycopg.Connection[Any], psycopg.Connection[Any], str], tmp_path: Path
) -> None:
    owner, _, _ = database
    test_database = f"eq_upgrade_{uuid4().hex}"
    role = f"eq_migration_{uuid4().hex}"
    dsn = make_conninfo(os.environ["EASYQUERY_TEST_DATABASE_URL"], dbname=test_database)
    owner.execute(sql.SQL("CREATE ROLE {} NOLOGIN").format(sql.Identifier(role)))
    owner.execute(sql.SQL("CREATE DATABASE {}").format(sql.Identifier(test_database)))
    try:
        owner.execute(
            sql.SQL("GRANT CREATE ON DATABASE {} TO {}").format(
                sql.Identifier(test_database), sql.Identifier(role)
            )
        )
        for path in MIGRATIONS_DIR.glob("*.sql"):
            if path.name < "0007_saved_queries.sql":
                shutil.copy(path, tmp_path / path.name)
        tenant_id, user_id, first_id, duplicate_id = (uuid4() for _ in range(4))
        with psycopg.connect(dsn, autocommit=True) as conn:
            conn.execute(sql.SQL("SET ROLE {}").format(sql.Identifier(role)))
            migrate(conn, tmp_path)
            conn.execute("RESET ROLE")
            conn.execute("INSERT INTO easyquery.organizations VALUES (%s, 'test')", (tenant_id,))
            conn.execute(
                "INSERT INTO easyquery.memberships (tenant_id, user_id, role) "
                "VALUES (%s, %s, 'member')",
                (tenant_id, user_id),
            )
            conn.execute(
                "INSERT INTO easyquery.saved_queries VALUES "
                "(%s, %s, %s, 'same', 'SELECT 1'), (%s, %s, %s, 'same', 'SELECT 2')",
                (first_id, tenant_id, user_id, duplicate_id, tenant_id, user_id),
            )
            shutil.copy(MIGRATIONS_DIR / "0007_saved_queries.sql", tmp_path)
            conn.execute(sql.SQL("SET ROLE {}").format(sql.Identifier(role)))
            with pytest.raises(psycopg.errors.UniqueViolation):
                migrate(conn, tmp_path)
            conn.execute("RESET ROLE")
            assert conn.execute("SELECT count(*) FROM easyquery.saved_queries").fetchone() == (2,)
            conn.execute("DELETE FROM easyquery.saved_queries WHERE id = %s", (duplicate_id,))
            conn.execute(sql.SQL("SET ROLE {}").format(sql.Identifier(role)))
            assert migrate(conn, tmp_path) == ["0007_saved_queries"]
            conn.execute("RESET ROLE")
            assert conn.execute(
                "SELECT query_id, version, sql_text FROM easyquery.saved_query_versions"
            ).fetchall() == [(first_id, 1, "SELECT 1")]
            assert conn.execute(
                "SELECT relforcerowsecurity FROM pg_class "
                "WHERE oid = 'easyquery.saved_queries'::regclass"
            ).fetchone() == (True,)
    finally:
        owner.execute(
            sql.SQL("DROP DATABASE IF EXISTS {} WITH (FORCE)").format(sql.Identifier(test_database))
        )
        owner.execute(sql.SQL("DROP ROLE {}").format(sql.Identifier(role)))


def test_connection_job_guard_upgrades_existing_history(
    database: tuple[psycopg.Connection[Any], psycopg.Connection[Any], str], tmp_path: Path
) -> None:
    owner, _, _ = database
    test_database = f"eq_upgrade_{uuid4().hex}"
    role = f"eq_migration_{uuid4().hex}"
    dsn = make_conninfo(os.environ["EASYQUERY_TEST_DATABASE_URL"], dbname=test_database)
    owner.execute(sql.SQL("CREATE ROLE {} NOLOGIN").format(sql.Identifier(role)))
    owner.execute(sql.SQL("CREATE DATABASE {}").format(sql.Identifier(test_database)))
    try:
        owner.execute(
            sql.SQL("GRANT CREATE ON DATABASE {} TO {}").format(
                sql.Identifier(test_database), sql.Identifier(role)
            )
        )
        for path in MIGRATIONS_DIR.glob("*.sql"):
            if path.name < "0009_preserve_connection_jobs.sql":
                shutil.copy(path, tmp_path / path.name)
        tenant_id, user_id, connection_id, job_id = (uuid4() for _ in range(4))
        with psycopg.connect(dsn, autocommit=True) as conn:
            conn.execute(sql.SQL("SET ROLE {}").format(sql.Identifier(role)))
            migrate(conn, tmp_path)
            conn.execute("RESET ROLE")
            conn.execute("INSERT INTO easyquery.organizations VALUES (%s, 'test')", (tenant_id,))
            conn.execute(
                "INSERT INTO easyquery.memberships (tenant_id, user_id, role) "
                "VALUES (%s, %s, 'member')",
                (tenant_id, user_id),
            )
            conn.execute(
                "INSERT INTO easyquery.connection_profiles (id, tenant_id, owner_id, name, dialect) "
                "VALUES (%s, %s, %s, 'existing', 'bigquery')",
                (connection_id, tenant_id, user_id),
            )
            conn.execute(
                "INSERT INTO easyquery.query_jobs "
                "(id, tenant_id, owner_id, connection_id, idempotency_key, sql_text, status) "
                "VALUES (%s, %s, %s, %s, 'existing', 'SELECT 1', 'succeeded')",
                (job_id, tenant_id, user_id, connection_id),
            )
            shutil.copy(MIGRATIONS_DIR / "0009_preserve_connection_jobs.sql", tmp_path)
            conn.execute(sql.SQL("SET ROLE {}").format(sql.Identifier(role)))
            assert migrate(conn, tmp_path) == ["0009_preserve_connection_jobs"]
            assert migrate(conn, tmp_path) == []
            conn.execute("RESET ROLE")
            with pytest.raises(psycopg.errors.ForeignKeyViolation):
                conn.execute(
                    "DELETE FROM easyquery.connection_profiles WHERE id = %s", (connection_id,)
                )
            assert conn.execute(
                "SELECT connection_id, status FROM easyquery.query_jobs WHERE id = %s", (job_id,)
            ).fetchone() == (connection_id, "succeeded")
    finally:
        owner.execute(
            sql.SQL("DROP DATABASE IF EXISTS {} WITH (FORCE)").format(sql.Identifier(test_database))
        )
        owner.execute(sql.SQL("DROP ROLE {}").format(sql.Identifier(role)))


def test_migration_failure_rolls_back_all_pending_versions(
    database: tuple[psycopg.Connection[Any], psycopg.Connection[Any], str], tmp_path: Path
) -> None:
    owner, _, _ = database
    for migration in MIGRATIONS_DIR.glob("*.sql"):
        shutil.copy(migration, tmp_path / migration.name)
    migrations = list(MIGRATIONS_DIR.glob("*.sql"))
    next_number = max(int(path.stem[:4]) for path in migrations) + 1
    (tmp_path / f"{next_number:04d}_create.sql").write_text(
        "CREATE TABLE easyquery.temporary_check (id int);"
    )
    (tmp_path / f"{next_number + 1:04d}_fail.sql").write_text("THIS IS NOT SQL;")
    with pytest.raises(psycopg.errors.SyntaxError):
        migrate(owner, tmp_path)
    assert owner.execute("SELECT to_regclass('easyquery.temporary_check')").fetchone()[0] is None
    assert owner.execute("SELECT count(*) FROM easyquery.schema_migrations").fetchone()[0] == len(
        migrations
    )


def test_operator_can_provision_an_oidc_subject(
    database: tuple[psycopg.Connection[Any], psycopg.Connection[Any], str],
) -> None:
    owner, app, _ = database
    tenant_id = uuid4()
    identity = VerifiedToken(
        issuer="https://id.example",
        subject="user-123",
        external_id="",
        email=None,
        email_verified=False,
        name=None,
    )
    user_id = provision_member(
        owner,
        tenant_id,
        "Example Organization",
        identity.issuer,
        identity.subject,
        "admin",
    )
    assert user_id == internal_user_id(identity)
    assert owner.execute(
        "SELECT role, active FROM easyquery.memberships WHERE tenant_id = %s AND user_id = %s",
        (tenant_id, user_id),
    ).fetchone() == ("admin", True)
    with tenant_transaction(app, TenantContext(tenant_id, user_id)) as conn:
        assert conn.execute(
            "SELECT name FROM easyquery.organizations WHERE id = %s", (tenant_id,)
        ).fetchone() == ("Example Organization",)
