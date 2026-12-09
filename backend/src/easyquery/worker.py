"""Lease-fenced query job worker with bounded PostgreSQL read-only execution."""

import logging
import os
import threading
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any
from uuid import UUID, uuid4

import psycopg
from cryptography.exceptions import InvalidTag
from psycopg.pq import TransactionStatus
from psycopg_pool import ConnectionPool

from easyquery.connectors.postgres import (
    SourceConnectionError,
    SourceQueryError,
    connect_postgres,
    stream_query,
)
from easyquery.egress import DestinationError
from easyquery.policy import SqlPolicy
from easyquery.result_service import (
    JobCancelled,
    JobFenceLost,
    ResultQuotaExceeded,
    persist_result_snapshot,
)
from easyquery.results import FileResultStore
from easyquery.secrets import (
    EncryptedSecret,
    SecretContext,
    SecretKeyProviderError,
    configured_secret_keys,
)
from easyquery.tenancy import TenantAccessDenied, TenantContext, tenant_transaction

_LOG = logging.getLogger("easyquery.worker")
_LEASE_SECONDS = 60
_EXECUTION_LEASE_SECONDS = 360
_LEASE_RENEWAL_INTERVAL_SECONDS = 30
_CANCEL_POLL_SECONDS = 0.25


@dataclass(frozen=True)
class ClaimedJob:
    job_id: UUID
    tenant_id: UUID
    owner_id: UUID
    lease_owner: str
    lease_generation: int
    lease_expires_at: Any


def claim_job(
    conn: psycopg.Connection[tuple[Any, ...]],
    worker_id: str,
    lease_seconds: int = _LEASE_SECONDS,
) -> ClaimedJob | None:
    """Atomically lease the oldest available job; the queue row contains no SQL or secrets."""
    if conn.info.transaction_status != TransactionStatus.IDLE:
        raise ValueError("job claim requires an idle queue connection")
    if not worker_id or not 1 <= lease_seconds <= 3600:
        raise ValueError("a worker ID and lease between 1 and 3600 seconds are required")
    with conn.transaction():
        row = conn.execute(
            """
            WITH candidate AS (
                SELECT job_id
                FROM easyquery.job_claim_queue
                WHERE lease_expires_at IS NULL OR lease_expires_at < now()
                ORDER BY created_at, job_id
                FOR UPDATE SKIP LOCKED
                LIMIT 1
            )
            UPDATE easyquery.job_claim_queue q
            SET lease_owner = %s,
                lease_generation = q.lease_generation + 1,
                lease_expires_at = now() + make_interval(secs => %s)
            FROM candidate
            WHERE q.job_id = candidate.job_id
            RETURNING q.job_id, q.tenant_id, q.owner_id, q.lease_owner,
                      q.lease_generation, q.lease_expires_at
            """,
            (worker_id, lease_seconds),
        ).fetchone()
    return ClaimedJob(*row) if row is not None else None


def process_claimed_job(
    app_conn: psycopg.Connection[tuple[Any, ...]],
    claim: ClaimedJob,
) -> str:
    """Advance a claim without submitting SQL when no adapter is installed."""
    context = TenantContext(claim.tenant_id, claim.owner_id)
    with tenant_transaction(app_conn, context) as scoped:
        row = scoped.execute(
            "SELECT status, lease_generation FROM easyquery.query_jobs "
            "WHERE tenant_id = %s AND id = %s FOR UPDATE",
            (claim.tenant_id, claim.job_id),
        ).fetchone()
        if row is None:
            return "missing"
        status, generation = row
        if (
            status in {"submitting", "running", "cancel_requested"}
            and generation < claim.lease_generation
        ):
            if _mark_uncertain_execution(scoped, claim):
                return "unknown"
            return "fenced"
        if status == "queued" and generation < claim.lease_generation:
            updated = scoped.execute(
                """
                UPDATE easyquery.query_jobs
                SET status = 'failed', error_code = 'connector_unavailable',
                    lease_generation = %s, lease_owner = %s,
                    lease_expires_at = %s, updated_at = now()
                WHERE tenant_id = %s AND id = %s AND status = 'queued'
                  AND lease_generation < %s
                """,
                (
                    claim.lease_generation,
                    claim.lease_owner,
                    claim.lease_expires_at,
                    claim.tenant_id,
                    claim.job_id,
                    claim.lease_generation,
                ),
            )
            if updated.rowcount:
                _release_active_slot(scoped, claim.tenant_id)
                return "failed"
            return "fenced"
        if status == "cancelled":
            return "cancelled"
        return "unchanged"


