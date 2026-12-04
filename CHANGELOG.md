# 📦 Changelog

    Versioning is managed via Git tags (e.g., v1.2.3) and associated GitHub Releases. This changelog reflects updates introduced in each tagged release.

## Unreleased

### Features
- Support Salesforce OAuth authorization-code login with PKCE, including sync and
  async token exchange.

## [v0.7.0] - 2026-11-05

### Fixes
- Honor `strict_fields=True` on Metadata models at direct construction, typed
  parsing, nested hydration, and raw-to-model conversion.
- Preserve reserved provider keys such as `self` and `_connection` as unknown
  response data without colliding with constructor arguments or overriding clients.
- Require a usable validation deployment ID before quick deployment, even for
  URL-only handles; retain URL-only status/cancellation and `NO_REPLAY` submissions.
- Implement documented implicit async SOQL iteration with shared, provider-linked
  pagination instead of guessed offsets, preserving hydrated records across copies.
- Repair multi-page sync/async Bulk Query iteration and independent iterator
  cursors; use Python's synchronous `__aiter__` protocol on result pages and reuse
  cached CSV rows when iterating again.
- Keep caller-owned async clients open and reusable in `fetch_list_async()`.
- Accept documented multipicklist list/string defaults, validating selections and
  giving each record its own hydrated mutable value.
- Correct executable documentation/examples, retain the root `cli_login` import
  and `SalesforceApiError` compatibility name, and add offline example checks.
- Preserve automatic field validation and recursive hydration on model-based
  Metadata APIs and nested model lists, while retaining undeclared response data.
- Offer explicit raw JSON access with `typed=False` (or per-field
  `typed_items=False`), preserving native dictionary syntax, heterogeneous arrays,
  reserved key names, and missing/null distinctions without weakening model defaults.
- Use documented `FinalizingDeployFailed` spelling and open response-side status
  strings instead of rejecting future statuses with a closed enum.
- Reject populated SObject blobs in snapshots without reading them, and keep
  captured unknown-field values synchronized after attribute reassignment.
- Centralize revision-guarded session installation across initial login,
  automatic refresh and explicit renewal; update routing atomically and notify
  user callbacks outside the state lock.
- Refuse verified renewal to a different known org/user and update cached
  userinfo only from the current session revision.
- Apply no-replay policy to validated REST quick deployment as well as deploy.
- Preserve null and updated multipicklist selections in field formatting.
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
- Explicit recursive `serialize_snapshot()` for private audit/storage, retaining
  readonly/unknown fields without adding them to API write serialization.
- Metadata model future-field retention, newer deployment statuses, Flow
  coverage fields and strict completion booleans.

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

### Compatibility
- Strict Metadata subclasses now raise `KeyError` for undeclared response fields
  as advertised. Non-strict defaults retain those fields; explicit raw mode does
  not validate until conversion to a model is requested.
- Quick deployment now rejects missing/malformed IDs locally with `ValueError`
  instead of submitting a null/invalid `validatedDeployRequestId` to Salesforce.
- `ResultPage.__aiter__()` now returns an async iterator directly, as required by
  Python 3.11+. Use `async for row in page`, not `await page.__aiter__()`.
- Query pages are fetched lazily using the actual provider locator. Early breaks
  do not schedule unbounded or guessed-offset background requests.
- REST `metadata.deploy()` and model `from_json()` methods default to hydrated
  models, including nested non-SObject model lists. Use `typed=False` explicitly
  for non-coercing raw responses; raw object responses can use `.as_model()` later.
- Model lists reject malformed declared members during deserialization. Use
  `RawField` or `typed_items=False` for deliberately untyped list data, not to
  bypass required validation in the normal model-based path.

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
