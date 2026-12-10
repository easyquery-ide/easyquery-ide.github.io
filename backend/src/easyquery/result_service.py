"""Persist and expire tenant-authorized bounded result snapshots."""

import os
from collections.abc import Iterable, Mapping, Sequence
from typing import Any
from uuid import UUID, uuid4

import psycopg
from psycopg.pq import TransactionStatus
from psycopg.types.json import Jsonb

from easyquery.results import ResultStore, configured_result_store, encode_snapshot
from easyquery.tenancy import TenantContext, tenant_transaction


class ResultQuotaExceeded(Exception):
    """The organization has exhausted its stored-result allowance."""


class JobFenceLost(Exception):
    """The job lease changed before its result could be published."""


class JobCancelled(Exception):
    """The job was cancelled before its result could be published."""


class ConnectionAccessRevoked(Exception):
    """The requester lost access to the connection during execution."""


def persist_result_snapshot(
    conn: psycopg.Connection[tuple[Any, ...]],
    store: ResultStore,
    context: TenantContext,
    job_id: UUID,
    lease_owner: str,
    lease_generation: int,
    schema: Sequence[Mapping[str, str]],
    rows: Iterable[Sequence[object]],
    *,
    max_rows: int,
    max_bytes: int,
    ttl_seconds: int,
) -> UUID:
    if conn.info.transaction_status != TransactionStatus.IDLE:
        raise ValueError("result persistence requires an idle connection")
    if not 1 <= ttl_seconds <= 604800:
        raise ValueError("result TTL must be between 1 second and 7 days")
    payload, row_count, _, _ = encode_snapshot(schema, rows, max_rows=max_rows, max_bytes=max_bytes)
    snapshot_id = uuid4()
    file_size = store.write(
        snapshot_id,
        context.tenant_id,
        context.user_id,
        job_id,
        payload,
    )
    committed = False
    quota_exceeded = False
    cancelled = False
    try:
        with tenant_transaction(conn, context) as scoped:
            job = scoped.execute(
                "SELECT status, lease_owner, lease_generation, cancel_requested "
                "FROM easyquery.query_jobs "
                "WHERE tenant_id = %s AND id = %s FOR UPDATE",
                (context.tenant_id, job_id),
            ).fetchone()
            if (
                job is None
                or job[0] not in {"submitting", "running", "cancel_requested"}
                or job[1] != lease_owner
                or job[2] != lease_generation
            ):
                raise JobFenceLost("query job lease changed before result publication")
            if job[0] == "cancel_requested" or job[3]:
                updated = scoped.execute(
                    """
                    UPDATE easyquery.query_jobs
                    SET status = 'cancelled', error_code = 'cancelled',
                        lease_owner = NULL, lease_expires_at = NULL, updated_at = now()
                    WHERE tenant_id = %s AND id = %s AND lease_owner = %s
                      AND lease_generation = %s AND lease_expires_at > now()
                    """,
                    (
                        context.tenant_id,
                        job_id,
                        lease_owner,
                        lease_generation,
                    ),
                )
                if not updated.rowcount:
                    raise JobFenceLost("query job lease expired while cancelling")
                cancelled = True
            else:
                connection = scoped.execute(
                    """
                    SELECT p.id FROM easyquery.query_jobs j
                    JOIN easyquery.connection_profiles p
                      ON p.tenant_id = j.tenant_id AND p.id = j.connection_id
                    WHERE j.tenant_id = %s AND j.id = %s
                    """,
                    (context.tenant_id, job_id),
                ).fetchone()
                if connection is None:
                    raise ConnectionAccessRevoked(
                        "connection access was revoked before result publication"
                    )
                quota = scoped.execute(
                    """
                    UPDATE easyquery.tenant_usage
                    SET result_bytes = result_bytes + %s, updated_at = now()
                    WHERE tenant_id = %s AND result_bytes + %s <= max_result_bytes
                    RETURNING result_bytes
                    """,
                    (file_size, context.tenant_id, file_size),
                ).fetchone()
                if quota is None:
                    updated = scoped.execute(
                        """
                        UPDATE easyquery.query_jobs
                        SET status = 'failed', error_code = 'result_quota_exceeded',
                            lease_owner = NULL, lease_expires_at = NULL, updated_at = now()
                        WHERE tenant_id = %s AND id = %s AND lease_owner = %s
                          AND lease_generation = %s AND lease_expires_at > now()
                        """,
                        (
                            context.tenant_id,
                            job_id,
                            lease_owner,
                            lease_generation,
                        ),
                    )
                    if not updated.rowcount:
                        raise JobFenceLost("query job lease expired before quota enforcement")
                    quota_exceeded = True
                else:
                    scoped.execute(
                        """
                        INSERT INTO easyquery.result_snapshots
                            (id, tenant_id, owner_id, job_id, object_key, schema,
                             row_count, byte_count, expires_at)
                        VALUES (%s, %s, %s, %s, %s, %s, %s, %s,
                                now() + make_interval(secs => %s))
                        """,
                        (
                            snapshot_id,
                            context.tenant_id,
                            context.user_id,
                            job_id,
                            snapshot_id.hex,
                            Jsonb(list(schema)),
                            row_count,
                            file_size,
                            ttl_seconds,
                        ),
                    )
                    updated = scoped.execute(
                        """
                        UPDATE easyquery.query_jobs
                        SET status = 'succeeded', error_code = NULL,
                            lease_owner = NULL, lease_expires_at = NULL, updated_at = now()
                        WHERE tenant_id = %s AND id = %s AND lease_owner = %s
                          AND lease_generation = %s AND lease_expires_at > now()
                        """,
                        (
                            context.tenant_id,
                            job_id,
                            lease_owner,
                            lease_generation,
                        ),
                    )
                    if not updated.rowcount:
                        raise JobFenceLost("query job lease expired before result publication")
            scoped.execute(
                "UPDATE easyquery.tenant_usage SET active_jobs = "
                "GREATEST(active_jobs - 1, 0), updated_at = now() WHERE tenant_id = %s",
                (context.tenant_id,),
            )
        committed = True
    finally:
        if not committed:
            store.delete(snapshot_id)
    if quota_exceeded:
        store.delete(snapshot_id)
        raise ResultQuotaExceeded("organization result-storage quota exceeded")
    if cancelled:
        store.delete(snapshot_id)
        raise JobCancelled("query job was cancelled before result publication")
    return snapshot_id