def _release_active_slot(conn: psycopg.Connection[tuple[Any, ...]], tenant_id: UUID) -> None:
    conn.execute(
        "UPDATE easyquery.tenant_usage SET active_jobs = GREATEST(active_jobs - 1, 0), "
        "updated_at = now() WHERE tenant_id = %s",
        (tenant_id,),
    )


def _mark_uncertain_execution(
    conn: psycopg.Connection[tuple[Any, ...]],
    claim: ClaimedJob,
) -> bool:
    updated = conn.execute(
        """
        UPDATE easyquery.query_jobs
        SET status = 'unknown', error_code = 'execution_outcome_unknown',
            lease_generation = %s, lease_owner = %s,
            lease_expires_at = %s, updated_at = now()
        WHERE tenant_id = %s AND id = %s AND lease_generation < %s
          AND status IN ('submitting', 'running', 'cancel_requested')
          AND (lease_expires_at IS NULL OR lease_expires_at <= now())
        """,
        (
            claim.lease_generation,
            claim.lease_owner,
            claim.lease_expires_at,
            claim.tenant_id,
            claim.job_id,
            claim.lease_generation,
        ),
    )
    if not updated.rowcount:
        return False
    _release_active_slot(conn, claim.tenant_id)
    return True


def run_once(
    queue_conn: psycopg.Connection[tuple[Any, ...]],
    app_conn: psycopg.Connection[tuple[Any, ...]],
    worker_id: str,
    result_store: FileResultStore | None = None,
    application_dsn: str | None = None,
) -> bool:
    claim = claim_job(
        queue_conn,
        worker_id,
        _EXECUTION_LEASE_SECONDS if result_store is not None else _LEASE_SECONDS,
    )
    if claim is None:
        return False
    try:
        if result_store is None:
            result = process_claimed_job(app_conn, claim)
        else:
            result = execute_claimed_job(app_conn, claim, result_store, application_dsn)
    except TenantAccessDenied:
        result = (
            "membership_revoked"
            if _fail_revoked_claim(queue_conn, claim)
            else "membership_revoked_fenced"
        )
    with queue_conn.transaction():
        queue_conn.execute(
            """
            DELETE FROM easyquery.job_claim_queue
            WHERE job_id = %s AND lease_owner = %s AND lease_generation = %s
            """,
            (claim.job_id, claim.lease_owner, claim.lease_generation),
        )
    _LOG.info("Processed query job %s with outcome %s", claim.job_id, result)
    return True


