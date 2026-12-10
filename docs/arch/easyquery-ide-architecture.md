# EasyQuery Database IDE: product and architecture

Status: **proposed, not implemented** | Updated 2026-12-09

## 1. Product direction

EasyQuery IDE is an open-source, browser-based SQL workspace for data analysts and data engineers. Its differentiator is a compact, cloud-deployable IDE in which SQL editing, database exploration, and natural-language assistance operate on the same connection and query context.

The initial goal is **a credible everyday read-only SQL workspace**, not feature parity with DBeaver or DataGrip. Those products cover many engines, database administration, writes, transaction management, and mature editor tooling. Competing on all of those immediately would conflict with being lightweight. Earn the comparison through a fast edit-run-inspect loop, good cloud warehouse support, and trustworthy AI; expand database administration only after the core is reliable.

### Primary users and workflows

1. An analyst connects to a database, browses a schema, writes SQL, runs it, and inspects or exports bounded results.
2. The analyst asks chat to explain a table or draft a query. The proposed SQL opens in the editor for review and an explicit run.
3. An engineer selects SQL, asks for an edit or fix, reviews a diff, accepts it, and runs it separately.
4. A team deploys the same application near its databases and configures identities, network access, and model credentials without exposing database credentials to browsers.

**Design principle:** the SQL IDE must remain useful when no AI provider is configured or a model is unavailable. AI assists a user; it does not become an alternative security principal.

### First-release scope and explicit exclusions

| Include | Defer |
| --- | --- |
| PostgreSQL **and BigQuery**; browse schemas/tables/columns; connect/test | Additional databases, plug-in marketplace, and broad driver parity |
| SQL tabs, completion, run/cancel, bounded results, CSV export, saved SQL | Editing table data, DDL/DML, transactions, scripts, stored procedures |
| In-context chat and inline SQL proposals with review | Autonomous query execution, autonomous changes, multi-agent workflows |
| Multi-user, multi-tenant service; local and self-hosted deployment | Collaborative editing and public sharing |
| Optional ODN-style AI configuration, explicit context controls | Charts, BI dashboards, catalog ingestion, billing, publications, result warehouse |

Both database adapters must pass release gates before v1 is described as supporting them. Controlled writes are targeted for the **next release**, not v1. They need a separately reviewed design for permissions, confirmation, transaction semantics, auditing and recovery; v1's parser and read-only database identities must not be weakened in anticipation.

## 2. Current-state review and extraction

Reviewed on 2026-12-09: `easyquery-ide.github.io` contains only a short `README.md` at commit `6356a25`; there is no application, architecture, or project license in that repository yet. The local ODN/QueryMuse source at `open/agents/odn` was inspected at commit `f36ce0c` (its README also has local modifications). The paths below are **source-repository paths**, not files already present in EasyQuery.

ODN already has a Next.js/React/TypeScript frontend with CodeMirror, a Python/FastAPI backend, separate ADK agent and DuckDB/chart worker services, and a PostgreSQL metadata store. The code covers BigQuery, PostgreSQL, Snowflake, MySQL, and Oracle connectors. Its larger product also includes multi-tenant accounts, governance, saved artifacts, billing, catalog and publication features. These are useful references, but the application stack is not the minimal IDE.

