"""Saved-query naming and table discovery adapted from ODN's SQL repository."""

import re
from typing import Literal

import sqlglot
from sqlglot import exp
from sqlglot.errors import SqlglotError

Dialect = Literal["postgres", "bigquery"]
MAX_QUERIES_PER_USER = 1000
KEEP_VERSIONS = 20
NAME_RE = re.compile(r"^[a-z0-9][a-z0-9_-]{0,79}$")


def normalize_name(name: str) -> str:
    name = name.strip().lower()
    name = re.sub(r"\.sql$", "", name)
    name = re.sub(r"[^a-z0-9_-]+", "_", name).strip("_-")[:80].rstrip("_-")
    if not NAME_RE.fullmatch(name):
        raise ValueError("Use letters, digits, '_' or '-' for the name.")
    return name


def tables_in(sql: str, dialect: Dialect) -> list[str]:
    try:
        statements = [statement for statement in sqlglot.parse(sql, read=dialect) if statement]
    except SqlglotError:
        return []
    out: list[str] = []
    for statement in statements:
        ctes = {cte.alias_or_name.lower() for cte in statement.find_all(exp.CTE)}
        for table in statement.find_all(exp.Table):
            parts = [part for part in (table.catalog, table.db, table.name) if part]
            if not parts or (len(parts) == 1 and parts[0].lower() in ctes):
                continue
            name = ".".join(parts)
            if name not in out:
                out.append(name)
    return out[:20]
