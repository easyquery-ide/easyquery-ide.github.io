"""Provision least-privilege database roles and bootstrap the metadata schema."""

import base64
import hashlib
import hmac
import os
import secrets
from collections.abc import Mapping
from importlib.resources import files

import psycopg
from psycopg import sql
from psycopg.conninfo import make_conninfo

from easyquery.migrate import migrate

ROLE_PASSWORD_ENV = {
    "easyquery_api": "EASYQUERY_API_DATABASE_PASSWORD",
    "easyquery_worker": "EASYQUERY_WORKER_DATABASE_PASSWORD",
    "easyquery_worker_queue": "EASYQUERY_QUEUE_DATABASE_PASSWORD",
    "easyquery_provisioner": "EASYQUERY_PROVISIONER_DATABASE_PASSWORD",
    "easyquery_result_maintenance": "EASYQUERY_RESULT_MAINTENANCE_DATABASE_PASSWORD",
    "easyquery_migrations": "EASYQUERY_MIGRATIONS_DATABASE_PASSWORD",
}
_BYPASS_RLS_ROLES = {"easyquery_result_maintenance", "easyquery_migrations"}


def provision_roles(
    conn: psycopg.Connection[tuple[object, ...]],
    passwords: Mapping[str, str],
) -> None:
    """Create/update only the fixed service roles; require a database superuser."""
    missing = set(ROLE_PASSWORD_ENV) - passwords.keys()
    if missing:
        raise ValueError(f"database role passwords are missing for: {', '.join(sorted(missing))}")
    if any(
        not isinstance(passwords[role], str)
        or len(passwords[role]) < 32
        or not passwords[role].isascii()
        or any(ord(char) < 33 or ord(char) > 126 for char in passwords[role])
        for role in ROLE_PASSWORD_ENV
    ):
        raise ValueError("database role passwords must be at least 32 printable ASCII characters")
    if conn.info.transaction_status != psycopg.pq.TransactionStatus.IDLE:
        raise ValueError("database role provisioning requires an idle connection")
    is_superuser = conn.execute(
        "SELECT rolsuper FROM pg_catalog.pg_roles WHERE rolname = current_user"
    ).fetchone()
    if is_superuser is None or not is_superuser[0]:
        raise PermissionError("database role provisioning requires a superuser connection")

    with conn.transaction():
        conn.execute("SELECT pg_advisory_xact_lock(hashtext('easyquery_role_provisioning'))")
        iteration_setting = conn.execute(
            "SELECT current_setting('scram_iterations', true)"
        ).fetchone()
        iteration_value = iteration_setting[0] if iteration_setting else None
        if isinstance(iteration_value, str):
            try:
                iterations = int(iteration_value)
            except ValueError:
                raise RuntimeError("PostgreSQL scram_iterations is invalid") from None
        else:
            iterations = 4096
        existing = {
            row[0]
            for row in conn.execute(
                "SELECT rolname FROM pg_catalog.pg_roles WHERE rolname = ANY(%s)",
                (list(ROLE_PASSWORD_ENV),),
            )
        }
        for role in ROLE_PASSWORD_ENV:
            if role not in existing:
                conn.execute(sql.SQL("CREATE ROLE {}").format(sql.Identifier(role)))
            bypass = "BYPASSRLS" if role in _BYPASS_RLS_ROLES else "NOBYPASSRLS"
            verifier = _scram_verifier(passwords[role], iterations)
            # Avoid sending cleartext role passwords in ALTER ROLE statements or server logs.
            conn.execute(
                sql.SQL(
                    "ALTER ROLE {} WITH LOGIN NOSUPERUSER NOCREATEDB NOCREATEROLE "
                    "NOREPLICATION {} PASSWORD {}"
                ).format(
                    sql.Identifier(role),
                    sql.SQL(bypass),
                    sql.Literal(verifier),
                )
            )


def apply_application_grants(conn: psycopg.Connection[tuple[object, ...]]) -> None:
    """Apply the packaged least-privilege grants after migrations have run."""
    if conn.info.transaction_status != psycopg.pq.TransactionStatus.IDLE:
        raise ValueError("application grants require an idle connection")
    grant_sql = (
        files("easyquery.sql").joinpath("application-grants.sql").read_text(encoding="utf-8")
    )
    with conn.transaction():
        conn.execute(grant_sql, prepare=False)


def _scram_verifier(password: str, iterations: int) -> str:
    salt = secrets.token_bytes(16)
    salted_password = hashlib.pbkdf2_hmac("sha256", password.encode("ascii"), salt, iterations)
    client_key = hmac.new(salted_password, b"Client Key", hashlib.sha256).digest()
    stored_key = hashlib.sha256(client_key).digest()
    server_key = hmac.new(salted_password, b"Server Key", hashlib.sha256).digest()
    salt64 = base64.b64encode(salt).decode("ascii")
    stored_key64 = base64.b64encode(stored_key).decode("ascii")
    server_key64 = base64.b64encode(server_key).decode("ascii")
    return f"SCRAM-SHA-256${iterations}:{salt64}${stored_key64}:{server_key64}"


def bootstrap_database(
    admin_dsn: str,
    passwords: Mapping[str, str],
) -> list[str]:
    """Provision service roles, run migrations as the migration role, then grant access."""
    provision_dsn = make_conninfo(admin_dsn)
    with psycopg.connect(provision_dsn, autocommit=True) as admin:
        provision_roles(admin, passwords)
        database_name = admin.execute("SELECT current_database()").fetchone()
        if database_name is None:
            raise RuntimeError("could not identify the provisioning database")
        role_identifiers = sql.SQL(", ").join(sql.Identifier(role) for role in ROLE_PASSWORD_ENV)
        admin.execute(
            sql.SQL("GRANT CONNECT ON DATABASE {} TO {}").format(
                sql.Identifier(database_name[0]), role_identifiers
            )
        )
        admin.execute(
            sql.SQL("GRANT CREATE ON DATABASE {} TO easyquery_migrations").format(
                sql.Identifier(database_name[0])
            )
        )

    migration_dsn = make_conninfo(
        admin_dsn,
        user="easyquery_migrations",
        password=passwords["easyquery_migrations"],
    )
    try:
        with psycopg.connect(migration_dsn, autocommit=True) as migrator:
            applied = migrate(migrator)
    finally:
        with psycopg.connect(provision_dsn, autocommit=True) as admin:
            database_name = admin.execute("SELECT current_database()").fetchone()
            if database_name is None:
                raise RuntimeError("could not identify the provisioning database")
            admin.execute(
                sql.SQL("REVOKE CREATE ON DATABASE {} FROM easyquery_migrations").format(
                    sql.Identifier(database_name[0])
                )
            )

    with psycopg.connect(provision_dsn, autocommit=True) as admin:
        apply_application_grants(admin)
    return applied


def main() -> None:
    admin_dsn = os.environ.get("EASYQUERY_PROVISIONING_DATABASE_URL")
    if not admin_dsn:
        raise SystemExit("EASYQUERY_PROVISIONING_DATABASE_URL is required")
    missing = [env for env in ROLE_PASSWORD_ENV.values() if not os.environ.get(env)]
    if missing:
        raise SystemExit("database role password settings are required: " + ", ".join(missing))
    passwords = {role: os.environ[env] for role, env in ROLE_PASSWORD_ENV.items()}
    applied = bootstrap_database(admin_dsn, passwords)
    print("Database role bootstrap complete; applied migrations: " + (", ".join(applied) or "none"))


if __name__ == "__main__":
    main()