def cleanup_expired_snapshots(
    conn: psycopg.Connection[tuple[Any, ...]],
    store: ResultStore,
) -> int:
    """Delete expired objects and metadata; safe to rerun after partial storage failure."""
    if conn.info.transaction_status != TransactionStatus.IDLE:
        raise ValueError("result cleanup requires an idle connection")
    removed = 0
    with conn.transaction():
        rows = conn.execute(
            """
            SELECT id, tenant_id, object_key, byte_count
            FROM easyquery.result_snapshots
            WHERE expires_at <= now()
            ORDER BY expires_at
            FOR UPDATE SKIP LOCKED
            """
        ).fetchall()
        for snapshot_id, tenant_id, object_key, byte_count in rows:
            store.delete(UUID(hex=object_key))
            conn.execute(
                "DELETE FROM easyquery.result_snapshots WHERE id = %s",
                (snapshot_id,),
            )
            conn.execute(
                "UPDATE easyquery.tenant_usage SET result_bytes = "
                "GREATEST(result_bytes - %s, 0), updated_at = now() "
                "WHERE tenant_id = %s",
                (byte_count, tenant_id),
            )
            removed += 1
    return removed


def main() -> None:
    database_url = os.environ.get("EASYQUERY_RESULT_MAINTENANCE_DATABASE_URL")
    if not database_url:
        raise SystemExit("EASYQUERY_RESULT_MAINTENANCE_DATABASE_URL is required")
    store = configured_result_store()
    with psycopg.connect(database_url, autocommit=True) as conn:
        removed = cleanup_expired_snapshots(conn, store)
    print(f"Removed {removed} expired result snapshots")


if __name__ == "__main__":
    main()
