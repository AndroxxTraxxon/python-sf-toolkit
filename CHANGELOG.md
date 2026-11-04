# 📦 Changelog

    Versioning is managed via Git tags (e.g., v1.2.3) and associated GitLab Releases. This changelog reflects updates introduced in each tagged release.

## Unreleased

### Fixes
- Correct Tooling record URLs to include `/tooling/sobjects`.
- Do not retry POST after ambiguous read/write/protocol failures by default.
- Restrict Salesforce bearer tokens to the session instance's HTTPS origin,
  with explicit opt-in for trusted alternate resource origins.

### Features
- Per-request replay policy, including `NO_REPLAY` for transport retries,
  expired-session replay, and redirects, in sync and async clients.
- Metadata SOAP read/update resources with XML-preserving records, structured
  results/faults, bounded safe parsing, and non-replaying requests.
- Optional `jwt` extra with encrypted PEM/OpenSSH RSA key loading and passphrase
  support, including RSA-4096 and loaded key objects.
- Async HTTPX configuration parity and expanded authentication/security guides.

## [v0.2.3] - 2025-04-28
### 🐛 Fixes
  - Fixed issue with SObject subclasses modifying the internal _field spec for their parents' types


## [v0.2.0] - 2025-04-25
### 🚀 Features
  - Implemented SObject Queries
  - Implemented SObject tooling API switching


## [v0.1.2] - 2025-04-23
### 🚀 Features
  - Poetry build process integrated with git to automate build versions from git tags.

📝 Docs
  - Release versions need to follow the semver format: `v1.2.3`. The `v` is required.