def execute_claimed_job(
    app_conn: psycopg.Connection[tuple[Any, ...]],
    claim: ClaimedJob,
    result_store: FileResultStore,
    application_dsn: str | None = None,
) -> str:
    """Execute one supported read-only source query and publish its bounded snapshot."""
    context = TenantContext(claim.tenant_id, claim.owner_id)
    with tenant_transaction(app_conn, context) as scoped:
        job = scoped.execute(
            "SELECT status, lease_generation, sql_text, state FROM easyquery.query_jobs "
            "WHERE tenant_id = %s AND id = %s FOR UPDATE",
            (claim.tenant_id, claim.job_id),
        ).fetchone()
        if job is None:
            return "missing"
        status, generation, statement, state = job
        if (
            status in {"submitting", "running", "cancel_requested"}
            and generation < claim.lease_generation
        ):
            if _mark_uncertain_execution(scoped, claim):
                return "unknown"
            return "fenced"
        if status != "queued" or generation >= claim.lease_generation:
            return "fenced"
        profile = scoped.execute(
            """
            SELECT p.owner_id, p.dialect, p.host, p.port, p.database_name, p.username,
                   p.options, p.secret_key_id, p.secret_wrapped_key, p.secret_ciphertext
            FROM easyquery.connection_profiles p
            JOIN easyquery.query_jobs j
              ON j.tenant_id = p.tenant_id AND j.connection_id = p.id
            WHERE j.tenant_id = %s AND j.id = %s
            """,
            (claim.tenant_id, claim.job_id),
        ).fetchone()
        if profile is None:
            updated = scoped.execute(
                """
                UPDATE easyquery.query_jobs
                SET status = 'failed', error_code = 'connection_unavailable',
                    lease_owner = NULL, lease_expires_at = NULL, updated_at = now()
                WHERE tenant_id = %s AND id = %s AND lease_owner = %s
                  AND lease_generation = %s AND %s > now()
                """,
                (
                    claim.tenant_id,
                    claim.job_id,
                    claim.lease_owner,
                    claim.lease_generation,
                    claim.lease_expires_at,
                ),
            )
            if updated.rowcount:
                _release_active_slot(scoped, claim.tenant_id)
                return "failed"
            return "fenced"
        updated = scoped.execute(
            """
            UPDATE easyquery.query_jobs
            SET status = 'submitting', lease_owner = %s, lease_generation = %s,
                lease_expires_at = %s, updated_at = now()
            WHERE tenant_id = %s AND id = %s AND status = 'queued'
              AND lease_generation < %s AND %s > now()
            """,
            (
                claim.lease_owner,
                claim.lease_generation,
                claim.lease_expires_at,
                claim.tenant_id,
                claim.job_id,
                claim.lease_generation,
                claim.lease_expires_at,
            ),
        )
        if not updated.rowcount:
            return "fenced"

    (
        profile_owner,
        dialect,
        host,
        port,
        database,
        username,
        options,
        key_id,
        wrapped_key,
        ciphertext,
    ) = profile
    if dialect != "postgres":
        return _finish_claim(app_conn, context, claim, "failed", "connector_unavailable")
    if not isinstance(host, str) or type(port) is not int:
        return _finish_claim(app_conn, context, claim, "failed", "connection_configuration_invalid")
    if not all(isinstance(item, str) for item in (database, username, key_id)):
        return _finish_claim(app_conn, context, claim, "failed", "connection_configuration_invalid")
    if not isinstance(wrapped_key, bytes) or not isinstance(ciphertext, bytes):
        return _finish_claim(app_conn, context, claim, "failed", "connection_secret_unavailable")
    if not isinstance(options, dict) or not isinstance(options.get("allowed_objects"), list):
        return _finish_claim(app_conn, context, claim, "failed", "connection_configuration_invalid")
    try:
        decision = SqlPolicy(
            dialect="postgres",
            allowed_objects=frozenset(options.get("allowed_objects", [])),
        ).validate(statement)
        if not decision.allowed:
            return _finish_claim(app_conn, context, claim, "failed", "sql_policy_denied")
        keys, _ = configured_secret_keys()
        key = keys.get(key_id)
        if key is None:
            return _finish_claim(
                app_conn, context, claim, "failed", "connection_secret_unavailable"
            )
        password = key.decrypt(
            EncryptedSecret(key_id, wrapped_key, ciphertext),
            SecretContext(
                claim.tenant_id,
                profile_owner,
                dialect,
                "database-connection",
            ),
        ).decode("utf-8")
    except (
        InvalidTag,
        SecretKeyProviderError,
        UnicodeDecodeError,
        RuntimeError,
        TypeError,
        ValueError,
    ):
        return _finish_claim(app_conn, context, claim, "failed", "connection_secret_unavailable")

    limits = state if isinstance(state, dict) else {}
    row_limit = _bounded_int(limits.get("row_limit"), 10_000, 1, 100_000)
    byte_limit = _bounded_int(limits.get("byte_limit"), 16 * 1024 * 1024, 1024, 64 * 1024 * 1024)
    timeout_seconds = _bounded_int(limits.get("timeout_seconds"), 300, 1, 300)
    try:
        source = connect_postgres(
            host=host,
            port=port,
            database=database,
            username=username,
            password=password,
            timeout_seconds=timeout_seconds,
            endpoints=os.environ.get("EASYQUERY_ALLOWED_DATABASE_ENDPOINTS", ""),
            cidrs=os.environ.get("EASYQUERY_ALLOWED_DATABASE_CIDRS", ""),
        )
    except SourceConnectionError:
        return _finish_claim(app_conn, context, claim, "failed", "source_connection_failed")
    except DestinationError:
        return _finish_claim(app_conn, context, claim, "failed", "source_destination_not_approved")
    except ValueError:
        return _finish_claim(app_conn, context, claim, "failed", "connection_configuration_invalid")
    try:
        with source:
            query_started = threading.Event()
            stop_monitor = threading.Event()
            monitor_outcome: list[str] = []
            monitor: threading.Thread | None = None
            if application_dsn is not None:
                monitor = threading.Thread(
                    target=_watch_job_cancellation,
                    args=(
                        application_dsn,
                        context,
                        claim,
                        source,
                        query_started,
                        stop_monitor,
                        monitor_outcome,
                    ),
                    name=f"easyquery-cancel-{claim.job_id}",
                    daemon=True,
                )
                monitor.start()
            try:

                def mark_running() -> None:
                    with tenant_transaction(app_conn, context) as scoped:
                        updated = scoped.execute(
                            """
                            UPDATE easyquery.query_jobs
                            SET status = CASE
                                    WHEN status = 'cancel_requested' OR cancel_requested
                                    THEN 'cancel_requested'
                                    ELSE 'running'
                                END,
                                updated_at = now()
                            WHERE tenant_id = %s AND id = %s AND lease_owner = %s
                              AND lease_generation = %s AND lease_expires_at > now()
                              AND status IN ('submitting', 'running', 'cancel_requested')
                            RETURNING status, cancel_requested
                            """,
                            (
                                claim.tenant_id,
                                claim.job_id,
                                claim.lease_owner,
                                claim.lease_generation,
                            ),
                        ).fetchone()
                        if updated is None:
                            raise JobFenceLost("job lease changed while starting PostgreSQL query")
                        if updated[0] == "cancel_requested" or updated[1]:
                            raise JobCancelled("query was cancelled before PostgreSQL submission")
                    query_started.set()

                with stream_query(source, statement, timeout_seconds, on_started=mark_running) as (
                    schema,
                    rows,
                ):
                    if monitor_outcome:
                        _raise_monitor_outcome(monitor_outcome[0])
                    return str(
                        persist_result_snapshot(
                            app_conn,
                            result_store,
                            context,
                            claim.job_id,
                            claim.lease_owner,
                            claim.lease_generation,
                            schema,
                            rows,
                            max_rows=row_limit,
                            max_bytes=byte_limit,
                            ttl_seconds=86_400,
                        )
                    )
            except JobCancelled:
                return _finish_claim(app_conn, context, claim, "cancelled", "cancelled")
            except JobFenceLost:
                return "fenced"
            except psycopg.errors.QueryCanceled:
                reason = monitor_outcome[0] if monitor_outcome else None
                if reason == "cancelled":
                    return _finish_claim(app_conn, context, claim, "cancelled", "cancelled")
                if reason == "membership_revoked":
                    raise TenantAccessDenied("tenant membership was revoked during query execution")
                if reason == "fenced":
                    return "fenced"
                if reason == "monitor_failed":
                    return _finish_claim(
                        app_conn, context, claim, "unknown", "cancellation_monitor_failed"
                    )
                return _finish_claim(app_conn, context, claim, "failed", "query_timeout")
            except TenantAccessDenied:
                raise
            except SecretKeyProviderError:
                return _finish_claim(
                    app_conn, context, claim, "failed", "result_encryption_unavailable"
                )
            except RuntimeError as exc:
                if monitor_outcome and monitor_outcome[0] == "monitor_failed":
                    _LOG.warning("Query cancellation monitor failed: %s", type(exc).__name__)
                    return _finish_claim(
                        app_conn, context, claim, "unknown", "cancellation_monitor_failed"
                    )
                raise
            except ResultQuotaExceeded:
                return "result_quota_exceeded"
            except SourceQueryError:
                return _finish_claim(app_conn, context, claim, "failed", "source_query_failed")
            except psycopg.OperationalError:
                return _finish_claim(
                    app_conn, context, claim, "unknown", "execution_outcome_unknown"
                )
            finally:
                stop_monitor.set()
                if monitor is not None:
                    monitor.join(timeout=6)
                    if monitor.is_alive():
                        raise RuntimeError("query cancellation monitor did not stop")
    except psycopg.OperationalError:
        return _finish_claim(app_conn, context, claim, "unknown", "execution_outcome_unknown")
    finally:
        source.close()


