"""Re-encrypt stored connection credentials with the active key."""

import os

import psycopg

from easyquery.secrets import configured_secret_keys, rotate_connection_secrets


def main() -> None:
    url = os.environ.get("EASYQUERY_PROVISIONING_DATABASE_URL")
    if not url:
        raise SystemExit("EASYQUERY_PROVISIONING_DATABASE_URL is required")
    keys, active_key_id = configured_secret_keys()
    with psycopg.connect(url, autocommit=True) as conn:
        rotated = rotate_connection_secrets(conn, keys, active_key_id)
    print(f"Rotated {rotated} connection secrets")


if __name__ == "__main__":
    main()