| Candidate | Evidence in ODN | Extraction decision / work |
| --- | --- | --- |
| Editor and inline AI | `frontend/app/components/SqlEditor.tsx`, `SqlAiEdit.tsx`, `frontend/lib/sqlDiff.ts`, `docs/UI_Design_sql_ai_edit.md` | Adapt CodeMirror, diff and accept/reject behavior; separate editor state and AI requests from ODN-specific UI, aliases, and routes. |
| Workbench and explorer | `frontend/app/components/Explorer.tsx`, `WorkbenchResults.tsx`, `AppShell.tsx` | Extract interaction patterns, not the entire shell. Explorer combines workbench, chat, artifacts and app state; split by responsibility. |
| Connector contract and drivers | `backend/src/odn/platform/connectors/base.py` and `postgres.py`, `bigquery.py` | Adapt the contract and PostgreSQL metadata logic, then add other drivers individually. Make capabilities, lifecycle and resource limits explicit. |
| Query and SQL policy | `backend/src/odn/platform/query/service.py`, `platform/policy/sql_policy.py` | Reuse policy ideas and tests, but separate query execution from tenant, audit, catalog, billing and workspace dependencies. SQL parsing supplements, never replaces, database permissions. |
| Results | `frontend/app/components/ResultsGrid.tsx`, `backend/src/odn/platform/workspace/` | Reuse display ideas, not the artifact-specific API. The existing grid pages a persisted workspace artifact; it is not a generic streaming result grid. |
| Chat | `backend/src/odn/agent/tools.py`, `agent/agent.py`, `frontend/app/components/AppBrowserTools.tsx` | Reuse context and proposal patterns, not the entire ADK deployment initially. ODN's `run_sql` can execute read-only queries and send small results to the model; v1 EasyQuery instead requires explicit user execution and no result rows by default. |
| Application infrastructure | ODN tenancy, migrations, auth, platform services, worker and deploy configuration | Do not transplant wholesale. Design the smallest independent metadata, auth and deployment boundaries. |

**Important extraction risk:** ODN's PostgreSQL `PostgresExecution.batches()` calls `fetchall()` before producing Arrow batches. A downstream row cap therefore does not bound database-client memory. Replace it with incremental driver fetches and enforce row/byte/time limits while reading; test early close and cancellation. Treat other drivers' capabilities and limits as unverified until individually tested.

ODN contains an Apache-2.0 `LICENSE`; that alone does not establish ownership or permission for every source file, dependency, brand, or asset. Before copying, confirm rights and third-party licenses, preserve required copyright/license notices and any applicable NOTICE, and record file provenance and modifications. Do not copy environment files, keys, deployment secrets, customer data, or branded assets. The recommended project license and governance are described in [open-source governance](../open-source-governance.md).

## 3. Architecture decisions

These are recommendations for the first implementation, not descriptions of existing EasyQuery code.

1. **Modular application, separately scalable execution.** React/TypeScript + CodeMirror in the browser; a Python/FastAPI API and bounded query worker share one codebase and may use the same container image with different commands. PostgreSQL stores metadata and job coordination; shared object storage holds short-lived results. The API does not directly run long-lived source queries.
2. **Portable deployment, not browser-to-database connections.** Local and self-hosted Compose deployments use the same application, worker, metadata database and object-store interfaces as managed hosting. Databases and model APIs are reached from the worker/server network. Private databases require deployment inside the private network or an approved tunnel/gateway; a hosted public endpoint cannot magically reach them. See the [deployment guide](../deployment/local-and-self-hosted.md).
3. **Multi-user and tenant isolation from v1.** Authenticate users with configured OIDC and map them to explicit organizations and memberships. Enforce tenant and resource access for every request and worker operation. Both a managed service and a self-hosted organization use the same security model; a local-only development bypass must bind to loopback and be unavailable in production.
4. **Read-only by default and by database privilege.** Use a dedicated least-privilege database identity, read-only transactions where supported, and a fail-closed SQL policy. AST parsing cannot prove arbitrary functions have no side effects; database grants and network isolation are essential.
5. **Explicit human control.** The model proposes SQL; only a user action starts execution. Inline changes require acceptance, and accepting is not running. Model output, database descriptions and results are untrusted input.
6. **Small interfaces, capability-aware adapters.** One connector interface and one model-provider interface; ship adapters as built-in modules, not a third-party plugin framework. Features unavailable for a driver are shown as unavailable, not simulated.

### Logical view

