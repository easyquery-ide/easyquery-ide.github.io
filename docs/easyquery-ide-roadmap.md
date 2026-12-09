# EasyQuery IDE development roadmap

- **Last reviewed:** 2026-12-09
- **Current stage:** planning; implementation has not started
- **Next release:** v1, multi-user, read-only SQL IDE with PostgreSQL and BigQuery

This is the living development plan for EasyQuery IDE. The [architecture](./arch/easyquery-ide-architecture.md) describes the design and security boundaries; this document tracks delivery. See also the [deployment guide](./deployment/local-and-self-hosted.md) and [open-source governance recommendation](./open-source-governance.md).

## How to maintain this roadmap

- Every item has a stable ID. Keep the ID when the status or description changes; split large items into smaller issues and link them from the item.
- Use **Planned**, **In progress**, **Blocked**, or **Done**. A task is Done only when its acceptance condition is met and linked evidence (PR, commit, test, or document) is recorded. Do not equate an ODN feature, a design, or a merged skeleton with a working EasyQuery feature.
- With each relevant change, update its status, owner, issue/PR link, blockers and evidence in the same PR when practical. If tracking changes separately, link the follow-up issue. Use `Unassigned` and `None yet` until real assignments and links exist.
- Add material completion, scope and release decisions to the progress log with a date. Keep past entries; correct mistakes with a new entry. Update the review date when the roadmap is reviewed.
- Items may run in parallel when their prerequisites permit. Check the release gates before labeling a release ready. A skipped or unavailable test is a recorded limitation, not a pass.
- This file tracks public project work; do not include credentials, customer data or sensitive vulnerability details. Report security issues privately using the project's eventual security process.

## Current snapshot

| Area | Status | Evidence / next action |
| --- | --- | --- |
| Product and architecture | Done for initial planning | [Architecture](./arch/easyquery-ide-architecture.md) documents the proposed design and agreed product direction. |
| Local and self-hosted guidance | Done for initial planning; implementation guide planned | [Deployment checklist](./deployment/local-and-self-hosted.md) explicitly contains no runnable installation commands yet. |
| Open-source governance | Recommendation documented; adoption planned | [Governance recommendation](./open-source-governance.md); owner approval and rights checks remain open. |
| Application, connectors, authentication and AI | Not implemented | Complete the v1 milestones below; no EasyQuery feature or test has been released yet. |
| Owners, issues and release date | Not assigned | Establish maintainers and create issues; no dates or estimates are committed. |

**Agreed scope:** v1 is read-only, supports both PostgreSQL and BigQuery, and includes multi-user/tenant isolation, managed and self-hosted deployment, and optional ODN-style AI. Controlled writes and transactions are targeted for the next release and require their own security design.

## Milestones and dependencies

| Milestone | Outcome | Prerequisites | Status |
| --- | --- | --- | --- |
| M0: Open-source foundation | Rights, contribution process and reproducible application skeleton | None | Planned |
| M1: Multi-user platform | Identity, tenancy, credentials and safe query job infrastructure | M0 skeleton; rights approval before extracting ODN code | Planned |
| M2: Read-only IDE | Both connectors, editor, explorer and result lifecycle | M1 security and job foundations | Planned |
| M3: AI-assisted work | Configurable providers, chat and inline SQL proposals | M1 security; M2 editor and authorized metadata | Planned |
| M4: v1 release | Verified managed and self-hosted multi-user deployment | M0–M3 and all v1 release gates | Planned |
| M5: Next release | Safely designed controlled writes and transactions | v1 release and separate write-security design | Planned |

These are delivery dependencies, not calendar commitments. Development of independent components can overlap, but nothing is release-ready before its prerequisites and acceptance checks pass.

## M0 — Open-source foundation

Default for all unclaimed items: **Owner:** Unassigned; **issue/PR:** None yet.

- **M0-01 — Rights and licensing** — Planned. Identify the copyright owner and verify authority to publish and extract ODN code; approve the recommended Apache-2.0 license or document another approved choice. **Done when:** approvals and applicable rights are recorded and the approved `LICENSE` and notices are present.
- **M0-02 — Community and security process** — Planned. Establish maintainers, contribution/review rules, code of conduct, release process and private vulnerability reporting. **Done when:** contributors can find the published policies and a working private reporting contact.
- **M0-03 — Extraction provenance** — Planned. Create a record of source repository, commit, paths, licenses, notices and modifications for each adopted component; review third-party assets and dependencies. **Done when:** the process is in place and all copied code has documented provenance. No ODN code is copied before rights approval.
- **M0-04 — Project skeleton and quality checks** — Planned. Create frontend and backend skeletons, a worker entry point, formatting/type-check/test commands, and CI using approved project infrastructure. **Done when:** a clean checkout runs documented checks without ODN or production credentials.
- **M0-05 — Local topology** — Planned. Provide Compose services for the application, worker, metadata database, private result store and isolated sample PostgreSQL source. **Done when:** a clean-machine smoke test starts and stops the stack with documented commands, separate metadata/source databases and no checked-in secrets.

## M1 — Multi-user platform and query foundations

Default: **Owner:** Unassigned; **issue/PR:** None yet. M1 can begin after M0-04; ODN extraction additionally requires M0-01 and M0-03.

