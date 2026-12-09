# Local and self-hosted deployment guide

Status: **deployment design and operator checklist, not an installation guide**. EasyQuery IDE has not been implemented yet: container images, Compose files, configuration names, and startup commands do not exist. Do not use ODN commands or credentials as substitutes. This document defines what contributors must deliver for a reproducible installation.

See the [architecture](../arch/easyquery-ide-architecture.md) for tenant isolation, supported databases and security boundaries.

## Deployment choices

| Mode | Purpose | Required boundaries |
| --- | --- | --- |
| Local development | Build and test on one developer machine | Bind all development endpoints to loopback; use disposable data, a sample read-only PostgreSQL source and a separate metadata database. A clearly marked development-only identity bypass may be used locally, never in production. |
| Self-hosted | An organization runs EasyQuery for its users | HTTPS, OIDC, tenant membership and authorization, encryption keys, persistent metadata and results, backups, network policy and quotas. |
| Managed service | An operator hosts multiple organizations | Same application security model as self-hosting, plus operator-controlled tenant onboarding, isolation tests, monitoring and incident procedures. |

All modes support multiple users and organizations in the application model. A local development bypass is only a convenience for development, not evidence that authentication or isolation works in production.

## Planned components

The initial Compose example should start:

1. The browser frontend and API, served under one origin.
2. One or more bounded query workers, using the same API contracts and tenant authorization rules.
3. A dedicated PostgreSQL **metadata** database, with a restricted application role and row-level security. This is separate from any PostgreSQL database users query.
4. Private result storage, either a compatible object store or the supported filesystem adapter, with a persistent volume and TTL cleanup.
5. For local development only, an optional disposable sample PostgreSQL **source** database with a read-only test user.
6. An OIDC provider supplied by the operator; a mock provider may be used only for local testing.

The managed deployment may use managed PostgreSQL, object storage, KMS and an external identity provider. Self-hosters may choose equivalent supported services. A single-machine deployment is suitable for evaluation, but it does not provide high availability; backups and recovery remain the operator's responsibility.

## Local development: intended workflow

Once the project provides the relevant artifacts:

1. Install the documented runtime, package managers and a supported container engine. Clone the public repository and use the provided example configuration; never commit populated secret files.
2. Start the development topology with the repository's future Compose instructions. It must create distinct metadata and sample source databases, apply migrations, and wait for readiness.
3. Open the **documented loopback address**, sign in with the local test identity or explicitly enable the development-only bypass, and connect to the sample source using its read-only role.
4. Browse its schema, run one read-only query, inspect paged results, try cancellation, and confirm writes are rejected by both application policy and the source role.
5. Optionally connect an isolated BigQuery test project and enable an allowed AI provider. Both incur external usage and require separate credentials; neither is needed for the PostgreSQL-only local smoke test. Never use production data for development.
6. Stop the services using the published instructions. Persistent metadata and result volumes require an explicit operator decision to retain or delete; deleting volumes destroys their data.

Before calling local development ready, the project must publish exact commands, version requirements, configuration reference, startup URLs, migration and reset procedures, and a tested troubleshooting section. No guessed commands are provided here.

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