```text
Browser (same-origin HTTPS)
  IDE shell: Explorer | SQL tabs | Results | optional Chat
              |          |            |          |
              +----------+------------+----------+
                         | authenticated API
Application service      v
  identity / tenant authorization / request limits
  connection & catalog services --- secret provider / connector metadata
  query API ---- tenant-scoped jobs in PostgreSQL
  AI service --- model interface -------------> configured model provider
                       bounded authorized context; no source credentials
                     |
                     v
  query workers -- connector interface ------> PostgreSQL / BigQuery
         |                     |
  PostgreSQL metadata    private result snapshots in object storage
  jobs / memberships     short TTL, tenant-scoped authorization
```

GitHub Pages may host project documentation and a landing page; it is static hosting, not the backend runtime or a way to reach private databases. Decide separately whether the website and application source stay together in this repository or move to separate repositories. Neither requires making the site the application host.

## 4. Module design

### Frontend: compact IDE, not a dashboard

- **Shell:** resizable Explorer on the left, editor tabs in the center, results below, collapsible chat on the right. Persist pane preferences locally; keyboard navigation and visible focus are required. On narrow screens show one pane at a time rather than making the editor unusable.
- **Explorer:** connection selection and lazy catalog tree; fetch child objects and columns on expansion. Never fetch the entire catalog as a prerequisite to opening the IDE.
- **Editor:** CodeMirror with dialect-aware highlighting, formatting, completion from authorized metadata, selected-statement run, tabs, dirty state, and save. Clarify selected SQL versus the whole editor before execution; v1 accepts one read-only statement.
- **Results:** render typed column metadata and bounded pages, loading/error/empty states, elapsed time, row count, truncation and cancellation status. Virtualize or page the visible grid; do not hold an unbounded result in browser memory. Export the **captured, capped result**, not a fresh database query, and label truncation. Warn users that raw CSV values may be interpreted as spreadsheet formulas and that spreadsheet imports can alter precision.
- **Chat and inline assist:** share the active connection and explicitly selected table/query context. Opening proposed SQL in a tab does not run it. Inline edits show a diff, reject stale proposals when the editor changes, and accept as one undoable operation. Keep chat optional and separate from editor execution state.

### Backend

| Module | Responsibility | Must not own |
| --- | --- | --- |
| Identity and authorization | Validate sessions and tenant membership; authorize every connection, job, result and saved query; CSRF protection for cookie-authenticated mutations | Database/model credentials in the browser |
| Connection and secret service | Store non-secret profiles, resolve server-side secret references, test connectivity, enforce network policy | Query policy, UI logic |
| Catalog | Lazy metadata listing, schema lookup, small TTL cache and explicit refresh; preserve database naming/quoting | Automatic full-database indexing |
| Query and workers | Validate, estimate if supported, schedule, execute, limit, cancel, retain bounded results and audit outcomes | LLM decisions or browser-provided authorization |
| AI | Provider configuration, context selection, chat and SQL proposals, usage/error reporting | Direct database credentials or authority to run SQL |
| Persistence | Migrations for profiles, saved SQL, job metadata and retention metadata | Source database data beyond explicitly captured results |

Use PostgreSQL for application metadata, memberships, saved SQL, job coordination and migrations. Use private object storage for bounded, encrypted-at-rest result snapshots with per-tenant quotas and a short configurable TTL. Local/self-hosted deployments can run a compatible object store or use a filesystem-backed adapter on a persistent volume; both must implement the same authorization and cleanup contract. AI chat history is session-only by default; saved SQL persists until deleted.

When explicitly enabled in an ODN-integrated deployment, shared AI settings are owned and encrypted by ODN per ODN tenant and user. The IDE forwards authorized requests to ODN rather than copying stored model credentials; the ODN model runtime selects the personal provider or, if none is configured, its budgeted platform model. This integration is separate from the IDE's standalone ephemeral-key mode and requires an ODN-backed session and explicit chat consent.