def _bounded_int(value: object, default: int, minimum: int, maximum: int) -> int:
    if type(value) is not int:
        return default
    return min(max(value, minimum), maximum)


def _watch_job_cancellation(
    application_dsn: str,
    context: TenantContext,
    claim: ClaimedJob,
    source: psycopg.Connection[Any],
    query_started: threading.Event,
    stop_monitor: threading.Event,
    outcome: list[str],
) -> None:
    try:
        with psycopg.connect(application_dsn, connect_timeout=5) as monitor_conn:
            last_renewal = time.monotonic()
            while not stop_monitor.wait(_CANCEL_POLL_SECONDS):
                if not query_started.is_set():
                    continue
                try:
                    with tenant_transaction(monitor_conn, context) as scoped:
                        row = scoped.execute(
                            """
                            SELECT status, cancel_requested, lease_owner, lease_generation,
                                   lease_expires_at > now()
                            FROM easyquery.query_jobs
                            WHERE tenant_id = %s AND id = %s
                            """,
                            (claim.tenant_id, claim.job_id),
                        ).fetchone()
                except TenantAccessDenied:
                    _cancel_source(source, "membership_revoked", outcome)
                    return
                if row is None:
                    _cancel_source(source, "fenced", outcome)
                    return
                status, cancel_requested, owner, generation, lease_valid = row
                if status in {"succeeded", "failed", "cancelled", "unknown"}:
                    return
                if (
                    owner != claim.lease_owner
                    or generation != claim.lease_generation
                    or not lease_valid
                    or status not in {"submitting", "running", "cancel_requested"}
                ):
                    _cancel_source(source, "fenced", outcome)
                    return
                if status == "cancel_requested" or cancel_requested:
                    _cancel_source(source, "cancelled", outcome)
                    return
                if time.monotonic() - last_renewal >= _LEASE_RENEWAL_INTERVAL_SECONDS:
                    with monitor_conn.transaction():
                        renewed = monitor_conn.execute(
                            """
                            SELECT easyquery.renew_query_job_lease(%s, %s, %s, %s, %s)
                            """,
                            (
                                claim.tenant_id,
                                claim.job_id,
                                claim.lease_owner,
                                claim.lease_generation,
                                _EXECUTION_LEASE_SECONDS,
                            ),
                        ).fetchone()
                    if renewed is None:
                        raise RuntimeError("query lease renewal returned no status")
                    if not renewed[0]:
                        with tenant_transaction(monitor_conn, context) as scoped:
                            latest = scoped.execute(
                                """
                                SELECT status, cancel_requested
                                FROM easyquery.query_jobs
                                WHERE tenant_id = %s AND id = %s
                                """,
                                (claim.tenant_id, claim.job_id),
                            ).fetchone()
                        if latest is None:
                            _cancel_source(source, "fenced", outcome)
                            return
                        latest_status, latest_cancel = latest
                        if latest_status in {"succeeded", "failed", "cancelled", "unknown"}:
                            return
                        if latest_status == "cancel_requested" or latest_cancel:
                            _cancel_source(source, "cancelled", outcome)
                            return
                        _cancel_source(source, "fenced", outcome)
                        return
                    last_renewal = time.monotonic()
    except (psycopg.Error, RuntimeError, ValueError) as exc:
        if not stop_monitor.is_set():
            _LOG.warning("Query cancellation monitor failed: %s", type(exc).__name__)
            _cancel_source(source, "monitor_failed", outcome)


