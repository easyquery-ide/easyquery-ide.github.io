"""Transaction-local RLS context for identities already verified by the application."""

from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from typing import Any
from uuid import UUID

import psycopg
from psycopg.pq import TransactionStatus


@dataclass(frozen=True)
class TenantContext:
    tenant_id: UUID
    user_id: UUID


class TenantAccessDenied(Exception):
    """The authenticated user does not have an active membership."""


@contextmanager
def tenant_transaction(
    conn: psycopg.Connection[tuple[Any, ...]], context: TenantContext
) -> Iterator[psycopg.Connection[tuple[Any, ...]]]:
    """Set RLS context for one transaction; caller must authenticate and authorize context."""
    if conn.info.transaction_status != TransactionStatus.IDLE:
        raise ValueError("tenant context requires an idle connection")
    with conn.transaction():
        _check_application_role(conn)
        _check_clean_context(conn)
        conn.execute(
            "SELECT set_config('easyquery.tenant_id', %s, true), "
            "set_config('easyquery.user_id', %s, true)",
            (str(context.tenant_id), str(context.user_id)),
        )
        membership = conn.execute(
            "SELECT 1 FROM easyquery.memberships WHERE tenant_id = %s AND user_id = %s",
            (context.tenant_id, context.user_id),
        ).fetchone()
        if membership is None:
            raise TenantAccessDenied("active tenant membership required")
        yield conn


@contextmanager
def membership_transaction(
    conn: psycopg.Connection[tuple[Any, ...]], user_id: UUID
) -> Iterator[psycopg.Connection[tuple[Any, ...]]]:
    """Set only the verified user context to enumerate that user's memberships."""
    if conn.info.transaction_status != TransactionStatus.IDLE:
        raise ValueError("membership context requires an idle connection")
    with conn.transaction():
        _check_application_role(conn)
        _check_clean_context(conn)
        conn.execute(
            "SELECT set_config('easyquery.user_id', %s, true)",
            (str(user_id),),
        )
        yield conn


def _check_application_role(conn: psycopg.Connection[tuple[Any, ...]]) -> None:
    role = conn.execute(
        """
        SELECT r.rolsuper, r.rolbypassrls,
               EXISTS (
                   SELECT 1 FROM pg_class c JOIN pg_namespace n ON n.oid = c.relnamespace
                   WHERE n.nspname = 'easyquery' AND c.relkind IN ('r', 'p')
                         AND c.relowner = r.oid
               )
        FROM pg_roles r WHERE r.rolname = current_user
        """
    ).fetchone()
    if role is None or any(role):
        raise RuntimeError("application database role must not own or bypass tenant tables")


def _check_clean_context(conn: psycopg.Connection[tuple[Any, ...]]) -> None:
    previous = conn.execute(
        "SELECT current_setting('easyquery.tenant_id', true), "
        "current_setting('easyquery.user_id', true)"
    ).fetchone()
    if previous is None or any(previous):
        raise RuntimeError("database connection has stale tenant context")
