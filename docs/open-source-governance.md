# Open-source license and governance

Status: **recommendation; not yet adopted** | 2026-12-09

## Recommendation

Use the **Apache License 2.0** for EasyQuery IDE, subject to approval by the actual copyright owner and verification of rights in extracted ODN code. It is a widely used permissive license with an explicit patent grant and a natural fit for ODN's existing Apache-2.0 license. Do not assume that choosing it resolves the ownership of all source files or third-party assets.

The examples requested illustrate two valid approaches:

- [Evidence's repository license](https://github.com/evidence-dev/evidence/blob/main/LICENSE) is MIT; its [contribution guide](https://github.com/evidence-dev/evidence/blob/main/CONTRIBUTING.md) uses issues and pull requests with testing information.
- [Apache Airflow's repository license](https://github.com/apache/airflow/blob/main/LICENSE) is Apache-2.0; its [contribution entry point](https://github.com/apache/airflow/blob/main/CONTRIBUTING.rst) links to a contributor guide.

These are references, not claims that EasyQuery is an Apache Software Foundation project or should copy Airflow's organization, trademark policy, or contributor agreements. MIT is also permissive; Apache-2.0 is recommended here because the intended extraction already starts from an Apache-2.0 source and the project wants explicit patent terms.

## Before publishing extracted code

1. Identify and record the legal copyright owner, repository stewards, and authority to publish. Verify ODN's actual authorship and any employer/client agreements; seek legal review where necessary.
2. Add the complete Apache-2.0 `LICENSE` and appropriate copyright notices **after owner approval**. Preserve upstream license and copyright notices, mark modified files, and carry forward applicable `NOTICE` attribution where required. Apache-2.0 does not require inventing a NOTICE when there is none.
3. Keep a provenance record for each copied or adapted component: upstream repository and commit, source path, copyright/attribution, license, local destination and substantive changes. Review licenses and distribution requirements for dependencies, fonts, icons, images and documentation separately.
4. Scan proposed commits and release artifacts for secrets and private information. Never copy ODN environment files, private keys, service-account credentials, customer SQL/data, internal endpoints or branded assets without authorization.
5. Establish a private vulnerability-reporting contact and disclosure process before publication. Do not instruct reporters to post exploitable vulnerabilities in public issues.

## Lightweight contributor process

- Accept issues and pull requests with a clear problem statement, scope, test evidence and links to related decisions. Require review from a maintainer and passing relevant CI before merge.
- Publish `CONTRIBUTING.md`, a code of conduct, `SECURITY.md`, maintainer/decision-making rules, and a release process. The initial maintainers and how they are selected must be named by the project owner, not inferred from examples.
- Prefer a Developer Certificate of Origin (DCO) sign-off for contributions as a lightweight recommendation, subject to owner/legal approval; publish exact sign-off instructions. Do not assert that a CLA or copyright assignment is already required or waived.
- Require contributors to have rights to submit their work under the project license, disclose copied material and dependency licenses, and avoid submitting credentials or customer data. Document how changes to architecture and database/AI security are reviewed.
- Use a transparent issue tracker and public roadmap. Keep security reports and sensitive customer information private. Establish a policy for dependency updates and reproducible release artifacts.

## Initial artifacts to create after approval

`LICENSE`, any required `NOTICE`, `CONTRIBUTING.md`, `CODE_OF_CONDUCT.md`, `SECURITY.md`, a maintainer list, and a source-provenance record. This document is a project recommendation, not legal advice or proof that these artifacts already exist.
