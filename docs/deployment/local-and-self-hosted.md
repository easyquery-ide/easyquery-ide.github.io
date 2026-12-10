# Local and self-hosted deployment guide

Status: **local development stack and restricted workspace preview implemented; not a production installation guide**. The [README](../../README.md#early-development) describes the local stack. General-purpose managed onboarding, self-hosting and production operations remain incomplete.

See the [architecture](../arch/easyquery-ide-architecture.md) for tenant isolation, supported databases and security boundaries.

## Deployment choices

| Mode | Purpose | Required boundaries |
| --- | --- | --- |
| Local development | Build and test on one developer machine | Bind all development endpoints to loopback; use disposable data, a sample read-only PostgreSQL source and a separate metadata database. A clearly marked development-only identity bypass may be used locally, never in production. |
| Self-hosted | An organization runs EasyQuery for its users | HTTPS, OIDC, tenant membership and authorization, encryption keys, persistent metadata and results, backups, network policy and quotas. |
| Managed service | An operator hosts multiple organizations | Same application security model as self-hosting, plus operator-controlled tenant onboarding, isolation tests, monitoring and incident procedures. |

All modes support multiple users and organizations in the application model. A local development bypass is only a convenience for development, not evidence that authentication or isolation works in production.

## Local Compose components

The local Compose stack starts:

1. The browser frontend and API, served under one origin.
2. One or more bounded query workers, using the same API contracts and tenant authorization rules.
3. A dedicated PostgreSQL **metadata** database, with a restricted application role and row-level security. This is separate from any PostgreSQL database users query.
4. Private result storage. Compose uses a persistent filesystem volume with encrypted snapshots and an operator-run TTL cleanup command. A Google Cloud Storage adapter is also implemented, but is not wired into Compose or live-cloud validated.
5. A disposable sample PostgreSQL **source** database with a read-only test user and local-CA TLS.
6. An OIDC provider supplied by the operator; a mock provider may be used only for local testing.

The owner requested an initial deployment on the existing ODN server. The protected preview runs on that Google Cloud VM; the eventual managed-service topology has not been verified. The backend has Google Cloud KMS and Cloud Storage adapters, but Cloud Run, Cloud SQL, Cloud Storage permissions/operations, and the production OIDC provider have not been validated as a deployment. Self-hosters may use Google Cloud KMS where Application Default Credentials are available or provision a local master key. A single-machine deployment is suitable for evaluation, but it does not provide high availability; backups and recovery remain the operator's responsibility.

The experimental workspace at `ide.easyquery.ai` runs on the ODN VM for separately provisioned members. Google and password-account sign-in have been verified; the latter also browsed and queried an approved PostgreSQL source. Live revocation, BigQuery execution on this deployment, off-host recovery and general production readiness remain unverified. Do not expose the development stack.

## Protected ODN preview

The handoff keeps the ODN and IDE cookies host-only and independent. The IDE creates a five-minute, browser-bound login transaction with a PKCE verifier and nonce. ODN checks its existing signed-in identity, then issues an opaque, encrypted ticket bound to that verifier; the IDE consumes the login transaction once. The ticket encapsulates the ODN bearer token without exposing it to the browser or IDE, and is stored alongside the verifier in the IDE session database. A separate service credential is required to validate it. On each IDE request ODN re-verifies the bearer and resolves its current tenant and user, so disabled ODN users and suspended ODN organizations are denied. IdP-side revocation is subject to ODN's existing token-verification behavior. The IDE session ends no later than the ODN bearer token expiry (at most one hour); starting sign-in again can use an existing ODN session. IDE logout does not log out ODN, and ODN logout does not revoke the already-issued IDE session.

The preview requires at least one separately provisioned active IDE membership. ODN demo sessions cannot sign in. The ODN identity key is the ODN origin plus `/ide-sso` as issuer and `<ODN tenant UUID>:<ODN user UUID>` as subject; no email-based account merging or automatic organization creation occurs.

### Configuration and provisioning

The following describes the initial sign-in-only preview, **not a completed production deployment**. Install and test the coordinated ODN API, frontend, Compose and Caddy changes before enabling the route. Obtain the two UUIDs from the signed-in ODN user's `/api/odn/me` response. Provision users only with their authorization; do not copy credentials or bearer tokens without authorization.

1. In ODN, set `ODN_IDE_CALLBACK_URL` to the exact IDE HTTPS URL ending in `/auth/odn/callback`, `ODN_IDE_SSO_TICKET_KEY` to a new 32-byte random key encoded as 64 hex characters, and `ODN_IDE_SSO_CLIENT_SECRET` to a different, random base64url service credential of at least 32 characters. Neither key is the ODN session secret. Keep both in the operator's secret store and restrict access.
2. In a separate, owner-only preview environment file, set `EASYQUERY_PUBLIC_ORIGIN` to the exact IDE HTTPS origin, `EASYQUERY_ODN_SSO_ORIGIN` to the exact ODN HTTPS origin, and `EASYQUERY_ODN_SSO_CLIENT_SECRET` to the same service credential. Set `POSTGRES_PASSWORD` and all six `EASYQUERY_*_DATABASE_PASSWORD` values required by [`compose.preview.yaml`](../../compose.preview.yaml) to independent random URL-safe passwords of at least 32 characters. Back up these settings securely.
3. Configure `ODN_IDE_HOSTNAME` for the shared Caddy container only after the preview is reachable on the existing ODN Docker network. Its default is `ide.localhost`; the optional route forwards only to the isolated preview proxy. The preview has no published host port and exposes only the sign-in routes and organization-list API. It does not expose connection or query APIs, start a worker, or run the Vite development server.
4. Start the isolated preview with `docker compose --env-file /secure/path/preview.env -f compose.preview.yaml up -d --build`, after confirming the network named by `ODN_PROXY_NETWORK` exists. Provision each authorized IDE member using the operator profile:

   ```sh
   docker compose --env-file /secure/path/preview.env -f compose.preview.yaml run --rm provision-member \
     --tenant-id IDE_ORGANIZATION_UUID --organization "Organization name" \
     --issuer https://easyquery.ai/ide-sso --subject ODN_TENANT_UUID:ODN_USER_UUID --role member
   ```

   Use the same IDE organization UUID for members of one IDE organization. The issuer must use the configured ODN origin, not the IDE origin.
5. Before exposing real data or calling this production-ready, validate TLS, both real account types, browser binding/replay, disabled-user and membership revocation, local logout, unauthorized paths, backups, resource limits and ODN health. A user without IDE membership is refused. Rotating either handoff key invalidates existing tickets; coordinate rotation and reauthentication. The preview has no SQL workspace or AI features and is not the M0–M2 release.

To roll back, remove or disable the `ODN_IDE_HOSTNAME` route in the managed proxy configuration, reload Caddy using the operator's validated procedure, and stop only the isolated preview services. Preserve the metadata volume and secret backups; do not remove ODN services or volumes. Revert the ODN integration through a coordinated release rather than editing only a transient server file.

### Current VM operation and rollback

The current workspace release is linked at `/opt/easyquery-ide/current`, with
its owner-only environment at `/opt/easyquery-ide/shared/workspace.env`. The
prior sign-in-only release is `/opt/easyquery-ide/releases/510b524`, with
its owner-only environment at `/opt/easyquery-ide/shared/preview.env`. The ODN release is linked at
`/opt/odn/current`. The ODN environment has a protected pre-preview backup at
`/opt/odn/shared/.env.before-ide-84e6734`; preview and ODN credentials must be
backed up securely together. These files are not a substitute for tested
off-host backups or a recovery plan.

The following ODN rollback notes predate the workspace. For an IDE-only
rollback, use the workspace instructions below and do not revert ODN.
The rollback images are tagged `odn-api-rollback:cd9b173` and
`odn-frontend-rollback:cd9b173`; the previous ODN release is
`/opt/odn/releases/cd9b173`. Before any rollback, verify those artifacts still
exist and that no later ODN deployment must be preserved. To remove the route,
switch Caddy to the prior release using its Compose files; to revert the
identity integration, retag the saved images as `one-data-navigator-api:latest`
and `one-data-navigator-frontend:prod` and recreate only the prior release's
`api` and `frontend` services with `--no-deps --no-build`. Point
`/opt/odn/current` to the prior release. Stop the preview with
`docker compose --env-file /opt/easyquery-ide/shared/preview.env -f /opt/easyquery-ide/current/compose.preview.yaml stop`;
do not remove its volume. Verify ODN health after each change.

The standard ODN environment upload replaces its environment file, and its
full deployment prunes old releases and images. Preserve the IDE settings and
rollback artifacts before using either operation, and deploy a revision
containing the coordinated handoff and Caddy route; an older revision removes
the preview integration.

### Experimental workspace candidate

`compose.workspace.yaml` is an opt-in override for the protected preview, not
a general-purpose multi-tenant production deployment. It exposes the workspace
only to provisioned members, runs a bounded worker, and stores encrypted
results in a separate persistent volume. The API and worker use internal
networks; a separate proxy permits TLS only to the configured ODN and Google
endpoints. PostgreSQL requires an additional operator-configured TCP route.
The default PostgreSQL route is disabled. Neither this proxy nor the example
network replaces host firewall and cloud network policy.

Before enabling it, restore-test a private metadata backup, preserve the
preview images, environment and metadata volume, and securely back up an
independently generated workspace encryption key. The same key ring protects
credentials and results; losing it makes both unreadable. Set
`EASYQUERY_SECRET_KEYS` and `EASYQUERY_ACTIVE_SECRET_KEY_ID` in a private
environment file. Confirm that the fixed `172.30.251.0/24` private subnet does
not overlap existing networks. Schedule `cleanup-results` under its maintenance
profile and monitor failed jobs, capacity and backups. There is no automatic
result cleanup schedule in this override.

For PostgreSQL, set `EASYQUERY_POSTGRES_EGRESS_HOST` and
`EASYQUERY_ALLOWED_DATABASE_ENDPOINTS` to the exact approved hostname and port,
and set `EASYQUERY_ALLOWED_DATABASE_CIDRS` to `172.30.251.254/32`. Supply
`EASYQUERY_POSTGRES_EGRESS_CONFIG` as an operator-owned Nginx stream
configuration that forwards the PostgreSQL port to an independently verified,
fixed public address and port. The unprivileged proxy must be able to read it.
The proxy preserves the original hostname for `verify-full` TLS; do not use
this address mapping for unapproved hosts or weaken certificate validation.
Monitor source DNS and revalidate the destination and certificate before
updating the pinned route. To trust a private or provider CA, mount its bundle
read-only into **both** API and worker using an additional Compose override,
and set `EASYQUERY_SOURCE_CA_PATH` to that in-container path.

The proxy only supports this one configured PostgreSQL hostname; changing or
adding sources requires an operator-reviewed network configuration. BigQuery
uses only explicitly configured service-account credentials; set an
organization byte cap before enabling queries. The cap is per job, not a
cumulative monetary budget. Independently enforce or monitor cloud spending.
The proxy and workspace must be tested with actual source TLS, identity,
membership, unauthorized requests and network-denial checks before exposure.

#### Optional AI chat

AI is off by default. To permit it, set `EASYQUERY_AI_ENABLED=true` and
`EASYQUERY_AI_ALLOWED_PROVIDERS` to a comma-separated subset of `openai`,
`anthropic`, and `gemini` in the API environment, then recreate the API.
For the workspace override, also set `EASYQUERY_AI_EGRESS_CONFIG` to a
readable operator-owned Nginx stream-map file containing only the approved
entries, for example:

```nginx
api.openai.com api.openai.com:443;
api.anthropic.com api.anthropic.com:443;
generativelanguage.googleapis.com generativelanguage.googleapis.com:443;
```

Omit entries for providers that are not approved, validate the proxy
configuration, and recreate the egress proxy. The default map blocks all AI
providers. An organization admin must separately enable AI, and each user must
provide a key and consent before sending a request. Keys are not persisted;
messages, recent chat history and optionally editor SQL are sent to the
selected provider, but catalog metadata and results are not sent automatically.
Review provider terms and arrange spending controls independently: the IDE
does not yet enforce AI budgets in this standalone mode. OpenAI-compatible
endpoints and GitHub Copilot are not available in standalone mode. Test
network denial and provider access before use.

An ODN-integrated deployment can instead enable
`EASYQUERY_SHARED_AI_ENABLED=true` on the IDE API after configuring the
ODN sign-in origin and service credential. This mode requires the matching ODN
AI proxy and API routes, and an ODN-backed browser session; it is off by
default and is not available to standalone OIDC sessions. ODN remains the
authoritative encrypted, per-tenant and per-user settings store. Saving or
removing a model setting in either application changes it for both, and IDE
chat is routed through ODN without retrieving the stored key. ODN supports
Gemini, OpenAI, Anthropic, OpenAI-compatible providers and GitHub Copilot,
subject to its operator configuration. The IDE organization admin must enable
chat, and each user must consent. If no personal key is configured, ODN may
use its budgeted platform model; failed or unreadable personal keys do not
silently switch providers. Selected SQL and recent chat messages are sent to
ODN and the chosen model; catalog metadata and result rows are not sent
automatically. Review ODN provider egress controls, provider terms and budgets
before enabling the feature. Validate both applications and independently
retain their rollback configurations before a deployment.

**Deployment gate:** Do not enable shared AI until ODN provider egress enforces
destination restrictions at connection time, including for custom endpoints,
and network tests confirm internal and metadata destinations are inaccessible.
This gate has not yet been met.

For rollback, disable the `easyquery-results-cleanup.timer`, restore the
original preview Compose configuration and saved images, then recreate only the
IDE API and preview; stop the IDE worker and egress proxy. On the current VM,
the timer runs hourly and its service has been tested. Preserve the metadata
and result volumes, new key ring and
backups. Migrations `0007`–`0010` are not reversed by switching images; test
old-preview compatibility before rollback, and restore the metadata backup only
with an explicit recovery plan that accounts for subsequent changes. Never
stop or replace ODN services as part of this rollback.

On the current VM, the private pre-workspace metadata backup was restored in
an isolated database and the migrations were rehearsed against that copy.
The current metadata, including the imported connection, also has a separately
restore-tested local backup. Neither is an off-host disaster-recovery strategy. The live
workspace uses an operator-pinned PostgreSQL route, verified RDS CA, and a
1 GB per-job BigQuery cap for the existing organizations. A password-account
user signed in and ran read-only PostgreSQL queries through the browser.
Live BigQuery execution, cumulative spend enforcement, source DNS monitoring,
off-host backups and general tenant onboarding remain open.

## Implemented backend capabilities and configuration

The current backend supports bearer-token verification and browser OIDC login
with PKCE, one-time browser-bound state, nonce validation, server-side hashed sessions,
HttpOnly/Secure/SameSite cookies, logout, and origin checks for cookie-based
mutations. Configure `EASYQUERY_PUBLIC_ORIGIN` to the exact HTTPS origin and
`EASYQUERY_OIDC_ISSUERS` as a JSON object keyed by issuer. Each issuer entry
contains `jwks_url`, `audience`, `authorization_endpoint`, `token_endpoint`,
`client_id`, and `redirect_uri`; `client_secret` is optional for public clients.
The callback URI must match the identity provider registration. HTTP endpoints
are accepted only for loopback development.

PostgreSQL query execution is implemented in the worker. It pins connections to
approved resolved addresses, verifies TLS using the configured hostname, sets
read-only transactions and a statement timeout, streams bounded results, and
publishes encrypted snapshots. Operators must provide `EASYQUERY_DATABASE_URL`
for the API/worker application role, `EASYQUERY_QUEUE_DATABASE_URL` for the
queue role, `EASYQUERY_SECRET_KEY_PROVIDER`,
`EASYQUERY_ACTIVE_SECRET_KEY_ID`, and either `EASYQUERY_SECRET_KEYS` for the
local provider or `EASYQUERY_KMS_KEY_IDS` for Google Cloud KMS, plus the appropriate
`EASYQUERY_ALLOWED_DATABASE_ENDPOINTS` / `EASYQUERY_ALLOWED_DATABASE_CIDRS`.
The default `EASYQUERY_RESULT_STORE_PROVIDER=filesystem` requires
`EASYQUERY_RESULT_DIR`; `google-cloud-storage` instead requires
`EASYQUERY_RESULT_BUCKET` and ADC.
Use least-privilege roles from
[`application-grants.sql`](../../backend/src/easyquery/sql/application-grants.sql).
`uv run --locked easyquery-bootstrap-database` creates service roles, applies
packaged migrations as the restricted migration role, then applies these grants.
It requires `EASYQUERY_PROVISIONING_DATABASE_URL` and password values for the six
service roles via the `EASYQUERY_*_DATABASE_PASSWORD` environment settings; inject
them from a secret manager and never commit them. The Compose stack uses this
bootstrap only for its disposable local metadata database. These backend
capabilities are not a complete or supported self-hosted deployment.

The local catalog explorer makes short, bounded metadata requests from the API.
For PostgreSQL, the API needs the same approved source network access and TLS
trust configuration as the worker; Compose mounts the sample CA for both.
BigQuery browsing requires dataset-list, table-list and table-metadata permissions
for the configured service account. Catalog requests are filtered to the
connection's object allowlist, are paginated, and recheck access after the
provider responds. They share the per-user query request-rate limit. A page may
be empty while another page is available because unauthorized BigQuery objects
are filtered out. **Test connection** performs a metadata request only; it does
not prove that a particular SQL query or BigQuery job can run. Editor completion
uses only the currently visible catalog page: open a schema or dataset for table
names, or a table for its columns. It is not a complete schema index, and
BigQuery suggestions use dataset/table paths rather than project-qualified paths.
Refreshing or navigating the catalog fetches metadata again; completion is not
a substitute for current authorization checks when running SQL.

The local workspace also supports BigQuery profiles using encrypted service-account
JSON, an explicit billing project and location, and allowed datasets. A query is
dry-run before submission and again in the worker. Table queries require explicit
confirmation even below the usual 10 GiB threshold because estimates can
understate actual work; the confirmation shows the maximum billed bytes. A
zero-byte estimate for a table query is treated as unknown and cannot run: Google
documents that row-level security and federated sources can hide or underestimate
scans. This also rejects genuinely zero-byte table queries until a reliable
distinction is available. See [BigQuery dry-run limitations](https://cloud.google.com/bigquery/docs/running-queries#dry-run-query).

The current per-job maximum billed is 100 decimal GB for members and 200 decimal
GB for administrators. An operator can impose a lower organization-wide cap
using an appropriately restricted metadata-database administrative connection:

```sql
INSERT INTO easyquery.tenant_usage (tenant_id, max_bigquery_bytes)
VALUES ('ORGANIZATION_UUID', 1000000000)
ON CONFLICT (tenant_id) DO UPDATE SET max_bigquery_bytes = EXCLUDED.max_bigquery_bytes;
```

Set `max_bigquery_bytes` to `NULL` to remove that organization override; it
cannot increase the role-based cap. The API and worker cannot modify this
setting. A changed cap invalidates outstanding estimates and queued jobs are
rechecked before submission; it does not retroactively cap an already-submitted
job. These are byte limits, not dollar budgets. BigQuery may process more than
the displayed estimate after the final dry run, up to the configured per-job
cap. Operators must set separate cloud billing controls and avoid using this
experimental workspace for unapproved charges. Provider job reconciliation,
live cancellation, and production egress controls remain incomplete. For an
uncertain BigQuery job, the workspace can check its exact provider job ID without
resubmitting SQL. A successful lookup reports the provider status but does not
restore captured results or change the internal unknown status. A failed lookup
does not prove the job was never submitted. Local Compose worker egress is not
a production network policy.

## Current result-storage configuration

The filesystem adapter stores context-bound encrypted snapshots under
`EASYQUERY_RESULT_DIR`. The directory must be private to the service account and
persistent across restarts. This is the default and is used by local Compose. The stack defaults
`EASYQUERY_SECRET_KEY_PROVIDER` to `local`. The same key ring protects snapshots
and encrypted connection credentials. The current snapshot limit is 16 MiB per
result, and the metadata schema defaults each tenant's aggregate result-storage
quota to 1 GiB.

### Captured-result CSV

`GET /api/organizations/{tenant_id}/queries/{job_id}/export` downloads the
authorized, unexpired captured snapshot without rerunning SQL. The response
includes `X-EasyQuery-Result-Truncated` (`true` or `false`) and
`X-EasyQuery-Result-Expires-At` (ISO 8601). CSV preserves column order and
duplicate names, uses UTF-8 and standard CSV quoting, represents nested arrays
and objects as compact JSON, and writes null and empty strings as empty cells.
Precision-sensitive strings are preserved in the file; spreadsheet software
may still change them on import.
PostgreSQL integers outside JavaScript's safe integer range are represented as
decimal strings in snapshots and result pages, as are PostgreSQL decimal values.

Like ODN's artifact CSV, values and headers are not modified to prevent
spreadsheet formulas. A cell starting with `=`, `+`, `-`, `@`, or other
spreadsheet-specific trigger can be interpreted as a formula. Treat exports
containing untrusted data as unsafe to open directly in spreadsheet software;
import as text or use a trusted viewer. CSV is not a lossless typed format.

### Google Cloud Storage result adapter

The backend can store encrypted snapshots in a Google Cloud Storage bucket.
Configure `EASYQUERY_RESULT_STORE_PROVIDER=google-cloud-storage` and
`EASYQUERY_RESULT_BUCKET` alongside the secret-key settings described below.
The API, worker and cleanup workload identities need bucket-scoped permissions
to create, read and delete objects. The adapter creates UUID-named objects
without overwriting an existing object, pins each read to the generation whose
metadata it inspected, and keeps the existing application-side authenticated
encryption and tenant-bound context. It does not configure bucket lifecycle,
retention, versioning, replication, backup or IAM for you.

The adapter has fake-client unit coverage, but has not been tested against a
live project. Validate workload identity, least-privilege bucket permissions,
timeouts, retries, object lifecycle, deletion/retention, backup and recovery
before selecting it for production. Local Compose remains on filesystem storage.

### Google Cloud KMS key wrapping

Set `EASYQUERY_SECRET_KEY_PROVIDER=google-cloud-kms`,
`EASYQUERY_KMS_KEY_IDS` to a JSON object mapping stable key IDs to full
CryptoKey resource names, and `EASYQUERY_ACTIVE_SECRET_KEY_ID` to one of those
IDs. For example:

```sh
EASYQUERY_SECRET_KEY_PROVIDER=google-cloud-kms
EASYQUERY_KMS_KEY_IDS='{"prod-v1":"projects/PROJECT_ID/locations/LOCATION/keyRings/RING/cryptoKeys/KEY"}'
EASYQUERY_ACTIVE_SECRET_KEY_ID=prod-v1
```

Use a symmetric `ENCRYPT_DECRYPT` CryptoKey. EasyQuery generates a fresh
256-bit data-encryption key per secret, uses AES-256-GCM in the application to
encrypt the secret, and asks KMS to wrap only that data key. Authenticated
encryption context includes the tenant, owner, provider, purpose and key ID.
KMS calls use Google Application Default Credentials (ADC); do not store
service-account JSON keys in the application environment. Grant the API and
worker workload identities `roles/cloudkms.cryptoKeyEncrypterDecrypter` on
the specific CryptoKey. The secret-rotation command also needs this role.

For local development with a Google identity, use
[`gcloud auth application-default login`](https://cloud.google.com/docs/authentication/application-default-credentials).
In production, use the platform's workload identity integration with ADC. Keep
old CryptoKeys available in `EASYQUERY_KMS_KEY_IDS` until connection secrets
have been rewrapped and result snapshots encrypted under them have expired or
been removed. Rotating a CryptoKey's primary version does not require changing
the key ID mapping; retain old key versions so existing ciphertext remains
decryptable. See Google's [Cloud KMS roles](https://docs.cloud.google.com/kms/docs/reference/permissions-and-roles)
and [Python client documentation](https://docs.cloud.google.com/python/docs/reference/cloudkms/latest).

Run packaged migrations using a dedicated trusted migration role with `BYPASSRLS`;
it owns a narrowly scoped security-definer function that reconciles jobs after
membership revocation. Never use that role for API or worker runtime connections.
Migration `0007_saved_queries` backfills version history for existing saved SQL.
It rejects duplicate names within an owner and organization rather than deleting
data. Before upgrading an existing database, back it up and resolve any such
duplicates explicitly; test the upgrade and restore on a separate copy first.

Expired metadata and result objects are removed by
`uv run --locked easyquery-cleanup-results`. The command requires
`EASYQUERY_RESULT_MAINTENANCE_DATABASE_URL` and the configured result-store
settings (`EASYQUERY_RESULT_DIR` for filesystem storage or
`EASYQUERY_RESULT_BUCKET` plus ADC for Cloud Storage), as well as the
encryption-key settings above. Its dedicated database role must have `BYPASSRLS`
but only the result-metadata and usage-counter grants listed in
[`application-grants.sql`](../../backend/src/easyquery/sql/application-grants.sql); never use
the API or worker role for cleanup. Schedule this command operationally. The
local Compose stack includes a manual cleanup service profile; automatic
scheduling and a complete self-hosting guide remain unimplemented.

## Local development with Compose

From the repository root, generate local-only credentials and start the stack:

```sh
bash scripts/dev-env.sh
docker compose up --build
```

The local frontend enables an experimental SQL workspace. After configuring an
OIDC issuer and provisioning a member as described below, users can add an
approved PostgreSQL connection, run the editor text or selection, inspect paged
captured results, cancel active work and download a captured CSV. The sample
source is `sample-source:5432`, database `easyquery_sample`, user
`easyquery_readonly`, with `analytics.sample_sales` as an allowed object; its
password is in the private local `.env`. The workspace requires the backend
destination allowlist and a verified TLS certificate; it does not bypass either.
Saved SQL is private to its owner and organization. Users can search, save,
reopen, delete and inspect up to 20 retained versions; concurrent edits are
rejected rather than overwritten. Search returns at most 500 matches, so narrow
the search if needed. The experimental workspace also supports BigQuery execution
and catalog browsing as described above. Optional AI configuration is described
above. Never commit
or share the service-account JSON file. Profile owners can replace credentials
and delete unused connections. Deletion is blocked while any user's query
history references the connection, including history hidden from the owner.
There is currently no job-history deletion workflow, so such a connection may
remain undeletable. These local changes are not necessarily deployed to the
restricted public preview.
The results panel shows elapsed time from job creation, including queue and
result-publication time; it is not the database's execution duration. It stops
at the IDE's terminal status, or when the outcome becomes unknown, and does not
measure any provider work that might continue afterward.

The result volume must be owned by the runtime user and private (mode `0700`).
New Compose volumes inherit these permissions from the image. An existing
volume created with broader permissions requires an operator to correct its
ownership and mode before queries can publish results; do not remove it merely
to reset permissions.

The generator creates a mode-0600 `.env` file with fresh random local database
passwords and an encryption key; it refuses to overwrite an existing file.
Never reuse those values outside this disposable stack. The sample source
accepts a read-only user and exposes `analytics.sample_sales`; its local CA is
mounted read-only into the worker for `verify-full` TLS. Metadata, source and
encrypted results use separate named volumes. Only frontend and API ports are
published, bound to loopback.

Open `http://127.0.0.1:5173`; API readiness is at
`http://127.0.0.1:8000/readyz`. The frontend dev server proxies API, auth and
health routes. OIDC is not configured by default. To use authenticated routes,
register `http://127.0.0.1:5173/auth/oidc/callback` with the provider and set
`EASYQUERY_OIDC_ISSUERS` in the ignored `.env` file. Its JSON value is keyed by
the exact issuer and includes `jwks_url`, `audience`, `authorization_endpoint`,
`token_endpoint`, `client_id`, and `redirect_uri`. Then provision the first
organization member using the issuer and exact `sub` claim from that provider:

```sh
docker compose run --rm provision-member \
  --tenant-id 11111111-1111-4111-8111-111111111111 \
  --organization "Local EasyQuery" \
  --issuer "https://issuer.example" \
  --subject "provider-subject" \
  --role admin
```

Keep the chosen tenant ID for subsequent members. The command uses the
least-privilege provisioner role and a narrowly scoped database function; it
does not grant that role direct table access or RLS bypass. Without OIDC and
member provisioning, only health and readiness are available, so the stack is
for development rather than a working IDE.

Run `docker compose down` to stop services while retaining local data. Do not
remove named volumes unless you intend to permanently delete the local metadata,
sample database, TLS keys and encrypted result snapshots.

This stack is a local development convenience, not an internet-facing
deployment. It does not provide backups, automatic result cleanup, production
OIDC, KMS, network-policy enforcement or high availability.

## Host-run development

Contributors may still run the API and frontend directly from the host as
described in the [README](../../README.md#early-development). That workflow
does not provision databases, credentials or identity.

## Self-hosting: operator checklist

### 1. Identity and network

- Configure a trusted OIDC issuer, client and callback for the deployment hostname. Establish a bootstrap administrator, organization and member onboarding process; verify logout, session expiry and revocation.
- Terminate TLS at a trusted reverse proxy and use secure session cookies and CSRF protection. Do not expose the development bypass or unauthenticated administrative endpoints.
- Place workers where they can reach approved database endpoints. Apply outbound network policy to connection tests, metadata lookups, query execution and configurable AI endpoints, including DNS rebinding and redirect protections. Explicitly allow intended private database endpoints; block metadata and other internal services unless separately required and approved.
- Provision a read-only PostgreSQL database role and enforce TLS certificate verification. In BigQuery, authorize only intended datasets plus job creation in the chosen billing project, set the correct location, and prefer workload identity or an approved secret manager over long-lived keys.

### 2. State, secrets and retention

- Provision an application PostgreSQL database and a private result store; configure migrations and non-owner/non-bypass-RLS application roles. Enable encryption at rest and restrict access to the application identity.
- Provision an external secret-management or KMS service, or a securely stored self-hosted master key, **outside** the metadata database. Protect and back up the key separately. Losing it can make encrypted connection and AI credentials unrecoverable. Document rotation and restoration before accepting production data.
- Set per-user and per-tenant query concurrency, duration, rows, result bytes, storage, metadata and AI limits. Configure BigQuery scan/billing caps and an approval threshold. Set result/job retention, deletion, quotas and audit-log retention; saved SQL persists until deleted.
- Back up metadata and encryption keys; if result persistence across failures is required, back up result storage too. Test restore, migrations and rollback on a non-production environment. Avoid logging credentials, result rows or unredacted model prompts.

### 3. Configure AI, if desired

An administrator should enable only approved providers and endpoints and review their data-processing terms. The intended options mirror ODN: Gemini, OpenAI, Anthropic, an OpenAI-compatible endpoint, and GitHub Copilot via the user's seat. Users may configure allowed personal keys or sign in with Copilot; an explicitly enabled organization default can be used when no personal provider is configured. Endpoint access must follow outbound allowlists.

AI may be disabled entirely. When enabled, explain to users which SQL, selected metadata, provider and model will be sent; v1 does not send result rows. Provider failures or invalid personal credentials must not trigger an undisclosed provider switch.

### 4. Verify before opening access

- Confirm HTTPS, OIDC, secure cookies, membership and role restrictions; attempt unauthorized cross-user and cross-organization connection, job, result and secret access.
- Test PostgreSQL and BigQuery with isolated read-only sources. Verify actual BigQuery job location, estimated-cost confirmation, maximum billed bytes, query limits and cancellation behavior.
- Execute the same query through submit, poll, paged results and export; verify export uses the captured snapshot, and that TTL cleanup removes expired results.
- Simulate worker interruption and verify no uncertain query is automatically resubmitted. Test secret rotation, quota failures, backup/restore and provider outage.
- Monitor queue age, worker health, tenant quotas, failed cleanup and error rates. Publish operator contacts and incident response procedures.

## Required documentation before release

Replace this design checklist with versioned, tested guides for exact Compose and managed deployment commands, configuration keys, upgrade/rollback, authentication bootstrap, secrets/KMS, backup/restore, BigQuery costs, network routing, monitoring and troubleshooting. Test the published commands on a clean machine in CI where possible; mark any untested cloud-provider steps explicitly.