Connection and model credentials may be supplied by an authorized user through a write-only HTTPS form, or by an administrator through a secret-manager reference/workload identity. Persist user-supplied secrets only as authenticated ciphertext using envelope encryption and an externally managed key; bind encryption context to tenant, owner, provider and secret purpose. Never return plaintext or ciphertext through public APIs. Managed deployments use a KMS; self-hosting requires a securely provisioned master key outside PostgreSQL and encrypted backups. Support rotation, deletion and revocation without silently falling back to another identity. Failure to resolve or decrypt is an explicit error. Ensure the backend credential is isolated per tenant and user; encrypting a secret is not a replacement for authorization.

### Tenancy and authorization

- **Identity:** validate OIDC issuer, audience, signature and expiry; resolve the authenticated subject to a user and active organization membership on the server. An organization switch selects among verified memberships, never by trusting a client-supplied tenant ID.
- **Roles and resources:** v1 roles are organization `admin` and `member`. Admins manage members, organization settings and organization-shared connections; members manage their own connections, saved SQL, jobs and model credentials. A shared connection is accessible only to explicitly granted members; its source-database privileges apply to everyone granted access. Results, saved SQL and chats are private to their creator in v1. No cross-tenant sharing.
- **Enforcement:** carry immutable tenant, user and authorization context through API, queue, worker, catalog cache and object storage. Apply application authorization at every operation, and PostgreSQL tenant-scoped row-level security with a non-owner/non-bypass-RLS application role as defense in depth. Tenant and owner identifiers are present in every relevant persisted record; storage keys are opaque and access is mediated by an authorized API, not public buckets.
- **Job coordination:** a narrowly privileged scheduler may discover and claim queued job IDs across tenants but cannot read credentials, SQL or results. A worker establishes the job's verified tenant/user context in a transaction before accessing protected payloads and reauthorizes before execution; reset transaction-local context when returning pooled connections. Fence stale workers with lease generations so only the current owner may publish status or results.
- **Revocation:** check current membership and connection grant at submission, before a worker resolves credentials/executes, and on every job/result access and cancellation. Membership or connection revocation prevents future access and requests cancellation of active work; a driver may not confirm cancellation. Cache keys include tenant and authorization scope, with invalidation on permission and credential changes.
- **Isolation limits:** application-level tenancy on shared infrastructure is not dedicated-compute isolation. Enforce per-tenant and per-user concurrency, storage and request quotas with fair scheduling. A stricter isolation requirement needs a separate deployment or a later dedicated worker design.

### Connector boundary

A connector exposes `test`, `list_children`, `describe`, `capabilities`, optional `estimate`, `start`, `fetch_batch`, `cancel` and `close`. Requests carry a server-resolved profile and limits; credentials never become part of a public DTO, job, log or model prompt. Results carry ordered column descriptors and typed rows, using stable column IDs rather than assuming names are unique.

The capability response distinguishes supported, unsupported and unknown for cancellation, estimation and metadata features. Preserve dialect-specific type information alongside a normalized display type; represent null, large integers, decimals, timestamps, binary and nested values without silent precision loss. JSON may encode precision-sensitive values as strings with type metadata. No Arrow transport is required in v1; internal batches may use a driver-native or Arrow representation.

For PostgreSQL, use incremental cursor fetches, a read-only role and transaction, server statement timeout, bounded connection lifetime and TLS verification in remote deployments. Cancellation must target the specific active execution rather than a reusable process ID; close cursors and connections in every terminal path. Do not promise hard cancellation when the driver or network cannot confirm it.

For BigQuery, authorize an explicit project, dataset scope, billing project and location; use a least-privilege service account/workload identity with job creation in the billing project and read access only to approved data. Dry-run when supported and display estimated bytes and location; enforce a server-owned `maximum_bytes_billed` on the actual job, and require explicit confirmation above the configured threshold. Bind confirmation to the exact user, tenant, connection, SQL, location and effective cap; rerun validation and estimation if any changes. Row limits do not limit bytes scanned. Keep the provider job ID for status/cancellation and expose unknown cost or cancellation outcome honestly.

