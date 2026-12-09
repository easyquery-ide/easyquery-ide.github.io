"""Apply ordered, immutable database migrations with the database owner role."""

import hashlib
import os
import re
from pathlib import Path
from typing import Any

import psycopg
from psycopg.pq import TransactionStatus

MIGRATIONS_DIR = Path(__file__).parent / "migrations"
_MIGRATION_NAME = re.compile(r"^[0-9]{4}_[a-z0-9_]+$")


def migrate(
    conn: psycopg.Connection[tuple[Any, ...]], directory: Path = MIGRATIONS_DIR
) -> list[str]:
    """Apply migrations atomically; reject missing, changed, or out-of-order versions."""
    if conn.info.transaction_status != TransactionStatus.IDLE:
        raise ValueError("migration requires an idle connection")
    paths = sorted(directory.glob("*.sql"))
    if not paths or any(not _MIGRATION_NAME.fullmatch(path.stem) for path in paths):
        raise ValueError("migration directory must contain valid numbered SQL files")
    if len({path.stem[:4] for path in paths}) != len(paths):
        raise ValueError("duplicate migration number")
    migrations = [(p.stem, p.read_bytes()) for p in paths]
    checksums = {version: hashlib.sha256(content).hexdigest() for version, content in migrations}
    applied_now: list[str] = []
    with conn.transaction():
        conn.execute("SELECT pg_advisory_xact_lock(hashtext('easyquery_migrations'))")
        conn.execute("CREATE SCHEMA IF NOT EXISTS easyquery")
        conn.execute(
            "CREATE TABLE IF NOT EXISTS easyquery.schema_migrations "
            "(version text PRIMARY KEY, checksum text NOT NULL, "
            "applied_at timestamptz NOT NULL DEFAULT now())"
        )
        applied = dict(conn.execute("SELECT version, checksum FROM easyquery.schema_migrations"))
        for version, checksum in applied.items():
            if checksums.get(version) != checksum:
                raise ValueError(f"applied migration is missing or changed: {version}")
        if applied and any(
            version < max(applied) and version not in applied for version in checksums
        ):
            raise ValueError("cannot apply an out-of-order migration")
        for version, content in migrations:
            if version not in applied:
                conn.execute(content.decode("utf-8"))
                conn.execute(
                    "INSERT INTO easyquery.schema_migrations (version, checksum) VALUES (%s, %s)",
                    (version, checksums[version]),
                )
                applied_now.append(version)
    return applied_now


def main() -> None:
    url = os.environ.get("EASYQUERY_MIGRATIONS_DATABASE_URL")
    if not url:
        raise SystemExit("EASYQUERY_MIGRATIONS_DATABASE_URL is required")
    with psycopg.connect(url, autocommit=True) as conn:
        versions = migrate(conn)
    print("Applied migrations: " + (", ".join(versions) if versions else "none"))


if __name__ == "__main__":
    main()
