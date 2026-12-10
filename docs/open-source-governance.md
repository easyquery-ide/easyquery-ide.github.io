# Open-source governance

The project owner approved Apache-2.0 for EasyQuery IDE, identified OneMuse as
the copyright owner for the project's original work, and named
[@wankewen23](https://github.com/wankewen23) as the initial maintainer.
Existing upstream notices and third-party license terms still apply.

- [Project license](../LICENSE) and [ODN extraction provenance](./odn-provenance.md)
- [Contribution and release process](../CONTRIBUTING.md)
- [Code of conduct](../CODE_OF_CONDUCT.md)
- [Private vulnerability reporting](../SECURITY.md)

The maintainer reviews changes, protects users and infrastructure, and makes
release decisions. Significant architecture and security decisions should be
discussed publicly unless disclosure would put users at risk. The project owner
may add or remove maintainers; document changes here.

Before distributing copied material, record its source, revision, license,
notices and modifications in the provenance record. Independently review
third-party dependencies and assets. Never include secrets, private data,
customer SQL, internal endpoints or unauthorized assets.

## Initial dependency and asset inventory

The 2026-12-09 inventory checked the pinned frontend `package-lock.json`, the
backend's installed versions from `uv.lock`, and common image/font asset
extensions under `frontend/`. The frontend lock reports Apache-2.0,
BSD-3-Clause, ISC, MIT and MPL-2.0 packages. Python package metadata reports
Apache-2.0, BSD, MIT/MIT-0, MPL-2.0, PSF-2.0 and LGPL-3.0-only packages; in
particular, the Psycopg packages are LGPL-3.0-only, and the Google Cloud KMS
SDK and its dependencies report Apache/BSD licenses. The Python lock does not
record license expressions, so this backend inventory must be regenerated
from the installed lockfile environment when versions change. No matching
image/font assets were found in the frontend. The project owner approved
distribution of the inventoried dependencies on 2026-12-09; required license
texts and notices still need to accompany redistributed dependency artifacts.

This is an inventory, not a complete notice bundle. Retain the LGPL/MPL
obligations and the licenses/notices shipped by dependency distributions,
including container images and platform assets. Keep this review current with
dependency updates.

On 2026-12-10, the SQL formatter extraction added `sql-formatter` 15.10.0
(MIT) and eight locked transitive packages with MIT, BSD-3-Clause, Python-2.0
and CC0-1.0 license expressions. The project owner approved these additions.
Frontend builds generate `third-party-notices.txt` from installed production
dependencies, including the license and notice files shipped by each package.
Other distributed artifacts, including backend dependencies and container
images, still require their applicable notices.

This document is not legal advice.