## 5. Query and result lifecycle

1. Browser submits a connection ID, exact SQL, and requested limits. The server authenticates and authorizes the user's current tenant and connection access, and applies server-owned limits.
2. Query service parses exactly one allowed read-only statement, fails closed on unsupported or unparseable constructs, and checks authorized object scope. This is defense in depth, not a sandbox for arbitrary SQL functions. If estimate is unavailable, report **unknown**, never zero.
3. The server atomically persists a job bound to tenant, owner, connection, exact SQL and policy/limit configuration. A bounded worker claims it with a lease, rechecks authorization and resolves credentials. Before making a source submission, it durably records a fenced `submitting` state and, for BigQuery, a unique provider job ID; a crash after this point is potentially submitted, even without an acknowledgement. Fetch incrementally and enforce row, byte, time and concurrency ceilings while fetching, not after buffering the whole result. Report truncation.
4. Persist bounded result batches and ordered schema in tenant-scoped private object storage; clients poll job status and page the snapshot. Fetching subsequent pages or exporting does not re-execute SQL. Every read and cancellation rechecks tenant membership, ownership and current connection grant.
5. Cancellation is a request, not proof of cancellation: return `cancel_requested`, then the actual terminal outcome. Completion and cancellation can race; if the driver cannot confirm the outcome, surface it as unknown rather than successful cancellation. On timeout, errors, disconnects, or reaching caps, close resources and attempt driver cancellation as supported.
6. On worker lease loss, distinguish jobs known not to have been submitted from jobs whose submission outcome is uncertain. Only requeue jobs provably not submitted; otherwise reconcile the exact BigQuery job ID where possible, or mark **interrupted / database outcome unknown**. Never automatically resubmit an uncertain query. Route cancellation to the owning worker, or to BigQuery by exact provider job ID; otherwise surface uncertainty. Expire results and job metadata on schedule and delete snapshots on explicit deletion. Record minimal tenant-scoped audit metadata and terminal outcomes without credentials or result rows; SQL text logging is opt-in and retention-limited.

Suggested v1 API (illustrative, versioned under `/api/v1`):

| Operation | Contract |
| --- | --- |
| `GET/POST /connections`, `POST /connections/{id}/test` | Manage authorized profiles and write-only encrypted credentials or server-side secret references. |
| `GET /connections/{id}/catalog`, `GET /connections/{id}/schema` | Lazy, paginated catalog and typed schema using structured path components. |
| `POST /queries/check` | Validate and estimate without executing; return a structured verdict, estimate or unknown cost, and any confirmation requirement. |
| `POST /queries` | Submit one statement; return job ID and initial status, or a structured rejection/confirmation challenge. |
| `GET /queries/{id}`, `POST /queries/{id}/cancel` | Poll status or request cancellation; distinguish rejection, timeout, failure, interruption and unknown outcome. |
| `GET /queries/{id}/rows`, `GET /queries/{id}/export` | Page or export the same captured snapshot. CSV export includes truncation and expiration response headers. |
| `GET/POST/PATCH/DELETE /saved-queries` | Save and manage SQL independently of a chat session. |
| `POST /ai/chat`, `POST /ai/sql-proposals` | Return streamed progress or a structured proposal and errors; neither endpoint executes SQL. |

Use opaque page tokens bound to tenant, owner and result snapshot, with bounded page size and expiration. Return stable machine-readable error codes plus safe user-facing messages. Enforce idempotency for submission retries using a client-generated idempotency key scoped to tenant, owner and request payload; mismatched reuse is rejected. This avoids duplicate execution after a lost response, not uncertainty about an already-running database operation.

An expensive BigQuery submission returns a short-lived, single-use server-issued confirmation challenge bound to the exact authorized request and estimate; the user explicitly confirms it before a job can be submitted. Revalidate permissions, limits, SQL and estimate before execution, and require renewed confirmation if the estimate increases beyond the approved amount or policy changes. Missing/unknown estimates never become a zero-cost approval; the deployment must explicitly decide whether to reject them or allow them with the enforceable billing cap and user warning.

