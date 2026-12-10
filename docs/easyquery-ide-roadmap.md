# EasyQuery IDE development roadmap

- **Last reviewed:** 2026-12-10
- **Current stage:** M0–M2 in progress
- **Next release:** v1, multi-user, read-only SQL IDE with PostgreSQL and BigQuery

This is the living development plan for EasyQuery IDE. The [architecture](./arch/easyquery-ide-architecture.md) describes the design and security boundaries; this document tracks delivery. See also the [deployment guide](./deployment/local-and-self-hosted.md) and [open-source governance](./open-source-governance.md).

## How to maintain this roadmap

- Every item has a stable ID. Keep the ID when the status or description changes; split large items into smaller issues and link them from the item.
- Use **Planned**, **In progress**, **Blocked**, or **Done**. A task is Done only when its acceptance condition is met and linked evidence (PR, commit, test, or document) is recorded. Do not equate an ODN feature, a design, or a merged skeleton with a working EasyQuery feature.
- With each relevant change, update its status, owner, issue/PR link, blockers and evidence in the same PR when practical. If tracking changes separately, link the follow-up issue. Use `Unassigned` and `None yet` until real assignments and links exist.
- Add material completion, scope and release decisions to the progress log with a date. Keep past entries; correct mistakes with a new entry. Update the review date when the roadmap is reviewed.
- Items may run in parallel when their prerequisites permit. Check the release gates before labeling a release ready. A skipped or unavailable test is a recorded limitation, not a pass.
- This file tracks public project work; do not include credentials, customer data or sensitive vulnerability details. Report security issues privately using the [security process](../SECURITY.md).

## Current snapshot

