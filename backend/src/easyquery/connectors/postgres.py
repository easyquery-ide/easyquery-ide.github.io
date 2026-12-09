"""Pinned-IP PostgreSQL connections and bounded, read-only result streaming."""

import base64
import math
from collections.abc import Callable, Iterator, Mapping
from contextlib import contextmanager
from datetime import date, datetime, time
from decimal import Decimal
from typing import Any
from uuid import UUID, uuid4

import psycopg

from easyquery.egress import approved_addresses, canonical_host


class SourceConnectionError(Exception):
    """A PostgreSQL source could not be connected to an approved endpoint."""


class SourceQueryError(Exception):
    """The source returned a safe, classified query failure."""


def connect_postgres(
    *,
    host: str,
    port: int,
    database: str,
    username: str,
    password: str,
    timeout_seconds: int,
    endpoints: str,
    cidrs: str,
) -> psycopg.Connection[Any]:
    if not 1 <= timeout_seconds <= 300:
        raise ValueError("query timeout must be between 1 and 300 seconds")
    normalized_host = canonical_host(host)
    addresses = approved_addresses(normalized_host, port, endpoints, cidrs, "database")
    errors: list[str] = []
    for address in addresses:
        try:
            return psycopg.connect(
                host=normalized_host,
                hostaddr=address,
                port=port,
                dbname=database,
                user=username,
                password=password,
                sslmode="verify-full",
                connect_timeout=min(timeout_seconds, 10),
                options="-c default_transaction_read_only=on",
                application_name="easyquery-worker",
            )
        except psycopg.OperationalError as exc:
            errors.append(type(exc).__name__)
    detail = ",".join(errors) if errors else "no approved addresses"
    raise SourceConnectionError(f"unable to connect to approved PostgreSQL source ({detail})")


@contextmanager
def stream_query(
    conn: psycopg.Connection[Any],
    statement: str,
    timeout_seconds: int,
    batch_size: int = 100,
    on_started: Callable[[], None] | None = None,
) -> Iterator[tuple[list[dict[str, str]], Iterator[list[object]]]]:
    if not 1 <= timeout_seconds <= 300 or not 1 <= batch_size <= 1000:
        raise ValueError("query timeout or result batch size is outside the allowed range")
    with conn.transaction():
        conn.execute("SET TRANSACTION READ ONLY")
        conn.execute(
            "SELECT set_config('statement_timeout', %s, true)",
            (f"{timeout_seconds * 1000}ms",),
        )
        cursor = conn.cursor(name=f"easyquery_{uuid4().hex}")
        try:
            cursor.itersize = batch_size
            if on_started is not None:
                on_started()
            cursor.execute(statement)
            descriptions = cursor.description
            if descriptions is None:
                raise SourceQueryError("query did not produce a result set")
            type_oids = list(dict.fromkeys(int(item.type_code) for item in descriptions))
            types = dict(
                conn.execute(
                    "SELECT oid, format_type(oid, NULL) FROM pg_catalog.pg_type "
                    "WHERE oid = ANY(%s)",
                    (type_oids,),
                ).fetchall()
            )
            schema = [
                {"name": item.name, "type": types.get(int(item.type_code), "unknown")}
                for item in descriptions
            ]

            def rows() -> Iterator[list[object]]:
                while batch := cursor.fetchmany(batch_size):
                    for row in batch:
                        yield [_json_value(value) for value in row]

            yield schema, rows()
        except psycopg.OperationalError:
            raise
        except psycopg.Error as exc:
            raise SourceQueryError(f"PostgreSQL query failed ({type(exc).__name__})") from None
        except (TypeError, ValueError):
            raise SourceQueryError("PostgreSQL query returned an unsupported value") from None
        finally:
            cursor.close()


def _json_value(value: object) -> object:
    if value is None or isinstance(value, (bool, int, str)):
        return value
    if isinstance(value, float):
        return value if math.isfinite(value) else str(value)
    if isinstance(value, Decimal):
        return str(value)
    if isinstance(value, (datetime, date, time)):
        return value.isoformat()
    if isinstance(value, UUID):
        return str(value)
    if isinstance(value, (bytes, bytearray, memoryview)):
        return base64.b64encode(bytes(value)).decode("ascii")
    if isinstance(value, Mapping):
        return {str(key): _json_value(item) for key, item in value.items()}
    if isinstance(value, (list, tuple)):
        return [_json_value(item) for item in value]
    raise TypeError(f"unsupported PostgreSQL result type: {type(value).__name__}")
