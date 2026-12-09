# easyquery.github.io
The database IDE built for the AI era.

- [Development roadmap](docs/easyquery-ide-roadmap.md)
- [Architecture](docs/arch/easyquery-ide-architecture.md)
- [Contributing](CONTRIBUTING.md) · [Security](SECURITY.md) · [Code of conduct](CODE_OF_CONDUCT.md)

Original EasyQuery work is copyright 2026 OneMuse. Licensed under
[Apache-2.0](LICENSE); existing upstream and third-party notices also apply.

## Early development

The application is not a usable IDE or production service. The backend now has
OIDC bearer-token verification and browser sessions, tenant-scoped connection
and query-job APIs, encrypted result snapshots, and a bounded read-only
PostgreSQL query worker. BigQuery execution, the database IDE, AI, a complete
production deployment, and production operations are not implemented. Run only
on your own machine; do not expose it publicly or use production data.

Requirements: Python 3.12–3.14, [uv](https://docs.astral.sh/uv/), and Node.js 24.
In separate terminals:

```sh
cd backend
uv sync --locked
uv run --locked uvicorn easyquery.api:app --host 127.0.0.1 --port 8000
```

```sh
cd frontend
npm ci
npm run dev -- --host 127.0.0.1
```

Open the loopback URL printed by Vite. The API health check is
`http://127.0.0.1:8000/healthz`; it checks the process only.

Run the same checks as CI:

```sh
cd backend
uv run --locked ruff check .
uv run --locked ruff format --check .
uv run --locked mypy src
uv run --locked pytest
```

The PostgreSQL isolation and worker tests are skipped unless
`EASYQUERY_TEST_DATABASE_URL` is set. Use **only a disposable database named
`easyquery_test`**: tests create and remove the `easyquery` schema and a temporary
database role. They refuse a database with an existing `easyquery` schema. The
test account must be able to create roles. CI uses a separate PostgreSQL service.

For development only, apply packaged metadata migrations with a database owner
role using `EASYQUERY_MIGRATIONS_DATABASE_URL` and
`uv run --locked python -m easyquery.migrate`. Migrations are checksum-checked
and run atomically. For deployment role, migration, and grant bootstrap, use
`uv run --locked easyquery-bootstrap-database` as described in the
[operator guide](docs/deployment/local-and-self-hosted.md). Neither command
makes the skeleton ready for deployment. PostgreSQL query execution requires a
tenant-authorized profile, an enabled result store, the `EASYQUERY_SECRET_KEYS`
key ring, and explicitly approved source destinations. The worker pins source
connections to approved IP addresses while verifying TLS against the configured
hostname, and applies read-only transactions, row/byte bounds, and a statement
timeout. BigQuery execution, production identity onboarding, and a complete
deployment topology remain unimplemented.

The result-storage implementation requires `EASYQUERY_RESULT_DIR`,
`EASYQUERY_SECRET_KEYS`, and `EASYQUERY_ACTIVE_SECRET_KEY_ID`. It stores
context-bound encrypted snapshots on a private filesystem volume, with a
16 MiB per-snapshot limit. TTL cleanup is an operator task using a dedicated
RLS-bypass maintenance role and `uv run --locked easyquery-cleanup-results`;
see the [self-hosting checklist](docs/deployment/local-and-self-hosted.md).

### Local Compose stack

The local Compose stack provides separate metadata and sample-source PostgreSQL
instances, a least-privilege role bootstrap, the API, worker, encrypted result
volume, and frontend. It is for local development only; it is not a supported
self-hosted or managed deployment.

```sh
bash scripts/dev-env.sh
docker compose up --build
```

Open `http://127.0.0.1:5173`; the API readiness check is
`http://127.0.0.1:8000/readyz`. Authentication requires an operator-configured
OIDC issuer and member provisioning; without those settings, only health and
readiness are available. The sample source is reachable only from the local
Compose network and accepts read-only connections. See the [Compose operator
notes](docs/deployment/local-and-self-hosted.md#local-development-with-compose).
`docker compose down` stops the stack and preserves its data volumes.

```sh
cd frontend
npm ci
npm run lint
npm run build
```
