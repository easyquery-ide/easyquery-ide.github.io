"""Bounded, allowlist-filtered source metadata for the SQL explorer."""

from typing import Any, Literal, TypedDict

import psycopg
from google.api_core.retry import Retry
from google.cloud import bigquery

from easyquery.policy import SqlPolicy


class CatalogNode(TypedDict):
    kind: Literal["schema", "dataset", "table", "view", "column"]
    name: str
    path: list[str]
    type: str | None
    nullable: bool | None


class CatalogPage(TypedDict):
    nodes: list[CatalogNode]
    next_page_token: str | None


def _node(
    kind: Literal["schema", "dataset", "table", "view", "column"],
    name: str,
    path: list[str],
    column_type: str | None = None,
    nullable: bool | None = None,
) -> CatalogNode:
    return {"kind": kind, "name": name, "path": path, "type": column_type, "nullable": nullable}


def _safe_name(name: str) -> bool:
    lowered = name.lower()
    return (
        bool(name)
        and "." not in name
        and not any(part in lowered for part in ("information_schema", "pg_catalog", "pg_toast"))
    )


def postgres_catalog(
    conn: psycopg.Connection[Any],
    patterns: list[str],
    path: list[str],
    page_token: str | None,
    page_size: int,
) -> CatalogPage:
    if len(path) > 2 or any(not _safe_name(part) for part in path):
        raise ValueError("invalid catalog path")
    policy = SqlPolicy(dialect="postgres", allowed_objects=frozenset(patterns))
    after = page_token or ""
    if len(after) > 256:
        raise ValueError("invalid catalog page token")
    with conn.transaction():
        conn.execute("SET TRANSACTION READ ONLY")
        conn.execute("SET LOCAL statement_timeout = '10s'")
        if not path:
            schemas = sorted({item.split(".", 1)[0].lower() for item in patterns})
            rows = conn.execute(
                """
                SELECT schema_name FROM information_schema.schemata
                WHERE lower(schema_name) = ANY(%s) AND schema_name COLLATE "C" > %s
                  AND lower(schema_name) NOT LIKE '%%information_schema%%'
                  AND lower(schema_name) NOT LIKE '%%pg_catalog%%'
                  AND lower(schema_name) NOT LIKE '%%pg_toast%%'
                  AND position('.' in schema_name) = 0
                ORDER BY schema_name COLLATE "C" LIMIT %s
                """,
                (schemas, after, page_size + 1),
            ).fetchall()
            nodes = [_node("schema", row[0], [row[0]]) for row in rows[:page_size]]
            return {
                "nodes": nodes,
                "next_page_token": nodes[-1]["name"] if len(rows) > page_size else None,
            }
        schema = path[0]
        if not policy.allows_container((schema,)):
            raise ValueError("catalog path is not allowed")
        if len(path) == 1:
            tables = [
                item.split(".", 1)[1].lower()
                for item in patterns
                if item.split(".", 1)[0].lower() == schema.lower()
            ]
            rows = conn.execute(
                """
                SELECT table_name, table_type FROM information_schema.tables
                WHERE table_schema = %s AND table_name COLLATE "C" > %s
                  AND (%s OR lower(table_name) = ANY(%s))
                  AND lower(table_name) NOT LIKE 'pg\\_%%' ESCAPE '\\'
                  AND lower(table_name) NOT LIKE '%%information_schema%%'
                  AND lower(table_name) NOT LIKE '%%pg_catalog%%'
                  AND lower(table_name) NOT LIKE '%%pg_toast%%'
                  AND position('.' in table_name) = 0
                ORDER BY table_name COLLATE "C" LIMIT %s
                """,
                (schema, after, "*" in tables, tables, page_size + 1),
            ).fetchall()
            nodes = [
                _node("view" if row[1] == "VIEW" else "table", row[0], [schema, row[0]])
                for row in rows[:page_size]
            ]
            return {
                "nodes": nodes,
                "next_page_token": nodes[-1]["name"] if len(rows) > page_size else None,
            }
        table = path[1]
        if table.lower().startswith("pg_") or not policy.allows_object((schema, table)):
            raise ValueError("catalog path is not allowed")
        if after and (not after.isascii() or not after.isdecimal()):
            raise ValueError("invalid catalog page token")
        ordinal = int(after or "0")
        if ordinal > 1_000_000:
            raise ValueError("invalid catalog page token")
        rows = conn.execute(
            """
            SELECT column_name, data_type, is_nullable, ordinal_position
            FROM information_schema.columns
            WHERE table_schema = %s AND table_name = %s AND ordinal_position > %s
            ORDER BY ordinal_position LIMIT %s
            """,
            (schema, table, ordinal, page_size + 1),
        ).fetchall()
        nodes = [
            _node("column", row[0], [schema, table, row[0]], row[1], row[2] == "YES")
            for row in rows[:page_size]
        ]
        return {
            "nodes": nodes,
            "next_page_token": str(rows[page_size - 1][3]) if len(rows) > page_size else None,
        }


def bigquery_catalog(
    client: bigquery.Client,
    project: str,
    datasets: list[str],
    path: list[str],
    page_token: str | None,
    page_size: int,
) -> CatalogPage:
    if not _safe_name(project) or len(path) > 2 or any(not _safe_name(part) for part in path):
        raise ValueError("invalid catalog path")
    policy = SqlPolicy(
        dialect="bigquery", allowed_objects=frozenset(f"{project}.{item}.*" for item in datasets)
    )
    retry = Retry(deadline=10)
    if not path:
        iterator = client.list_datasets(
            project,
            page_size=page_size,
            max_results=page_size,
            page_token=page_token,
            retry=retry,
            timeout=10,
        )
        page = next(iterator.pages, ())
        nodes = [
            _node("dataset", item.dataset_id, [item.dataset_id])
            for item in page
            if _safe_name(item.dataset_id) and policy.allows_container((project, item.dataset_id))
        ]
        return {"nodes": nodes, "next_page_token": iterator.next_page_token}
    dataset = path[0]
    if not policy.allows_container((project, dataset)):
        raise ValueError("catalog path is not allowed")
    dataset_ref = bigquery.DatasetReference(project, dataset)
    if len(path) == 1:
        iterator = client.list_tables(
            dataset_ref,
            page_size=page_size,
            max_results=page_size,
            page_token=page_token,
            retry=retry,
            timeout=10,
        )
        page = next(iterator.pages, ())
        nodes = [
            _node(
                "view" if item.table_type in {"VIEW", "MATERIALIZED_VIEW"} else "table",
                item.table_id,
                [dataset, item.table_id],
            )
            for item in page
            if _safe_name(item.table_id) and policy.allows_object((project, dataset, item.table_id))
        ]
        return {"nodes": nodes, "next_page_token": iterator.next_page_token}
    table = path[1]
    if not policy.allows_object((project, dataset, table)):
        raise ValueError("catalog path is not allowed")
    if page_token and (not page_token.isascii() or not page_token.isdecimal()):
        raise ValueError("invalid catalog page token")
    offset = int(page_token or "0")
    if offset > 100_000:
        raise ValueError("invalid catalog page token")
    schema = client.get_table(dataset_ref.table(table), retry=retry, timeout=10).schema
    fields = schema[offset : offset + page_size]
    nodes = [
        _node(
            "column",
            field.name,
            [dataset, table, field.name],
            field.field_type,
            field.mode != "REQUIRED",
        )
        for field in fields
    ]
    next_offset = offset + len(fields)
    return {
        "nodes": nodes,
        "next_page_token": str(next_offset) if next_offset < len(schema) else None,
    }
