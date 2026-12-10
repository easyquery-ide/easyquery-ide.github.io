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
from uuid import uuid4

import httpx
import jwt
import psycopg
import pytest
from cryptography.hazmat.primitives.asymmetric import rsa
from psycopg import sql
from psycopg.conninfo import conninfo_to_dict, make_conninfo
from psycopg.types.json import Jsonb
from psycopg_pool import ConnectionPool

from easyquery import api
from easyquery.api import app, database_connection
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
            assert page.status_code == 200
            assert page.json()["rows"] == [['second,\n"quoted"', None, ""]]
            assert page.json()["has_more"] is False
            assert exported.status_code == 200
            assert exported.headers["content-type"].startswith("text/csv")
            assert exported.headers["content-disposition"].endswith(f'{job_id}.csv"')
            assert exported.headers["cache-control"] == "no-store"
            assert exported.headers["x-easyquery-result-truncated"] == "true"
            assert exported.headers["x-easyquery-result-expires-at"]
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
            assert empty.status_code == 200
            assert empty.headers["x-easyquery-result-truncated"] == "false"
            assert list(csv.reader(io.StringIO(empty.text, newline=""))) == [
                ["value", "value", "=header"]
            ]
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
            current_identity[0] = identity
            owner.execute(
                "DELETE FROM easyquery.connection_grants "
                "WHERE tenant_id = %s AND connection_id = %s AND user_id = %s",
                (tenant_id, connection_id, user_id),
            )
            assert (await client.get(f"{path}/rows")).status_code == 404
            assert (await client.get(f"{path}/export")).status_code == 404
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

    try:
        asyncio.run(request())
    finally:
        app.dependency_overrides.clear()
        pool.close()
        configured_secret_keys.cache_clear()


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
    finally:
        app.dependency_overrides.clear()
        pool.close()
        configured_secret_keys.cache_clear()
    assert created.status_code == 201
    assert listed.status_code == 200
    assert denied.status_code == 403
    assert updated.status_code == 204
    assert removed.status_code == 204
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
        is None
    )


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
    "kms_failure",
    ["none", "connection-secret", "result-encryption"],
)
def test_postgres_worker_executes_and_publishes_bounded_results(
    database: tuple[psycopg.Connection[Any], psycopg.Connection[Any], str],
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    kms_failure: Literal["none", "connection-secret", "result-encryption"],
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

    if kms_failure == "connection-secret":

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
        if kms_failure == "result-encryption"
        else encryption_key
    )
    store = FileResultStore(
        tmp_path / "worker-results",
        {"worker-key": result_key},
        "worker-key",
        4096,
    )

    assert run_once(app, app, "worker-test", store)
    job = owner.execute(
        "SELECT status, error_code FROM easyquery.query_jobs WHERE id = %s",
        (job_id,),
    ).fetchone()
    if kms_failure == "connection-secret":
        assert job == ("failed", "connection_secret_unavailable")
        assert connect_args == []
        assert owner.execute(
            "SELECT count(*) FROM easyquery.result_snapshots WHERE job_id = %s",
            (job_id,),
        ).fetchone() == (0,)
    elif kms_failure == "result-encryption":
        assert job == ("failed", "result_encryption_unavailable")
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
    if kms_failure == "connection-secret":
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
        assert len(applied) == 6
        with psycopg.connect(dsn, autocommit=True) as bootstrapped:
            assert bootstrapped.execute(
                "SELECT count(*) FROM easyquery.schema_migrations"
            ).fetchone() == (6,)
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
    (tmp_path / "0007_later.sql").write_text("SELECT 1;")
    assert migrate(owner, tmp_path) == ["0007_later"]
    (tmp_path / "0000_earlier.sql").write_text("SELECT 1;")
    with pytest.raises(ValueError, match="out-of-order"):
        migrate(owner, tmp_path)


def test_migration_failure_rolls_back_all_pending_versions(
    database: tuple[psycopg.Connection[Any], psycopg.Connection[Any], str], tmp_path: Path
) -> None:
    owner, _, _ = database
    for migration in MIGRATIONS_DIR.glob("*.sql"):
        shutil.copy(migration, tmp_path / migration.name)
    (tmp_path / "0007_create.sql").write_text("CREATE TABLE easyquery.temporary_check (id int);")
    (tmp_path / "0008_fail.sql").write_text("THIS IS NOT SQL;")
    with pytest.raises(psycopg.errors.SyntaxError):
        migrate(owner, tmp_path)
    assert owner.execute("SELECT to_regclass('easyquery.temporary_check')").fetchone()[0] is None
    assert owner.execute("SELECT count(*) FROM easyquery.schema_migrations").fetchone()[0] == 6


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
