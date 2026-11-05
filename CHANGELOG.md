# 📦 Changelog

    Versioning is managed via Git tags (e.g., v1.2.3) and associated GitLab Releases. This changelog reflects updates introduced in each tagged release.

## Unreleased

### Fixes
- Reselect cookies when an authenticated replay migrates to a new instance;
  never forward an old-origin Cookie header to the new origin.
- Keep the JWT native dependency stack optional in Poetry's no-re-resolve
  main-only installation plans; test setup explicitly enables the JWT extra.
- Preserve sanitized seed-deployment diagnostics when scratch cleanup also fails.
- Correct Tooling record URLs to include `/tooling/sobjects`.
- Do not retry POST after ambiguous read/write/protocol failures by default.
- Restrict Salesforce bearer tokens to the session instance's HTTPS origin,
  with explicit opt-in for trusted alternate resource origins.
- **Compatibility/security:** HTTP localhost/loopback resource mocks are also
  rejected; use an in-memory HTTPS-URL transport or a trusted HTTPS mock.
- Avoid a native lxml crash when updating default-namespaced Metadata records;
  preserve inherited QName-only namespace aliases and nested prefix shadowing
  throughout read/copy/update.
- Honor TLS context/verification, certificates, connection limits, environment
  trust and HTTP protocol options on both default retry transports. Explicit
  custom transports retain ownership of their configuration and lifecycle.
- Request uncompressed Metadata SOAP responses and reject encoded responses
  before consuming unread streams; check raw chunks before buffering them.
- Retarget permitted expired-session replays only from the previous authenticated
  instance's exact origin when refresh changes the HTTPS instance; preserve
  path/query, alternate origins, origin fencing and `NO_REPLAY` behavior.
- Correct the indentation of the multiple-connections documentation example.

### Features
- Explicit sync/async `refresh_session()` recovery without resubmitting failed
  no-replay operations; document prepared-request invalidation on instance changes.
- Opt-in Salesforce CLI scratch-org acceptance tests for sync/async Custom
  Metadata read/copy/update, missing records and Tooling fetch/delete, with
  explicit target identity checks and automatic scratch-org cleanup.
- Per-request replay policy, including `NO_REPLAY` for transport retries,
  expired-session replay, and redirects, in sync and async clients.
- REST Metadata deployment submission applies `NO_REPLAY` automatically, while
  still permitting initial login. Expired sessions do not silently resubmit ZIPs.
- Metadata SOAP read/update resources with XML-preserving records, structured
  results/faults, bounded safe parsing, and non-replaying requests.
- Optional `jwt` extra with encrypted PEM/OpenSSH RSA key loading and passphrase
  support, including RSA-4096 and loaded key objects.
- Expanded sync/async HTTPX configuration and authentication/security guides,
  with explicit custom-transport/proxy and response-memory limitations.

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
