"""Lease-fenced query job worker with bounded PostgreSQL read-only execution."""

import logging
import os
import threading
import time
from dataclasses import dataclass
from typing import Any, Protocol
from uuid import UUID, uuid4

import psycopg
from cryptography.exceptions import InvalidTag
from google.api_core.exceptions import GoogleAPIError
from google.auth.exceptions import GoogleAuthError
from google.cloud.bigquery import QueryJob
from psycopg.pq import TransactionStatus
from psycopg.types.json import Jsonb
from psycopg_pool import ConnectionPool

from easyquery.bigquery_estimates import maximum_bigquery_bytes
from easyquery.connectors.bigquery import BigQueryConnector, service_account_credentials
from easyquery.connectors.postgres import (
    SourceConnectionError,
    SourceQueryError,
    connect_postgres,
    stream_query,
)
from easyquery.egress import DestinationError
from easyquery.policy import SqlPolicy
from easyquery.result_service import (
    ConnectionAccessRevoked,
    JobCancelled,
    JobFenceLost,
    ResultQuotaExceeded,
    persist_result_snapshot,
)
from easyquery.results import ResultStore, ResultStoreError, configured_result_store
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
    result_store: ResultStore | None = None,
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
    result_store: ResultStore,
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
                   p.options, p.secret_key_id, p.secret_wrapped_key, p.secret_ciphertext,
                   p.updated_at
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
                    lease_owner = NULL, lease_expires_at = NULL,
                    lease_generation = %s, updated_at = now()
                WHERE tenant_id = %s AND id = %s AND status = 'queued'
                  AND lease_generation < %s AND %s > now()
                """,
                (
                    claim.lease_generation,
                    claim.tenant_id,
                    claim.job_id,
                    claim.lease_generation,
                    claim.lease_expires_at,
                ),
            )
            if updated.rowcount:
                _release_active_slot(scoped, claim.tenant_id)
                return "failed"
            return "fenced"
        job_state = dict(state) if isinstance(state, dict) else {}
        if profile[1] == "bigquery":
            job_state["provider_job_id"] = f"easyquery_{claim.job_id.hex}"
        updated = scoped.execute(
            """
            UPDATE easyquery.query_jobs
            SET status = 'submitting', lease_owner = %s, lease_generation = %s,
                lease_expires_at = %s, state = %s, updated_at = now()
            WHERE tenant_id = %s AND id = %s AND status = 'queued'
              AND lease_generation < %s AND %s > now()
            """,
            (
                claim.lease_owner,
                claim.lease_generation,
                claim.lease_expires_at,
                Jsonb(job_state),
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
        _profile_updated_at,
    ) = profile
    if dialect == "bigquery":
        return _execute_bigquery(
            app_conn, context, claim, result_store, application_dsn, statement, job_state, profile
        )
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
            except ConnectionAccessRevoked:
                return _finish_claim(
                    app_conn, context, claim, "failed", "connection_access_revoked"
                )
            except psycopg.errors.QueryCanceled:
                reason = monitor_outcome[0] if monitor_outcome else None
                if reason == "cancelled":
                    return _finish_claim(app_conn, context, claim, "cancelled", "cancelled")
                if reason == "membership_revoked":
                    raise TenantAccessDenied("tenant membership was revoked during query execution")
                if reason == "fenced":
                    return "fenced"
                if reason == "connection_revoked":
                    return _finish_claim(
                        app_conn, context, claim, "failed", "connection_access_revoked"
                    )
                if reason == "monitor_failed":
                    return _finish_claim(
                        app_conn, context, claim, "unknown", "cancellation_monitor_failed"
                    )
                return _finish_claim(app_conn, context, claim, "failed", "query_timeout")
            except TenantAccessDenied:
                raise
            except ResultStoreError:
                return _finish_claim(
                    app_conn, context, claim, "failed", "result_storage_unavailable"
                )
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


def _execute_bigquery(
    app_conn: psycopg.Connection[tuple[Any, ...]],
    context: TenantContext,
    claim: ClaimedJob,
    result_store: ResultStore,
    application_dsn: str | None,
    statement: str,
    state: dict[str, Any],
    profile: tuple[Any, ...],
) -> str:
    if application_dsn is None:
        return _finish_claim(app_conn, context, claim, "failed", "cancellation_monitor_unavailable")
    owner, _, _, _, _, _, options, key_id, wrapped, ciphertext, updated_at = profile
    expected = state.get("estimated_bytes")
    cap = state.get("maximum_bytes_billed")
    expires = state.get("estimate_expires_at")
    job_id = state.get("provider_job_id")
    if (
        type(expected) is not int
        or expected < 0
        or type(cap) is not int
        or cap < 1
        or expected > cap
        or type(expires) is not int
        or not isinstance(job_id, str)
        or job_id != f"easyquery_{claim.job_id.hex}"
        or state.get("profile_updated_at") != updated_at.isoformat()
    ):
        return _finish_claim(app_conn, context, claim, "failed", "estimate_invalid")
    if expires <= time.time():
        return _finish_claim(app_conn, context, claim, "failed", "estimate_expired")
    if (
        not isinstance(options, dict)
        or not isinstance(options.get("project_id"), str)
        or not isinstance(options.get("billing_project"), str)
        or not isinstance(options.get("location"), str)
        or not isinstance(options.get("datasets"), list)
        or any(not isinstance(item, str) for item in options["datasets"])
    ):
        return _finish_claim(app_conn, context, claim, "failed", "connection_configuration_invalid")
    if (
        not isinstance(key_id, str)
        or not isinstance(wrapped, bytes)
        or not isinstance(ciphertext, bytes)
    ):
        return _finish_claim(app_conn, context, claim, "failed", "connection_secret_unavailable")
    decision = SqlPolicy(
        dialect="bigquery",
        allowed_objects=frozenset(
            f"{options['project_id']}.{dataset}.*" for dataset in options["datasets"]
        ),
    ).validate(statement)
    if not decision.allowed:
        return _finish_claim(app_conn, context, claim, "failed", "sql_policy_denied")
    if expected == 0 and decision.tables:
        return _finish_claim(app_conn, context, claim, "failed", "estimate_unavailable")
    try:
        keys, _ = configured_secret_keys()
        key = keys.get(key_id)
        if key is None:
            raise ValueError("connection key unavailable")
        secret = key.decrypt(
            EncryptedSecret(key_id, wrapped, ciphertext),
            SecretContext(context.tenant_id, owner, "bigquery", "database-connection"),
        ).decode("utf-8")
        connector = BigQueryConnector(
            options["billing_project"], options["location"], service_account_credentials(secret)
        )
    except (
        InvalidTag,
        GoogleAuthError,
        SecretKeyProviderError,
        UnicodeDecodeError,
        RuntimeError,
        TypeError,
        ValueError,
    ):
        return _finish_claim(app_conn, context, claim, "failed", "connection_secret_unavailable")

    cancel_target = _BigQueryCancellation()
    started = threading.Event()
    stop_monitor = threading.Event()
    monitor_outcome: list[str] = []
    monitor = threading.Thread(
        target=_watch_job_cancellation,
        args=(
            application_dsn,
            context,
            claim,
            cancel_target,
            started,
            stop_monitor,
            monitor_outcome,
        ),
        name=f"easyquery-cancel-{claim.job_id}",
        daemon=True,
    )
    monitor.start()
    started.set()
    job: QueryJob | None = None
    submission_attempted = False
    try:
        try:
            current_estimate = connector.estimate(statement)
        except (GoogleAPIError, GoogleAuthError, TimeoutError, ValueError):
            return _finish_claim(app_conn, context, claim, "failed", "bigquery_estimate_failed")
        if monitor_outcome:
            _raise_monitor_outcome(monitor_outcome[0])
        if current_estimate is None:
            return _finish_claim(app_conn, context, claim, "failed", "estimate_unavailable")
        if current_estimate != expected:
            return _finish_claim(app_conn, context, claim, "failed", "estimate_changed")
        if expires <= time.time():
            return _finish_claim(app_conn, context, claim, "failed", "estimate_expired")
        with tenant_transaction(app_conn, context) as scoped:
            current = scoped.execute(
                """
                SELECT p.updated_at, j.status, j.cancel_requested
                FROM easyquery.query_jobs j
                JOIN easyquery.connection_profiles p
                  ON p.tenant_id = j.tenant_id AND p.id = j.connection_id
                WHERE j.tenant_id = %s AND j.id = %s AND j.lease_owner = %s
                  AND j.lease_generation = %s AND j.lease_expires_at > now()
                FOR UPDATE OF j
                """,
                (claim.tenant_id, claim.job_id, claim.lease_owner, claim.lease_generation),
            ).fetchone()
            if current is None:
                return _finish_claim_after_transaction(scoped, claim, "connection_unavailable")
            current_updated_at, status, cancelled = current
            if status == "cancel_requested" or cancelled:
                raise JobCancelled("query was cancelled before BigQuery submission")
            if status != "submitting":
                raise JobFenceLost("BigQuery job is no longer submitting")
            if current_updated_at != updated_at or cap != maximum_bigquery_bytes(scoped, context):
                return _finish_claim_after_transaction(scoped, claim, "estimate_invalid")
            scoped.execute(
                "UPDATE easyquery.query_jobs SET status = 'running', updated_at = now() "
                "WHERE tenant_id = %s AND id = %s",
                (claim.tenant_id, claim.job_id),
            )
        if monitor_outcome:
            _raise_monitor_outcome(monitor_outcome[0])
        timeout = _bounded_int(state.get("timeout_seconds"), 300, 1, 300)
        submission_attempted = True
        job = connector.submit(
            statement, job_id=job_id, max_bytes_billed=cap, timeout_seconds=timeout
        )
        cancel_target.bind(job)
        schema, rows = connector.results(job, timeout)
        if monitor_outcome:
            if monitor_outcome[0] == "cancelled":
                return _finish_claim(
                    app_conn, context, claim, "unknown", "cancellation_outcome_unknown"
                )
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
                max_rows=_bounded_int(state.get("row_limit"), 10_000, 1, 100_000),
                max_bytes=_bounded_int(
                    state.get("byte_limit"), 16 * 1024 * 1024, 1024, 64 * 1024 * 1024
                ),
                ttl_seconds=86_400,
            )
        )
    except JobCancelled:
        return _finish_claim(app_conn, context, claim, "cancelled", "cancelled")
    except JobFenceLost:
        return "fenced"
    except ConnectionAccessRevoked:
        status = "unknown" if job is not None else "failed"
        return _finish_claim(app_conn, context, claim, status, "connection_access_revoked")
    except TenantAccessDenied:
        raise
    except ResultStoreError:
        return _finish_claim(app_conn, context, claim, "failed", "result_storage_unavailable")
    except SecretKeyProviderError:
        return _finish_claim(app_conn, context, claim, "failed", "result_encryption_unavailable")
    except ResultQuotaExceeded:
        return "result_quota_exceeded"
    except RuntimeError:
        if monitor_outcome and monitor_outcome[0] == "monitor_failed":
            return _finish_claim(app_conn, context, claim, "unknown", "cancellation_monitor_failed")
        raise
    except (GoogleAPIError, GoogleAuthError, TimeoutError):
        if monitor_outcome and monitor_outcome[0] != "cancelled":
            if monitor_outcome[0] == "membership_revoked":
                raise TenantAccessDenied("tenant membership revoked during BigQuery execution")
            if monitor_outcome[0] == "fenced":
                return "fenced"
            if monitor_outcome[0] == "connection_revoked":
                return _finish_claim(
                    app_conn, context, claim, "unknown", "connection_access_revoked"
                )
            return _finish_claim(app_conn, context, claim, "unknown", "cancellation_monitor_failed")
        if job is not None and job.error_result:
            if monitor_outcome and job.error_result.get("reason") == "stopped":
                return _finish_claim(app_conn, context, claim, "cancelled", "cancelled")
            return _finish_claim(app_conn, context, claim, "failed", "source_query_failed")
        return _finish_claim(app_conn, context, claim, "unknown", "execution_outcome_unknown")
    except (TypeError, ValueError):
        if submission_attempted and job is None:
            return _finish_claim(app_conn, context, claim, "unknown", "execution_outcome_unknown")
        return _finish_claim(app_conn, context, claim, "failed", "source_result_invalid")
    finally:
        stop_monitor.set()
        monitor.join(timeout=6)
        connector.close()
        if monitor.is_alive():
            raise RuntimeError("query cancellation monitor did not stop")


def _finish_claim_after_transaction(
    scoped: psycopg.Connection[tuple[Any, ...]], claim: ClaimedJob, error_code: str
) -> str:
    updated = scoped.execute(
        "UPDATE easyquery.query_jobs SET status = 'failed', error_code = %s, "
        "lease_owner = NULL, lease_expires_at = NULL, updated_at = now() "
        "WHERE tenant_id = %s AND id = %s AND lease_owner = %s AND lease_generation = %s "
        "AND lease_expires_at > now()",
        (error_code, claim.tenant_id, claim.job_id, claim.lease_owner, claim.lease_generation),
    )
    if not updated.rowcount:
        return "fenced"
    _release_active_slot(scoped, claim.tenant_id)
    return "failed"


def _bounded_int(value: object, default: int, minimum: int, maximum: int) -> int:
    if type(value) is not int:
        return default
    return min(max(value, minimum), maximum)


class _CancellationTarget(Protocol):
    def cancel_safe(self, *, timeout: float) -> None: ...


class _BigQueryCancellation:
    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._job: QueryJob | None = None
        self._requested = False

    def bind(self, job: QueryJob) -> None:
        with self._lock:
            self._job = job
            if self._requested:
                job.cancel(retry=None, timeout=5)

    def cancel_safe(self, *, timeout: float) -> None:
        with self._lock:
            self._requested = True
            if self._job is not None:
                self._job.cancel(retry=None, timeout=timeout)


def _watch_job_cancellation(
    application_dsn: str,
    context: TenantContext,
    claim: ClaimedJob,
    source: _CancellationTarget,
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
                                   lease_expires_at > now(),
                                   EXISTS (
                                       SELECT 1 FROM easyquery.connection_profiles p
                                       WHERE p.tenant_id = j.tenant_id AND p.id = j.connection_id
                                   )
                            FROM easyquery.query_jobs j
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
                status, cancel_requested, owner, generation, lease_valid, connection_visible = row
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
                if not connection_visible:
                    _cancel_source(source, "connection_revoked", outcome)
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
    source: _CancellationTarget,
    reason: str,
    outcome: list[str],
) -> None:
    outcome.append(reason)
    try:
        source.cancel_safe(timeout=5)
    except (psycopg.Error, GoogleAPIError, GoogleAuthError) as exc:
        _LOG.warning("Source query cancellation failed: %s", type(exc).__name__)


def _raise_monitor_outcome(reason: str) -> None:
    if reason == "cancelled":
        raise JobCancelled("query was cancelled")
    if reason == "membership_revoked":
        raise TenantAccessDenied("tenant membership was revoked during query execution")
    if reason == "fenced":
        raise JobFenceLost("job lease changed during query execution")
    if reason == "connection_revoked":
        raise ConnectionAccessRevoked("connection access was revoked during query execution")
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
    result_store = configured_result_store()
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