## 6. AI configuration, trust and data boundaries

Match ODN's user-facing options: Google Gemini (AI Studio), OpenAI, Anthropic, an OpenAI-compatible endpoint, and GitHub Copilot via the user's seat, subject to provider/SDK terms and integration verification. ODN uses per-user provider/model selection and API keys or GitHub sign-in; user configuration takes precedence over its platform model, with the platform model subject to budget controls. Reuse those patterns, not ODN's entire agent stack.

For EasyQuery, admins control enabled providers, approved endpoints, organization/platform model and budgets; users can select an allowed model and configure their own credentials. With no user model, an explicitly enabled organization/platform default may be used, with its provider, model, key source and applicable budget visible before sending data. User-key or Copilot errors must not silently fall back to another provider. An organization may disable AI entirely; users can use the SQL IDE without AI. Verify provider-specific privacy and data-processing terms for the actual deployment rather than claiming a universal policy.

- **Context:** by default send only the user's instruction, active SQL or selection, dialect, and explicitly selected authorized schema names/types/descriptions. Show what will be sent and the provider before a request. Metadata and SQL can contain sensitive information; do not assume schema is harmless.
- **Data minimization:** no credentials, unrestricted catalog, other users' content, or result rows by default. Sending rows is out of v1 scope. Make model use opt-in and disclose provider data handling; no silent provider switch on errors.
- **Untrusted content:** database metadata, comments, SQL, errors and model output can contain prompt injection. Treat them as data, constrain model output to a structured proposal, and validate it with the same query policy before execution. Never use model instructions to bypass access checks.
- **Approval:** proposal generation, editor acceptance, and query run are three distinct actions. There is no model-callable execution tool in v1. A changed SQL text or connection requires a fresh run action and policy check.
- **Failures:** provider timeout, unavailable model, malformed proposal, context truncation, and rejected SQL are visible and do not alter the editor or execute queries. AI functionality can be disabled without breaking the workbench.

## 7. Deployment, security, and operational limits

- **Network:** deploy near data sources, restrict outbound destinations and ports using administrator-managed allowlists and network controls, validate DNS resolution including redirects/rebinding, and block access to cloud metadata and internal services except explicitly approved database endpoints. Connection testing must obey the same controls. For local private databases, configure explicit approved destinations; do not simply block all private IPs.
- **Transport and secrets:** require HTTPS and verified database TLS in remote use; no secrets in URLs, logs, prompts or job records. Prefer workload identity/secret manager where available; ensure the application identity has only required access.
- **Authentication and isolation:** enforce OIDC session validation, secure/HttpOnly/SameSite cookies, CSRF defenses, tenant membership and resource authorization on every API and worker operation. No anonymous public deployment.
- **Resources:** independently cap SQL length, simultaneous jobs, per-job time, result rows/bytes, total result storage, metadata response size, AI tokens and request rate. Apply limits on the server and expose effective limits to users.
- **Observability:** structured logs, request/job correlation IDs, query duration/status and connector error categories; redact secrets and sensitive payloads. Health and readiness checks must not execute user SQL. Expose storage quota and cleanup failures.
- **Scaling and recovery:** shared PostgreSQL, private object storage, worker leases, cancellation routing and explicit uncertain-outcome handling are v1 requirements. Start with a small number of bounded workers; add replicas only after concurrency, lease-loss and recovery tests pass. Back up metadata and key material; monitor storage cleanup and queue age.

## 8. Proposed repository shape

This is a guide, not a requirement to create empty packages in advance:

```text
frontend/                 React IDE, feature modules and API client
backend/
  src/easyquery/
    api/                  HTTP contracts and identity
    connections/          profiles and secret references
    connectors/           interface and first-party adapters
    catalog/              metadata access
    query/                policy, jobs and result limits
    results/              snapshots, paging and retention
    ai/                   provider interface and proposals
    persistence/          schema and migrations
  tests/
deploy/                   container and local/self-hosted Compose example
docs/arch/                architecture and decisions
```

