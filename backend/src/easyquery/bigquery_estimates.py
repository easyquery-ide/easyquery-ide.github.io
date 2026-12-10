"""Short-lived, tenant-bound BigQuery estimate receipts."""

import base64
import json
import time
from dataclasses import dataclass
from datetime import datetime
from hashlib import sha256
from typing import Any
from uuid import UUID

import psycopg

from easyquery.secrets import EncryptedSecret, SecretContext, configured_secret_keys
from easyquery.tenancy import TenantAccessDenied, TenantContext

ESTIMATE_LIFETIME_SECONDS = 300
CONFIRM_BYTES_THRESHOLD = 10 * 1024**3
MEMBER_MAX_BYTES = 100 * 10**9
ADMIN_MAX_BYTES = 200 * 10**9


def maximum_bigquery_bytes(
    conn: psycopg.Connection[tuple[Any, ...]], context: TenantContext
) -> int:
    row = conn.execute(
        """
        SELECT m.role, u.max_bigquery_bytes
        FROM easyquery.memberships m
        LEFT JOIN easyquery.tenant_usage u ON u.tenant_id = m.tenant_id
        WHERE m.tenant_id = %s AND m.user_id = %s AND m.active
        """,
        (context.tenant_id, context.user_id),
    ).fetchone()
    if row is None:
        raise TenantAccessDenied("active tenant membership required")
    role, tenant_cap = row
    if role not in {"admin", "member"} or (
        tenant_cap is not None and (type(tenant_cap) is not int or tenant_cap < 1)
    ):
        raise ValueError("invalid BigQuery billing limit configuration")
    role_cap = ADMIN_MAX_BYTES if role == "admin" else MEMBER_MAX_BYTES
    return min(role_cap, tenant_cap) if tenant_cap is not None else role_cap


@dataclass(frozen=True)
class EstimateReceipt:
    connection_id: UUID
    profile_updated_at: datetime
    sql_digest: str
    bytes_processed: int
    maximum_bytes_billed: int
    expires_at: int


def sql_digest(sql: str) -> str:
    return sha256(sql.encode("utf-8")).hexdigest()


def issue_receipt(context: TenantContext, receipt: EstimateReceipt) -> str:
    keys, active = configured_secret_keys()
    plaintext = json.dumps(
        {
            "connection_id": str(receipt.connection_id),
            "profile_updated_at": receipt.profile_updated_at.isoformat(),
            "sql_digest": receipt.sql_digest,
            "bytes_processed": receipt.bytes_processed,
            "maximum_bytes_billed": receipt.maximum_bytes_billed,
            "expires_at": receipt.expires_at,
        },
        separators=(",", ":"),
    ).encode()
    encrypted = keys[active].encrypt(plaintext, _context(context))
    payload = json.dumps(
        {
            "key_id": encrypted.key_id,
            "wrapped_key": base64.b64encode(encrypted.wrapped_key).decode("ascii"),
            "ciphertext": base64.b64encode(encrypted.ciphertext).decode("ascii"),
        },
        separators=(",", ":"),
    ).encode()
    return base64.urlsafe_b64encode(payload).decode("ascii")


def read_receipt(context: TenantContext, token: str) -> EstimateReceipt:
    payload = json.loads(base64.b64decode(token, altchars=b"-_", validate=True))
    if not isinstance(payload, dict) or set(payload) != {"key_id", "wrapped_key", "ciphertext"}:
        raise ValueError("invalid estimate receipt")
    key_id, wrapped, ciphertext = payload["key_id"], payload["wrapped_key"], payload["ciphertext"]
    if not all(isinstance(item, str) for item in (key_id, wrapped, ciphertext)):
        raise ValueError("invalid estimate receipt")
    keys, _ = configured_secret_keys()
    key = keys.get(key_id)
    if key is None:
        raise ValueError("estimate receipt key is unavailable")
    encrypted = EncryptedSecret(
        key_id,
        base64.b64decode(wrapped, validate=True),
        base64.b64decode(ciphertext, validate=True),
    )
    data = json.loads(key.decrypt(encrypted, _context(context)))
    if not isinstance(data, dict):
        raise TypeError("invalid estimate receipt")
    try:
        receipt = EstimateReceipt(
            connection_id=UUID(data["connection_id"]),
            profile_updated_at=datetime.fromisoformat(data["profile_updated_at"]),
            sql_digest=data["sql_digest"],
            bytes_processed=data["bytes_processed"],
            maximum_bytes_billed=data["maximum_bytes_billed"],
            expires_at=data["expires_at"],
        )
    except (KeyError, TypeError, ValueError):
        raise ValueError("invalid estimate receipt") from None
    if (
        not isinstance(receipt.sql_digest, str)
        or type(receipt.bytes_processed) is not int
        or type(receipt.maximum_bytes_billed) is not int
        or type(receipt.expires_at) is not int
        or receipt.bytes_processed < 0
        or receipt.maximum_bytes_billed < 1
        or receipt.expires_at <= time.time()
    ):
        raise ValueError("invalid or expired estimate receipt")
    return receipt


def _context(context: TenantContext) -> SecretContext:
    return SecretContext(context.tenant_id, context.user_id, "bigquery", "query-estimate")
