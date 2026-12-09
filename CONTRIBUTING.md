# Contributing

Discuss substantial features and security-sensitive design changes in an issue
before implementation. Do not report vulnerabilities in public issues; see
[SECURITY.md](SECURITY.md).

For a pull request:

1. Describe the problem, approach and relevant issue; keep changes focused.
2. Follow the [architecture](docs/arch/easyquery-ide-architecture.md) and
   [roadmap](docs/easyquery-ide-roadmap.md). Reuse ODN work as appropriate and
   record copied or adapted material in [provenance](docs/odn-provenance.md).
3. Run the relevant checks in the [README](README.md) and describe the results
   and any untested behavior. Update documentation and the roadmap as needed.
4. Confirm you have the right to submit your contribution under the
   [Apache-2.0 license](LICENSE); identify third-party material and its license.
   Never submit credentials, customer data or private material.
5. A maintainer reviews the change and relevant CI must pass before merge.

Be respectful and follow the [code of conduct](CODE_OF_CONDUCT.md).

## Releases

The maintainer reviews milestone and release gates, test evidence, security
reporting, provenance, documentation and known limitations before approving a
version. Publish versioned artifacts and release notes only after their build
and installation have been verified. No release is currently production-ready.