| Area | Status | Evidence / next action |
| --- | --- | --- |
| Product and architecture | Done for initial planning | [Architecture](./arch/easyquery-ide-architecture.md) documents the proposed design and agreed product direction. |
| Local and self-hosted guidance | In progress | A local [Compose stack](./deployment/local-and-self-hosted.md#local-development-with-compose) and restricted workspace preview are running. A local metadata backup was restore-tested; off-host recovery and a production-grade deployment remain open. |
| Open-source governance | In progress | Apache-2.0, OneMuse as copyright owner and the initial maintainer were approved; [private vulnerability reporting](../SECURITY.md) is enabled. An initial dependency/asset inventory is recorded in [governance](./open-source-governance.md); distribution notices and LGPL/MPL review remain. |
| Application skeleton | In progress | The restricted workspace has an editor, saved SQL, query execution, results and lazy catalog browsing; general deployment automation is missing. |
| M1 backend foundations | In progress | Bearer and browser OIDC authentication, tenant/resource APIs, encrypted connection profiles, SQL-policy submission, durable jobs, PostgreSQL execution, renewable execution leases, Google Cloud KMS key wrapping, filesystem and Google Cloud Storage result adapters, and least-privilege member/role bootstrap are implemented; live cloud validation, production identity configuration, deployment wiring and complete crash/recovery testing remain. |
| Connectors and AI | In progress | PostgreSQL was queried through the live restricted preview; BigQuery execution was tested locally but not on this deployment. Provider recovery and configurable AI remain open. |
| Owners, issues and release date | Partly assigned | The initial maintainer is named; item owners and issues remain unassigned, and no dates or estimates are committed. |

**Agreed scope:** v1 is read-only, supports both PostgreSQL and BigQuery, and includes multi-user/tenant isolation, managed and self-hosted deployment, and optional ODN-style AI. Controlled writes and transactions are targeted for the next release and require their own security design.

**Extraction rule:** reuse ODN's SQL workbench implementation and behavior wherever applicable; change it only when its existing design or code conflicts with EasyQuery's IDE goals or required security boundaries. Track source and modifications in the [provenance record](./odn-provenance.md), and verify behavior with the relevant ODN tests.

## Milestones and dependencies

| Milestone | Outcome | Prerequisites | Status |
| --- | --- | --- | --- |
| M0: Open-source foundation | Rights, contribution process and reproducible application skeleton | None | In progress |
| M1: Multi-user platform | Identity, tenancy, credentials and safe query job infrastructure | M0 skeleton; rights approval before extracting ODN code | In progress |
| M2: Read-only IDE | Both connectors, editor, explorer and result lifecycle | M1 security and job foundations | In progress |
| M3: AI-assisted work | Configurable providers, chat and inline SQL proposals | M1 security; M2 editor and authorized metadata | Planned |
| M4: v1 release | Verified managed and self-hosted multi-user deployment | M0–M3 and all v1 release gates | Planned |
| M5: Next release | Safely designed controlled writes and transactions | v1 release and separate write-security design | Planned |

These are delivery dependencies, not calendar commitments. Development of independent components can overlap, but nothing is release-ready before its prerequisites and acceptance checks pass.

## M0 — Open-source foundation

Default for all unclaimed items: **Owner:** Unassigned; **issue/PR:** None yet.

### M0-01 — Rights and licensing · In progress

- [x] The user confirmed EasyQuery and ODN are the same team and that ODN reuse is permitted; the [ODN license](../licenses/odn-Apache-2.0.txt) is retained.
- [x] OneMuse was identified as the copyright owner for original work and [Apache-2.0](../LICENSE) was adopted for the project.
- [x] Add Apache-2.0 package metadata, record pinned dependency/assets in the [governance inventory](./open-source-governance.md), and obtain project-owner approval for the inventoried dependency distribution.
- [ ] Include and verify applicable license texts/notices with redistributed dependency artifacts, including LGPL-3.0-only Psycopg and MPL-2.0 packages.

### M0-02 — Community and security process · Complete

- [x] A [governance recommendation](./open-source-governance.md) describes a proposed process.
- [x] The initial maintainer, [contribution and release process](../CONTRIBUTING.md), [code of conduct](../CODE_OF_CONDUCT.md), and [security reporting process](../SECURITY.md) are documented; GitHub private vulnerability reporting was enabled and verified.
- [x] The project owner confirmed `admin@easyquery.ai` is monitored, and the policies are published in the repository.

### M0-03 — Extraction provenance · In progress

- [x] The [provenance record](./odn-provenance.md) identifies the extracted OIDC verifier, SQL policy and their tests, their source revision, modifications and upstream license.
- [ ] Review third-party dependencies and assets; record each further extraction and applicable notices. Complete this item only when the process is in place and all adopted material is accounted for.

### M0-04 — Project skeleton and quality checks · Complete

- [x] A development-only [frontend](../frontend/src/App.tsx), [API](../backend/src/easyquery/api.py), PostgreSQL worker, dependency locks, local checks and [CI configuration](../.github/workflows/ci.yml) exist. The frontend remains a skeleton.
- [x] Backend lint, formatting, typing and tests and frontend lint/build passed locally. The API and frontend responded on loopback.
- [x] Frontend lint/build passed inside the Node 24 Compose image; local Compose started the API, worker, metadata database, source database and frontend, and readiness plus same-origin proxy checks passed. A Compose smoke job is configured in CI.
- [x] Validate from a clean checkout in [hosted CI](https://github.com/easyquery-ide/easyquery-ide.github.io/actions/runs/48429504137): backend, frontend and local-Compose jobs all pass. The first run exposed a transient frontend connection reset; readiness checks now retry transient errors. Non-blocking GitHub Actions runtime deprecation annotations remain to review; add frontend behavior tests when the UI implements behavior.

### M0-05 — Local topology · In progress

- [x] The [deployment checklist](./deployment/local-and-self-hosted.md) and README document the local Compose topology and startup flow.
- [x] Implement and document Compose services for the API, worker, separate metadata and sample PostgreSQL databases, private result storage and frontend. Local smoke tests verified role bootstrap, readiness, the frontend/API proxy, TLS-verified read-only sample queries and write rejection; the same topology has a CI smoke job.
- [x] Verify clean-checkout startup, readiness and teardown in hosted Compose CI; local smoke tests separately verify metadata/source databases, TLS-verified read-only source queries and write rejection.
- [ ] Extend the development topology and guide into a clean-machine, production-grade self-hosting workflow. The current skeleton is not a production-ready IDE.

## M1 — Multi-user platform and query foundations

Default: **Owner:** Unassigned; **issue/PR:** None yet. M0-04 clean-checkout hosted CI now passes; remaining M0/M1 work includes open-source notices, production identity/KMS operations, Google Cloud deployment wiring and reliability evidence. ODN reuse and the project license were authorized; third-party rights and provenance review remain open.

### M1-01 — Identity and organizations · In progress

- [x] ODN's [OIDC verifier](../backend/src/easyquery/identity/oidc.py) and [token tests](../backend/tests/identity/test_oidc.py) were adapted, including signature, issuer, audience and expiry checks.
- [x] Trusted issuer configuration, bearer-token authentication, stable internal user IDs, organization discovery, membership provisioning and membership checks are wired into backend APIs.
- [x] Implement browser OIDC login/logout with PKCE, one-time browser-bound state, nonce validation, hashed server-side sessions, secure cookies and cookie-mutation Origin checks. Integration tests cover cross-browser state rejection, the callback, replay rejection, session lookup, logout and CSRF rejection.
- [x] The member-provisioning CLI uses a scoped security-definer function and a non-BYPASSRLS role; integration coverage verifies provisioning works while direct table inserts are denied.
- [x] Document and test the local operator bootstrap, member provisioning, and restricted database role workflow.
- [x] Verify real Google and password-account sign-in through the deployed ODN handoff; the administrator also confirmed separate IDE logout.
- [ ] Document and test live session expiry and revocation operations.

### M1-02 — Tenant and resource authorization · In progress

- [x] The [RLS migrations](../backend/src/easyquery/migrations/0001_tenancy.sql) and [transaction context](../backend/src/easyquery/tenancy.py) cover organizations, memberships, saved queries, connections, grants, jobs, usage and private result metadata. PostgreSQL tests cover cross-tenant/user access, revocation, role safety and pooled context reset.
- [x] A packaged [migration runner](../backend/src/easyquery/migrate.py) applies checksum-verified migrations atomically under an advisory lock; integration tests cover rollback, idempotency and history changes.
- [x] Authenticated API routes use active membership checks; tenant-owned connections, jobs and result snapshots are isolated and connection-grant revocation is tested.
- [x] Add an idempotent database bootstrap command that creates least-privilege API, worker, queue, provisioner, migration and result-maintenance roles, runs migrations as the restricted migration role, then applies the packaged grants.
- [x] Restrict the provisioner to a security-definer member-bootstrap function instead of direct table access; tests verify the role can provision through the function without RLS bypass.
- [ ] Add model-settings authorization when AI configuration is introduced and complete deployment wiring. Integration tests verify role flags, effective grants, restricted migration ownership, and an API-role login.

### M1-03 — Connection profiles and secrets · In progress

- [x] [Encryption primitives](../backend/src/easyquery/secrets.py) and [tests](../backend/tests/test_secrets.py) cover context binding, tampering and wrong keys.
- [x] Tenant-authorized connection profile APIs store credentials using context-bound envelope encryption; responses never return secrets, and offline key rotation is implemented.
- [x] Add Google Cloud KMS wrapping for per-secret data keys using ADC, authenticated context, and a bounded RPC timeout; unit tests verify the actual secret is never sent to KMS.
- [x] Document CryptoKey IAM, workload identity, configuration, local ADC and key-version retention in the [deployment guide](./deployment/local-and-self-hosted.md#google-cloud-kms-key-wrapping).
- [x] Map KMS API failures to explicit connection-secret or result-encryption job errors; worker integration tests verify both paths fail the job clearly without publishing results or terminating the worker.
- [ ] Configure local ADC and a disposable CryptoKey, then run live integration, rotation and recovery tests. ADC and a KMS key mapping are not currently configured in this workspace.

### M1-04 — Network and quota controls · In progress

- [x] Adapted ODN's [destination approval](../backend/src/easyquery/egress.py) and [tests](../backend/tests/test_egress.py).
- [x] PostgreSQL profile creation checks approved DNS endpoints/CIDRs. Query submission enforces idempotency, active-job and per-user request quotas; result snapshots enforce per-tenant storage quota.
- [x] Enforce destination approval, DNS pinning, TLS hostname verification, read-only transactions, statement timeouts and bounded streaming in PostgreSQL execution; PostgreSQL worker integration tests exercise query execution and result publication.
- [x] Add responsive cancellation, statement-timeout classification, expired-execution-lease reconciliation and active lease renewal. PostgreSQL integration tests verify no result publication and active-job quota release after cancellation/timeout, that uncertain expired work is not resubmitted, and that active jobs renew both fenced lease records.
- [x] Add per-job BigQuery scan caps, an operator-set lower tenant cap, dry runs and explicit confirmation for table queries. Dollar budgets and additional crash/recovery tests remain open.

### M1-05 — SQL policy · In progress

- [x] [ODN's policy](../backend/src/easyquery/policy/sql_policy.py) and [adversarial tests](../backend/tests/policy/test_sql_policy.py) were adapted for the same behavior, including PostgreSQL and BigQuery cases.
- [x] Query submission applies the SQL policy and authorized connection object allowlists before queueing.
- [x] Revalidate SQL policy at execution time before PostgreSQL SQL is submitted; parser policy alone is not treated as a database security boundary.
- [x] Exercise BigQuery execution and policy integration using an authorized project and synthetic SQL; broader live policy and provider-race cases remain open.

### M1-06 — Jobs and workers · In progress

- [x] Idempotent query submission, durable PostgreSQL queue claims, per-tenant/user limits, status/cancel APIs, lease-generation fencing, and explicit uncertain-outcome handling are implemented.
- [x] Integrate the PostgreSQL adapter with lease-fenced submission, read-only streaming, explicit terminal errors and encrypted result publication. Isolated PostgreSQL tests verify live execution.
- [x] Propagate user cancellation and statement timeouts to active PostgreSQL work; renew active query/queue leases and reconcile expired execution leases as unknown without automatic resubmission. Integration tests verify terminal status, no result publication, active-slot release and synchronized lease renewal.
- [x] Add BigQuery execution with persistent provider job IDs, re-estimation, cancellation monitoring and explicit uncertain outcomes. An authorized status lookup can inspect the exact uncertain provider job without resubmission; result recovery and additional live crash/race tests remain open.

### M1-07 — Results and retention · In progress

- [x] Encrypted, bounded filesystem snapshots, single-snapshot-per-job metadata, tenant quota accounting, authorized result paging, PostgreSQL worker publication and a TTL cleanup command are implemented.
- [x] Add a Google Cloud Storage result adapter with encrypted snapshots, create-only uploads, generation-pinned reads and explicit backend errors; fake-client tests cover encryption/context binding, size limits, preconditions, missing objects and API failures.
- [ ] Validate the adapter against a live project, including bucket IAM, object lifecycle, backup and recovery.
- [x] Provision the restricted result-maintenance role and grants for TTL cleanup; bootstrap integration tests verify its role attributes and effective privileges.
- [x] Add CSV export of the captured snapshot, with current connection-grant checks on both paging and export.
- [ ] Add cleanup scheduling and test snapshot restore/backup behavior.
- [x] Unit and isolated PostgreSQL tests cover byte/row caps, encryption context, owner-only paging, lease loss, quota exhaustion and expiry cleanup.

**Review evidence (2026-12-09):** backend Ruff lint/format, source mypy and **212 tests** passed with isolated PostgreSQL. The database bootstrap and packaged grants/migrations were verified in a separate disposable PostgreSQL database and built wheel. Frontend lint/build passed in the Node 24 Compose image; hosted CI's backend, frontend and Compose jobs passed from a clean checkout. Neither M0 nor M1 is complete.

## M2 — PostgreSQL, BigQuery and IDE

Default: **Owner:** Unassigned; **issue/PR:** None yet. M2 depends on M1's relevant authorization, policy and execution components.

- **M2-01 — Connector contract** — Planned. Define typed catalog, schema, capability, estimation, execution, incremental fetch, cancellation and cleanup interfaces. **Done when:** connector conformance tests cover capability reporting, type fidelity, resource limits and cleanup.
- **M2-02 — PostgreSQL adapter** — Planned. Adapt authorized ODN logic where appropriate; replace its `fetchall()` path with bounded incremental fetching, read-only role/transactions, TLS and timeouts. **Done when:** isolated live PostgreSQL tests verify browsing, execution, caps, cancellation and cleanup without buffering the full result.
- **M2-03 — BigQuery adapter** — In progress. The local workspace and worker use an ODN-derived connector with dry runs, role and operator-set tenant byte caps, stable job IDs and typed paged results. A real synthetic workspace query processed and billed zero bytes under a verified one-megabyte provider cap; mocked integration tests cover changed and unknown estimates, authorization and cancellation races. An authorized status lookup was verified against a completed real job without resubmitting SQL; it does not restore results. A previous direct provider test verified over-cap rejection without billed bytes. Zero-byte table estimates are rejected as ambiguous; all table queries require confirmation and the displayed cap may exceed the estimate. Result recovery and live cancellation/reconfirmation remain open. **Done when:** live isolated BigQuery tests verify access, location, estimation, changed-estimate reconfirmation, billing cap, cancellation and typed results. Unknown estimates must not appear as zero.
- **M2-04 — Connection and explorer UI** — In progress. The experimental workspace can create PostgreSQL and BigQuery profiles, test metadata access, run queries, and lazily browse allowlisted schemas/datasets, tables and columns in bounded pages. Owners can replace credentials and delete unused profiles; deletion is blocked when any user's query history references a profile, and there is no history-deletion workflow yet. Local browser tests exercised the PostgreSQL sample and the authorized BigQuery dataset; mocked and PostgreSQL tests cover pagination, filtering and revoked access. Full profile lifecycle, additional edge cases and schema-backed completion remain open. **Done when:** authorized users can configure and browse both sources without loading the entire catalog or exposing credentials.
- **M2-05 — SQL editor and saved SQL** — In progress. The local workspace reuses ODN's CodeMirror editor and supports selected SQL or full-editor execution for both dialects, including keyboard execution. Private saved SQL supports search, version history and optimistic conflict detection. Completion uses the currently visible catalog page for table names or columns; complete schema indexing, fully qualified BigQuery paths and tabs remain open. **Done when:** keyboard-accessible edit/save/run workflows work for both dialects and a user can tell exactly what will run.
- **M2-06 — Results workspace** — Complete for the experimental local workspace's original criteria; ODN parity remains in progress. The local workbench provides fields, run details, current-page copy, whole-snapshot sorting, snapshot profiling and count/sum bar, line and area charts. Its user-started catalog index is browser-local, bounded and discarded on close, not ODN's durable shared index. Preparing source-profile SQL requires a separate explicit execution and may scan the full table. Charts and profiling operate on captured results unless source-profile SQL is explicitly run. Elapsed time includes queuing and result publication and stops at terminal or unknown status; it is not database execution time. Full chart artifacts, sharing, durable indexing and richer profiling remain open. This does not complete M2 or its production dependencies.

## M3 — AI-assisted IDE

Default: **Owner:** Unassigned; **issue/PR:** None yet. M3 depends on M1-01 through M1-04 and M2-04 through M2-05.

- **M3-01 — Provider configuration** — In progress. Standalone opt-in chat supports Gemini, OpenAI and Anthropic with ephemeral keys. An experimental, default-off ODN integration shares its encrypted user settings and routed model service in both directions; real PostgreSQL tests cover the settings store and user/tenant isolation, and model calls are mocked. Integrated deployment, live provider verification and production egress review remain open; standalone AI budgets and organization defaults are not implemented. **Done when:** each advertised integration is verified, secrets are scoped and protected, budgets are enforced, AI can be disabled, and user-provider failures never silently switch providers.
- **M3-02 — Context and model safety** — Planned. Send only user-approved SQL/instructions and selected authorized metadata; disclose provider/model and handle untrusted context. **Done when:** captured model requests and logs contain no source credentials or result rows, and tenant-isolation and prompt-injection tests pass.
- **M3-03 — Chat-to-editor** — Planned. Let users ask questions and open proposed SQL in the editor without execution. **Done when:** provider errors are visible and tests prove chat/proposal alone cannot execute SQL.
- **M3-04 — Inline SQL proposals** — Planned. Adapt the ODN diff interaction, with accept/reject, stale-proposal handling and one-step undo. **Done when:** browser tests prove acceptance changes only the intended editor content and does not run SQL.

## M4 — v1 release and operations

Default: **Owner:** Unassigned; **issue/PR:** None yet. M4 depends on completion of M0–M3.

- **M4-01 — Managed multi-user deployment** — Planned. The owner requested an initial deployment on the existing ODN server; verify its hosting environment and relationship to the earlier Google Cloud target. Validate and document the runtime, metadata database, object storage, OIDC, KMS, data-processing and residency configuration. **Done when:** a deployment passes cross-tenant, quota, recovery, monitoring and operational-readiness tests.
  - [x] Implement the ODN-authorized cross-host flow with independently provisioned IDE membership, separate sessions, browser binding and current ODN access checks. Local browser tests used synthetic Google OIDC and password identities.
  - [x] Deploy the isolated preview and ODN Caddy route with HTTPS and access control. The route and ODN integration are committed locally; the commits have not been pushed.
  - [ ] Verify real sign-in for each supported account type and complete rollback and operations validation. DNS, TLS, unauthorized denial, Google sign-in, IDE-only logout and continued ODN health were checked; live password-account and revocation tests remain.
- **M4-02 — Local and self-hosted documentation** — Planned. Replace the current planning checklist with tested installation commands, version requirements, configuration, OIDC bootstrap, secrets, upgrades, backup/restore and troubleshooting. **Done when:** clean-machine local and self-hosted smoke tests follow the published guides successfully.
- **M4-03 — Reliability and accessibility** — Planned. Test keyboard navigation, responsive layouts, worker interruption, revocation, provider failure, cleanup, backups and restoration. **Done when:** failures and limitations are tracked, release-blocking issues are resolved, and evidence is linked.
- **M4-04 — Release and community readiness** — Planned. Publish versioned release artifacts, supported-provider matrix, known limitations and security/reporting instructions. **Done when:** every gate below has evidence and the maintainers approve the release.

### v1 release gates

- [ ] M0–M3 acceptance conditions are complete, including documented rights and provenance for extracted code.
- [ ] PostgreSQL **and** BigQuery pass connector conformance and real isolated-source integration tests; BigQuery scan estimates, confirmation and billing cap are verified.
- [ ] Cross-tenant and cross-user tests cover connections, credentials, jobs, results, exports and saved SQL, including revocation and worker execution. OIDC and production deployment have no development bypass.
- [ ] Query lifecycle tests cover bounded incremental fetch, time/row/byte caps, cancellation races, lease loss and unknown outcomes. No uncertain query is automatically resubmitted.
- [ ] AI-off use works; provider configuration and failure paths are verified; chat/proposal/accept never execute SQL; no credentials or result rows are sent to the model.
- [ ] Local and self-hosted installation, upgrades and recovery are documented and tested; managed deployment has monitoring, quotas, backup/restore and private security reporting.
- [ ] Performance is measured on a documented reference environment against the [architecture targets](./arch/easyquery-ide-architecture.md#9-delivery-plan-and-release-gates); results and any release-blocking deviations are recorded.

## M5 — Next release: controlled writes

Default: **Owner:** Unassigned; **issue/PR:** None yet. Targeted after v1; scope and timing remain subject to design and prioritization.

- **M5-01 — Write security and UX design** — Planned. Define write permissions, credentials, explicit confirmations, SQL statement classes, transaction boundaries, audit, concurrency and failure/recovery behavior. **Done when:** maintainers approve a reviewed design and threat model for both PostgreSQL and BigQuery, with explicit differences and unsupported operations.
- **M5-02 — Implement controlled writes** — Planned; depends on M5-01. Add independently permissioned write workflows without weakening read-only defaults. **Done when:** approved design and integration tests verify authorization, confirmation, transaction semantics, audit and preservation of read-only deployments.

## Improvement backlog

These are candidates, not v1 commitments. Create issues and add acceptance criteria before scheduling. Each starts **Planned**, **Unassigned**, with **no issue yet**.

| ID | Improvement | Trigger / next step |
| --- | --- | --- |
| IMP-01 | Additional database connectors | Prioritize using user demand; require the connector conformance suite and real-provider tests. |
| IMP-02 | Collaboration and sharing | Design tenant-scoped sharing, permissions and revocation before exposing saved SQL or results. |
| IMP-03 | Performance and resource efficiency | Measure against architecture targets; prioritize bottlenecks using reproducible workloads. |
| IMP-04 | Richer analytics and visualization | Validate demand for charts or other result views without compromising core IDE performance. |
| IMP-05 | Deployment resilience and scale | Measure production needs; improve worker isolation, availability and recovery with tested operational limits. |
| IMP-06 | Contributor experience | Improve onboarding, documentation and first-issue support based on contributor feedback. |

## Progress log

| Date | What changed | Evidence / remaining work |
| --- | --- | --- |
| 2026-12-09 | Defined product direction and initial architecture; documented deployment and governance recommendations. | [Architecture](./arch/easyquery-ide-architecture.md), [deployment checklist](./deployment/local-and-self-hosted.md), [governance recommendation](./open-source-governance.md). Application implementation, licensing approval and runnable deployment remain open. |
| 2026-12-09 | Created the living roadmap and initial release gates. | This document; all engineering tasks remain planned and unassigned. |
| 2026-12-09 | Started M0-04 with a development-only frontend, API, worker entry point and CI configuration. | [Development instructions](../README.md#early-development). Local backend lint, formatting, type-check and health test passed with Python 3.12; frontend lint/build passed with Node 26; both development servers responded on loopback. Clean-checkout, Node 24 and hosted CI validation remain pending. No ODN code had yet been extracted. |
| 2026-12-09 | Team confirmed ODN reuse; started M1 using ODN's OIDC verifier and SQL policy, plus initial tenant isolation and secret-encryption foundations. | [Provenance](./odn-provenance.md); 169 backend tests passed locally including isolated PostgreSQL RLS tests. No authenticated API, connection or query execution is implemented; M1 remains in progress. |
| 2026-12-09 | Reviewed M0 and M1 against the current worktree and recorded completed and remaining work for each item. | Local backend checks: 166 passed, 3 database tests skipped; frontend lint/build passed. Neither milestone is complete; hosted CI and clean-checkout validation remain pending. |
| 2026-12-09 | Added migration runner and ODN-derived destination approval; approved project governance and enabled private vulnerability reporting. | Backend: 179 tests passed with isolated PostgreSQL; see [provenance](./odn-provenance.md), [governance](./open-source-governance.md) and [security](../SECURITY.md). The egress guard is not integrated; rights review, published policies and complete platform workflows remain open. |
| 2026-12-09 | Added authenticated tenant APIs, encrypted connection-secret lifecycle, SQL-policy query submission, durable lease-fenced job foundations, encrypted result storage/paging/TTL cleanup, and revoked-membership job reconciliation. | Backend Ruff, formatting, mypy, and 193 tests passed with isolated PostgreSQL; frontend lint/build passed. The worker still has no database adapter; browser login, transport-level egress enforcement, deployment role wiring, and M0 gates remain open. |
| 2026-12-09 | Added browser OIDC login and logout, one-time PKCE state, nonce validation, secure server-side sessions, and a pinned-IP/TLS-verified PostgreSQL read-only worker with bounded snapshot publication. Added automated least-privilege role provisioning, restricted-role migrations, packaged grants and migration-test updates. | Backend Ruff and format checks, source mypy, lock verification, wheel resource checks, and 203 tests passed with the disposable PostgreSQL test database. Hosted CI, Node 24, production identity onboarding, cancellation/lease recovery, Compose, BigQuery and IDE remain open; neither M0 nor M1 is complete. |
| 2026-12-09 | Added active PostgreSQL cancellation and timeout classification, reconciled expired execution leases without resubmitting uncertain queries, and fixed result-quota enforcement to inspect the returned row. | Backend Ruff, formatting, source mypy, lock verification, and 206 tests passed with isolated PostgreSQL. Cancellation tests verify no snapshot publication and active-job quota release; expired-lease recovery is covered. Lease renewal, production identity onboarding, Compose, BigQuery, hosted CI, Node 24 and the IDE remain open; neither M0 nor M1 is complete. |
| 2026-12-09 | Added a local Compose development stack with isolated metadata/source databases, role bootstrap, private result volume, sample-source TLS and a frontend/API proxy. | `docker compose up --build` started all services; `/readyz` and the frontend proxy responded; the worker queried the sample source over verified TLS and its read-only role rejected DDL. Frontend lint/build passed in the Node 24 image. Clean-checkout/hosted CI, production identity, BigQuery, KMS/operations and a usable IDE remain open; neither M0 nor M1 is complete. |
| 2026-12-09 | Replaced the provisioner's ineffective direct RLS-protected table grants with a scoped security-definer member-provisioning function and documented the local OIDC/member bootstrap path. | The restricted `easyquery_provisioner` role can provision through the function but cannot insert into organization tables directly. Migration/role integration tests and all 206 backend tests pass; Compose's operator command provisioned a local member. Production identity configuration and session-expiry/revocation operations remain open. |
| 2026-12-09 | Added Apache-2.0 metadata to the Python distribution and recorded an initial dependency/asset license inventory. | The installed Python dependency set includes LGPL-3.0-only Psycopg and MPL-2.0 packages; the frontend lock reports Apache-2.0, BSD-3-Clause, ISC, MIT and MPL-2.0. No common image/font assets were found in `frontend/`. Required distribution notices and legal review remain open; the inventory is recorded in [governance](./open-source-governance.md). |
| 2026-12-09 | Added atomic, lease-generation-fenced renewal for active query and queue leases; the worker cancellation monitor renews while execution is active and stops work if renewal is lost. | The security-definer renewal function checks active membership and updates both lease records together; application-grant integration tests keep execution limited to the worker role. Backend lint, format, mypy, lock check, wheel build, Compose config and all **207 tests** passed; active-renewal and cancellation/timeout paths are integration-tested. Production identity/KMS, hosted CI, BigQuery, further crash/recovery tests and the usable IDE remain open. |
| 2026-12-09 | Added Google Cloud KMS envelope wrapping for per-secret data keys using ADC, plus provider configuration, operator guidance and explicit worker handling for KMS outages. | Fake-KMS unit tests verify AAD binding, key wrapping, data-key-only requests and explicit provider failures; PostgreSQL integration tests verify both connection-decryption and result-encryption failures are surfaced safely. Source mypy and all **212 backend tests** passed with PostgreSQL enabled. No live GCP project/workload identity test has been run; provider-specific identity onboarding, hosted CI, license notices, conduct-contact confirmation, further crash/recovery tests and the usable IDE remain open. |
| 2026-12-09 | Published the M0/M1 foundation and fixed a transient frontend startup reset exposed by the first hosted CI run. | The follow-up [hosted CI run](https://github.com/easyquery-ide/easyquery-ide.github.io/actions/runs/48429504137) passed backend tests, frontend lint/build and clean-checkout Compose startup/readiness/teardown; [GitHub Pages](https://github.com/easyquery-ide/easyquery-ide.github.io/actions/runs/48429503463) built and deployed successfully. M0-04 is complete; dependency notices, live KMS validation, production identity, deployment readiness, further recovery tests and a usable IDE remain open, so neither M0 nor M1 is complete. |
| 2026-12-09 | Project owner confirmed the conduct-report address is monitored, selected Google Cloud for managed hosting and confirmed local GCP validation can be configured without sharing credentials. The owner has now configured the `ide.easyquery.ai` A record for the intended host. | M0-02 contact verification is complete. DNS setup does not establish a deployed service; Google Cloud KMS, DNS resolution, TLS, routing, Cloud runtime/database/object-storage choices and production OIDC onboarding still need validation. |
| 2026-12-09 | Added a Google Cloud Storage adapter for encrypted result snapshots and wired API, worker and TTL cleanup to a shared result-store interface. | Fake-client tests passed. Full backend validation passed: 217 tests, Ruff, mypy and lock checks. The adapter has not been tested against a live Google Cloud project; bucket IAM, object lifecycle, backup/recovery, deployment wiring and M0/M1 release gates remain open. |
| 2026-12-09 | Added captured-result CSV export and rechecked connection access on snapshot reads. | Full backend suite passed with 217 tests against isolated PostgreSQL, plus Ruff and mypy; focused export tests cover empty and truncated results, duplicate columns, revocation, isolation, expiry and storage failure. Spreadsheet formula and precision warnings are documented; the results UI remains open. |
| 2026-12-09 | Owner requested a protected preview at `ide.easyquery.ai` on the existing ODN server, accessible to all existing ODN users through ODN's identity layer, including password accounts. | The original DNS address was corrected; DNS and SSH access to the ODN VM are verified. ODN's host-only session does not automatically authenticate the new subdomain; cross-host sign-in and authorization, routing, TLS and a safe preview are not deployed. The current frontend and Compose stack are development-only and must not be exposed as a production service. |
| 2026-12-09 | Implemented ODN handoff, separate IDE sessions and a restricted preview stack. | IDE backend tests passed against isolated PostgreSQL; synthetic password and OIDC browser sign-ins, membership/replay/revocation tests, Caddy validation and preview proxy checks passed locally. No live deployment, production identity or TLS verification has occurred. |
| 2026-12-10 | Deployed the restricted preview and coordinated ODN identity handoff on the existing VM, with a separately provisioned administrator and retained rollback images. | Public TLS, signed-out handoff to ODN, invalid-ticket rejection, the blocked API boundary and ODN health passed. The preview uses `no-referrer`; other ODN routes retain their previous policy. Real-account sign-in, logout, revocation, backups and M0–M2 acceptance remain open. |
| 2026-12-10 | Verified the authorized administrator's Google sign-in to the live preview and application-local logout. | The administrator confirmed the preview opened and ODN remained signed in after IDE logout. Live password-account sign-in and revocation, backups and M0–M2 acceptance remain open. |
| 2026-12-10 | Added an experimental local SQL workspace using ODN's editor and the existing PostgreSQL query and snapshot APIs. Fixed private permissions for new result volumes and explicit filesystem storage failures. | Browser tests cover selected SQL, idempotent retry, result paging and cancellation; an isolated Compose browser test ran a real read-only PostgreSQL query and downloaded its captured CSV. The public preview is unchanged; BigQuery, saved SQL, catalog browsing and the remaining M0–M2 gates are not complete. |
| 2026-12-10 | Added private saved SQL with search, retained versions and optimistic conflicts to the experimental local workspace. | 227 backend tests, frontend build/lint, eight mocked browser tests, and an isolated Compose browser test passed. The latter saved, reopened, edited, inspected versions and deleted a real query; integration tests cover isolation, revocation, conflicts and migration upgrades. The public preview is unchanged; BigQuery, catalog browsing and the remaining M0–M2 gates are not complete. |
| 2026-12-10 | Added BigQuery profile creation and an unconnected dry-run, capped-submit and paged-result primitive. | 233 backend tests, frontend build/lint and nine mocked browser tests passed; the isolated Compose browser test created a BigQuery profile without enabling execution. Live tests against the agreed US dataset verified dry-run, zero-scan typed synthetic results and over-cap rejection without billed bytes. This does not complete BigQuery execution or M0–M2. |
| 2026-12-10 | Connected BigQuery estimation, confirmation and capped worker execution to the experimental workspace. | A real synthetic browser-to-worker query processed and billed zero bytes. Backend lint, format, mypy and 245 tests passed; frontend build/lint and 11 mocked browser tests passed. Google documents hidden or underestimated scans, so table queries require confirmation and ambiguous zero-byte table estimates are rejected. Live cancellation, provider recovery, catalog, tenant-specific caps and M0–M2 release gates remain open; the protected preview was not changed. |
| 2026-12-10 | Added lazy, paginated PostgreSQL and BigQuery catalog browsing, a metadata connection test and a publication-time connection-access check. | Local browser tests browsed the PostgreSQL sample schema and a real BigQuery dataset, table and columns. Backend lint, format, mypy and 248 tests passed; frontend build/lint and 13 mocked browser tests passed. Focused tests cover pagination, allowlist filtering, post-request grant revocation and revocation immediately before result publication. The local API requires source TLS trust and BigQuery metadata permissions; profile management and the remaining M0–M2 gates remain open. |
| 2026-12-10 | Added an operator-set lower BigQuery tenant cap and exact provider-job status lookup for uncertain outcomes. | Backend lint, format, mypy and 249 tests, plus frontend build/lint and 14 mocked browser tests passed. Isolated Compose applied the migration and executed a real synthetic BigQuery query with the provider reporting a 1,000,000-byte cap and zero bytes billed; a separate authorized lookup returned the real job status without resubmission. Lookup does not recover results, and the remaining M0–M2 release gates are still open. |
| 2026-12-10 | Added owner-only credential replacement and unused-connection deletion, with a database guard against deleting another user's query history. | Frontend lint/build and 16 mocked browser tests passed. Integration tests verify a restricted-role upgrade preserves existing jobs, shared profiles hide management controls, and deletion is blocked across users. Used profiles cannot currently be deleted because job-history cleanup is not implemented. Live KMS and Cloud Storage tests remain deferred; the protected preview was not changed. |
| 2026-12-10 | Connected the SQL editor to the current catalog page for limited table and column completion. | Frontend lint/build and 18 mocked browser tests passed, including PostgreSQL and BigQuery column completion and invalidation on navigation or connection switch. Backend lint, format, mypy and 252 tests passed against isolated PostgreSQL. Completion is page-scoped, not a full catalog index. |
| 2026-12-10 | Added server-measured elapsed job time to the workspace. | Backend lint, format, mypy and 253 tests passed with isolated PostgreSQL; frontend lint/build and 18 mocked browser tests passed. Integration coverage verifies queue time, cancellation, idempotent replay and unknown outcomes. This measures the IDE job lifecycle, not provider execution duration. |
| 2026-12-10 | Expanded results-workspace browser coverage for failed jobs, large paged snapshots and CSV download without resubmission. | All 20 mocked workspace browser tests passed, including the existing empty, duplicate-column and precision cases. The earlier isolated Compose test downloaded a real PostgreSQL result; M2-06's local-workspace criteria are met, while the overall milestone remains open. |
| 2026-12-10 | Exercised real BigQuery cancellation races with synthetic, zero-scan queries under a one-megabyte cap. | Two IDE cancellation attempts returned an explicit unknown outcome; BigQuery reported both jobs completed successfully and billed zero bytes. A separate direct provider cancellation request was accepted but its job also completed successfully. Mocked active-cancellation coverage and all 250 backend tests pass, but these tests do not establish successful live provider cancellation. |
| 2026-12-10 | Enabled a restricted workspace preview on the ODN VM, with separate IDE membership, an approved PostgreSQL route and scheduled result cleanup. | A real password-account handoff, catalog browsing and two read-only browser queries succeeded; anonymous APIs were denied and ODN remained healthy. The prior metadata backup was restored and migration-tested in isolation. Provider TLS and metadata-network denial were checked, and an API DNS collision and cleanup-role privilege were fixed. Backend lint, format, mypy and 253 tests plus frontend lint/build and 20 browser tests passed. Live BigQuery on this deployment, cumulative billing controls, off-host recovery, revocation and the remaining M0–M2 gates are still open. |