def _cancel_source(
    source: psycopg.Connection[Any],
    reason: str,
    outcome: list[str],
) -> None:
    outcome.append(reason)
    try:
        source.cancel_safe(timeout=5)
    except psycopg.Error as exc:
        _LOG.warning("PostgreSQL query cancellation failed: %s", type(exc).__name__)


def _raise_monitor_outcome(reason: str) -> None:
    if reason == "cancelled":
        raise JobCancelled("query was cancelled")
    if reason == "membership_revoked":
        raise TenantAccessDenied("tenant membership was revoked during query execution")
    if reason == "fenced":
        raise JobFenceLost("job lease changed during query execution")
    if reason == "monitor_failed":
        raise RuntimeError("query cancellation monitor failed")


def _finish_claim(
    conn: psycopg.Connection[tuple[Any, ...]],
    context: TenantContext,
    claim: ClaimedJob,
    status: str,
    error_code: str,
) -> str:
    terminal = status if status in {"unknown", "cancelled"} else "failed"
    with tenant_transaction(conn, context) as scoped:
        updated = scoped.execute(
            """
            UPDATE easyquery.query_jobs
            SET status = %s, error_code = %s, lease_owner = NULL,
                lease_expires_at = NULL, updated_at = now()
            WHERE tenant_id = %s AND id = %s AND lease_owner = %s
              AND lease_generation = %s AND lease_expires_at > now()
            """,
            (
                terminal,
                error_code,
                claim.tenant_id,
                claim.job_id,
                claim.lease_owner,
                claim.lease_generation,
            ),
        )
        if updated.rowcount:
            _release_active_slot(scoped, claim.tenant_id)
            return terminal
    return "fenced"