- **M1-01 — Identity and organizations** — Planned. Implement OIDC login, secure sessions, organization membership, admin/member roles and a production-safe bootstrap. **Done when:** invalid sessions and unauthorized organization switches are rejected; the development bypass cannot run in production.
- **M1-02 — Tenant and resource authorization** — Planned. Protect connections, grants, jobs, results, saved SQL and model settings; enforce PostgreSQL RLS with a restricted role. **Done when:** cross-tenant/cross-user tests, connection-grant revocation and pooled-connection context-reset tests pass.
- **M1-03 — Connection profiles and secrets** — Planned. Implement scoped profiles, write-only user-entered credentials with envelope encryption, secret-manager references and workload identity. **Done when:** isolation, rotation, deletion, missing-key and redaction tests pass; plaintext and ciphertext are never returned by public APIs.
- **M1-04 — Network and quota controls** — Planned. Restrict approved database/model destinations, DNS and redirects; apply user/tenant request, concurrency, storage and execution limits. **Done when:** blocked destinations and over-quota requests fail safely, with allowed private databases still reachable.
- **M1-05 — SQL policy** — Planned. Implement dialect-aware, fail-closed, single-statement read-only validation and authorized object scope; use least-privilege source identities as a separate control. **Done when:** representative write, multi-statement, parser-failure and side-effect tests are rejected and read-only queries pass for both supported dialects.
- **M1-06 — Jobs and workers** — Planned. Implement idempotent submission, bounded workers, tenant-scoped claims, lease fencing, cancellation routing and durable pre-submission state. **Done when:** duplicate submissions, lease loss, cancellation/completion races and uncertain database outcomes are tested without automatically rerunning an uncertain query.
- **M1-07 — Results and retention** — Planned. Persist encrypted, bounded snapshots with typed columns, authorized paging/export, quotas and TTL cleanup. **Done when:** paging and export use the same snapshot, limits and truncation are visible, and unauthorized access and cleanup failures are tested.

## M2 — PostgreSQL, BigQuery and IDE

Default: **Owner:** Unassigned; **issue/PR:** None yet. M2 depends on M1's relevant authorization, policy and execution components.

- **M2-01 — Connector contract** — Planned. Define typed catalog, schema, capability, estimation, execution, incremental fetch, cancellation and cleanup interfaces. **Done when:** connector conformance tests cover capability reporting, type fidelity, resource limits and cleanup.
- **M2-02 — PostgreSQL adapter** — Planned. Adapt authorized ODN logic where appropriate; replace its `fetchall()` path with bounded incremental fetching, read-only role/transactions, TLS and timeouts. **Done when:** isolated live PostgreSQL tests verify browsing, execution, caps, cancellation and cleanup without buffering the full result.
- **M2-03 — BigQuery adapter** — Planned. Support scoped credentials, project, billing project and location; dry-run, confirmation and `maximum_bytes_billed`; preserve exact provider job IDs. **Done when:** live isolated BigQuery tests verify access, location, estimation, changed-estimate reconfirmation, billing cap, cancellation and typed results. Unknown estimates must not appear as zero.
- **M2-04 — Connection and explorer UI** — Planned. Build connection management/testing and a lazy, paginated catalog tree with schema/column details. **Done when:** authorized users can configure and browse both sources without loading the entire catalog or exposing credentials.
- **M2-05 — SQL editor and saved SQL** — Planned. Build tabs, dialect highlighting/completion, selected-statement run, dirty state and private saved SQL. **Done when:** keyboard-accessible edit/save/run workflows work for both dialects and a user can tell exactly what will run.
- **M2-06 — Results workspace** — Planned. Display typed result pages, errors, status, duration, cancellation, truncation and captured-result CSV export. **Done when:** browser tests cover empty/error/large results, duplicate columns, precision-sensitive types and export without query re-execution.

## M3 — AI-assisted IDE

Default: **Owner:** Unassigned; **issue/PR:** None yet. M3 depends on M1-01 through M1-04 and M2-04 through M2-05.

- **M3-01 — Provider configuration** — Planned. Implement ODN-style user model selection and organization defaults: Gemini, OpenAI, Anthropic, OpenAI-compatible endpoints and GitHub Copilot, subject to provider terms and verification. **Done when:** each advertised integration is verified, secrets are scoped and protected, budgets are enforced, AI can be disabled, and user-provider failures never silently switch providers.
- **M3-02 — Context and model safety** — Planned. Send only user-approved SQL/instructions and selected authorized metadata; disclose provider/model and handle untrusted context. **Done when:** captured model requests and logs contain no source credentials or result rows, and tenant-isolation and prompt-injection tests pass.
- **M3-03 — Chat-to-editor** — Planned. Let users ask questions and open proposed SQL in the editor without execution. **Done when:** provider errors are visible and tests prove chat/proposal alone cannot execute SQL.
- **M3-04 — Inline SQL proposals** — Planned. Adapt the ODN diff interaction, with accept/reject, stale-proposal handling and one-step undo. **Done when:** browser tests prove acceptance changes only the intended editor content and does not run SQL.

## M4 — v1 release and operations

Default: **Owner:** Unassigned; **issue/PR:** None yet. M4 depends on completion of M0–M3.

- **M4-01 — Managed multi-user deployment** — Planned. Select and document the operator, hosting platform, OIDC, KMS, object storage, data-processing and residency requirements. **Done when:** a deployment passes cross-tenant, quota, recovery, monitoring and operational-readiness tests.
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
