#!/bin/sh
set -eu

cd "$(dirname "$0")/.."
if [ -e .env ]; then
    printf '%s\n' "Refusing to overwrite .env; preserve or remove it yourself." >&2
    exit 1
fi

umask 077
secret() {
    python3 -c 'import secrets; print(secrets.token_hex(32))'
}

postgres_password=$(secret)
source_postgres_password=$(secret)
source_password=$(secret)
api_password=$(secret)
worker_password=$(secret)
queue_password=$(secret)
provisioner_password=$(secret)
maintenance_password=$(secret)
migrations_password=$(secret)
encryption_key=$(secret)

cat > .env <<EOF
# Generated for local development only. Never reuse these values in a deployment.
POSTGRES_PASSWORD=$postgres_password
EASYQUERY_SAMPLE_POSTGRES_PASSWORD=$source_postgres_password
EASYQUERY_SAMPLE_SOURCE_PASSWORD=$source_password
EASYQUERY_API_DATABASE_PASSWORD=$api_password
EASYQUERY_WORKER_DATABASE_PASSWORD=$worker_password
EASYQUERY_QUEUE_DATABASE_PASSWORD=$queue_password
EASYQUERY_PROVISIONER_DATABASE_PASSWORD=$provisioner_password
EASYQUERY_RESULT_MAINTENANCE_DATABASE_PASSWORD=$maintenance_password
EASYQUERY_MIGRATIONS_DATABASE_PASSWORD=$migrations_password
EASYQUERY_SECRET_KEYS='{"local-dev":"$encryption_key"}'
EASYQUERY_ACTIVE_SECRET_KEY_ID=local-dev
EASYQUERY_PUBLIC_ORIGIN=http://127.0.0.1:5173
EASYQUERY_OIDC_ISSUERS=
EOF

chmod 0600 .env
printf '%s\n' "Created .env with fresh local-only credentials. Keep it untracked."