def _fail_revoked_claim(
    conn: psycopg.Connection[tuple[Any, ...]],
    claim: ClaimedJob,
) -> bool:
    if conn.info.transaction_status != TransactionStatus.IDLE:
        raise ValueError("revoked-job cleanup requires an idle queue connection")
    with conn.transaction():
        row = conn.execute(
            """
            SELECT easyquery.fail_revoked_query_job(%s, %s, %s, %s, %s)
            """,
            (
                claim.tenant_id,
                claim.job_id,
                claim.owner_id,
                claim.lease_owner,
                claim.lease_generation,
            ),
        ).fetchone()
    if row is None:
        raise RuntimeError("revoked-job reconciliation returned no status")
    return bool(row[0])


def main() -> None:
    queue_url = os.environ.get("EASYQUERY_QUEUE_DATABASE_URL")
    app_url = os.environ.get("EASYQUERY_DATABASE_URL")
    if not queue_url or not app_url:
        raise SystemExit("EASYQUERY_QUEUE_DATABASE_URL and EASYQUERY_DATABASE_URL are required")
    result_dir = os.environ.get("EASYQUERY_RESULT_DIR")
    if not result_dir:
        raise SystemExit("EASYQUERY_RESULT_DIR is required")
    keys, active_key_id = configured_secret_keys()
    result_store = FileResultStore(Path(result_dir), keys, active_key_id, 16 * 1024 * 1024)
    worker_id = os.environ.get("EASYQUERY_WORKER_ID", str(uuid4()))
    once = os.environ.get("EASYQUERY_WORKER_ONCE") == "1"
    logging.basicConfig(level=os.environ.get("EASYQUERY_LOG_LEVEL", "INFO"))
    with (
        ConnectionPool(conninfo=queue_url, min_size=1, max_size=2) as queue_pool,
        ConnectionPool(conninfo=app_url, min_size=1, max_size=2) as app_pool,
    ):
        while True:
            with queue_pool.connection() as queue_conn, app_pool.connection() as app_conn:
                did_work = run_once(
                    queue_conn,
                    app_conn,
                    worker_id,
                    result_store,
                    application_dsn=app_url,
                )
            if once:
                return
            if not did_work:
                time.sleep(1)


if __name__ == "__main__":
    main()