Favor the existing React/CodeMirror and Python/FastAPI ecosystem to lower extraction cost. Do not import ODN wholesale or create separately deployed services merely to mirror module names. Worker isolation is intentional; framework and provider integration versions remain subject to dependency and license review.

## 9. Delivery plan and release gates

| Stage | Deliverable | Exit evidence |
| --- | --- | --- |
| 0. Foundation | Confirm license/rights and owner; build local deployment, tenant identity, authorization, secret storage and worker/job foundations | A contributor can build without ODN or checked-in credentials; cross-tenant isolation tests pass. |
| 1. SQL vertical slice | PostgreSQL and BigQuery adapters, explorer, SQL editor, capped results, cancellation and saved SQL | Both adapters pass live integration and conformance tests; BigQuery location, authorization, dry-run, confirmation and billing cap are verified. |
| 2. AI-assisted IDE | ODN-style provider configuration, chat-to-editor proposal and inline diff | Each supported provider integration is verified; AI-off works; proposals never run automatically; no result rows or credentials reach the provider. |
| 3. Multi-user release | Managed and self-hosted deployment, quotas, recovery, docs and accessibility | Cross-tenant/role tests, concurrent workers, secret rotation, lease-loss recovery and local/self-hosted smoke tests pass. All stages 0–3 are required for v1. |
| 4. Next release | Design controlled writes and transactions, then additional connectors by demand | Approved write-security design and tests precede enabling writes; existing read-only deployments remain protected. |

Initial measurable acceptance targets, to validate on a documented reference machine/network rather than claim as current performance:

- Warm IDE shell interactive within **3 seconds** at p95; opening a cached schema within **500 ms** at p95, excluding database network latency.
- A **100,000-row** generated test query with a **1,000-row / 10 MiB** result limit retains at most those limits, clearly reports truncation, and does not fetch the full result into application memory. Measure peak memory and define a baseline for the reference environment.
- With **10,000 captured rows** in a separately configured test, paging stays responsive and the browser holds only the visible page plus bounded UI state; test duplicate column names and precision-sensitive types.
- No SQL is executed by chat/proposal/accept alone; no source credentials or result rows appear in captured model requests or logs. Cross-tenant and cross-user attempts against connections, jobs, result pages, exports, secrets and saved SQL must fail, including after grant revocation and on worker execution.

Test in layers: unit tests for policy, type conversion and state transitions; connector conformance tests for limits, capability reporting, cleanup and cancellation; PostgreSQL and live BigQuery integration tests against isolated test resources; API tests for auth, tenant isolation, ownership, retries and result expiry; browser tests for keyboard editing, stale diffs and explicit execution. Include a large-result memory test, worker lease loss, cancellation/completion race, provider failure, secret rotation and prompt-injection fixtures. Run focused tests during extraction and reproducible local/self-hosted end-to-end smoke tests in CI before release.

## 10. Remaining decisions before implementation

1. **Managed hosting:** The owner requested an initial deployment on the existing ODN server; its hosting environment and the relationship to the previously selected Google Cloud managed-hosting target remain to be verified. Google Cloud KMS and Cloud Storage adapters are implemented, but not live-cloud validated. Runtime, database, storage IAM/operations and the production OIDC provider remain deployment decisions; establish data-processing and residency requirements.
2. **AI policies:** Confirm approved model/provider terms, administrator defaults, endpoint allowlists and budgets. ODN's provider list is the target, not proof every integration is already available here.
3. **Open source:** Confirm the copyright owner and authority to publish/extract ODN code; adopt the recommended license and contribution policy described in [open-source governance](../open-source-governance.md).
4. **Writes:** Design authorization, transaction and approval behavior for the next release before implementation.
