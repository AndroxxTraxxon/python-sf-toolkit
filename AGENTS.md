# Agent guidance

## Purpose and scope

Salesforce Toolkit is a Python interface for **connecting to Salesforce and
building integrations with its APIs**. It provides reusable connection,
authentication, transport, query, data-access, and serialization capabilities.
It is not a framework for solving every problem in every Salesforce-integrated
application.

Keep the boundary clear: the toolkit supplies dependable Salesforce interfaces
and primitives; consuming integrations decide how to use them to implement their
business processes and operational policies.

## Preserve foundational contracts

Treat the core capabilities advertised in `README.md`, `docs/source/`, and
public interfaces as design constraints, not incidental implementation details.
Read the relevant documentation and tests before changing behavior. If they
conflict, surface the conflict rather than silently choosing the weaker contract.

In particular, preserve:

- **Model-driven deserialization:** selecting a model selects automatic field
  validation and recursive hydration during deserialization. Dates/datetimes,
  multipicklists, references, and nested model collections must become their
  declared Python representations without a second caller-initiated conversion.
- **Forward-compatible data handling:** retain undeclared response fields without
  guessing their types. Unknown data is not a reason to disable validation of
  declared fields, and declared schemas are not permission to discard unknowns.
- **Pythonic Salesforce interfaces:** preserve class-based SObject modeling,
  composable SOQL queries, and batch operations rather than forcing callers back
  to hand-built HTTP requests or duplicating toolkit behavior in every consumer.
- **Coherent sync/async and session behavior:** preserve supported sync/async
  capabilities and automatic session management, while honoring explicit replay,
  renewal, and security controls. Do not remove a capability to avoid fixing it.

A fix must satisfy the existing contracts together. For example, support for
arbitrary JSON and automatic typed hydration are complementary interfaces, not
competing goals: schema-less/raw access preserves JSON; model-based access
hydrates declared fields and retains unfamiliar data.

Before removing a capability, changing an established default/return type, making
automatic behavior opt-in, or weakening validation/security guarantees:

1. State the affected public promise and show a concrete before/after caller
   example, including what callers would now have to implement themselves.
2. Try the smallest fix that preserves the promise. Prefer an explicit escape
   hatch or extension point over replacing the normal interface with a lower-level
   one.
3. If weakening the contract is still necessary, stop and obtain explicit
   maintainer approval for that tradeoff. A general request to fix a bug or
   preserve JSON is not approval to redesign the library's foundational behavior.
4. Add regression tests for both the reported edge case and the foundational
   behavior. Do not rewrite existing expectations, documentation, or this guidance
   merely to make a regression appear intentional. An approved breaking change
   needs compatibility notes and a migration example; documentation alone is not
   authorization for it.

## Decide where a fix belongs before implementing it

For each nontrivial issue, establish the expected behavior and ask:

1. **Is this a shared defect in the affected library capability?** Would another
   integration correctly using that capability encounter the same incorrect
   behavior? Examples include malformed endpoints, lost JSON data, credential
   disclosure, broken documented session behavior, or incorrect dependency
   packaging. Fix the smallest shared cause here and add regression coverage.
2. **Is this a reusable interface gap?** If consumers need a choice the toolkit
   does not expose, consider a small, explicit option, extension point, or
   lower-level primitive. Do not embed one application's preferred policy as a
   universal rule or introduce a general framework without a demonstrated need.
3. **Is this integration-specific behavior?** Business rules, workflow state,
   deployment approvals, environment selection, reconciliation, scheduling,
   retention, and application-specific validation usually belong in the consumer.
   Explain how the integration should use the existing toolkit, with documented
   best practices or a focused example rather than an application-specific patch
   to this library.

"Shared" means shared by users of the **affected capability**, not necessarily
every API or every application. A defect discovered by one integration can be a
real library bug; do not require multiple consumers to report it. Conversely, a
single consumer's need does not automatically make its entire solution suitable
for upstreaming.

In plans, reviews, and handoffs, distinguish confirmed library defects from
compatibility changes, intentional limitations, provider-validation gaps, and
consumer policy. Briefly explain the chosen ownership boundary. Do not expand
scope merely to make every hypothetical or unsupported usage work.

## Library responsibilities versus integration responsibilities

- **Toolkit:** correct Salesforce protocol handling; coherent advertised
  connection/session behavior; consistent sync/async interfaces; preservation of
  response data; schema-driven hydration/validation; reusable request controls; and
  credential-safe transport behavior within the toolkit's documented guarantees.
- **Integration:** application schemas and business meaning; target-org approval;
  least-privilege permission design; workflow concurrency and idempotency;
  decisions about retrying/reconciling business operations; secret provisioning;
  audit storage, redaction, and retention; and recovery/rollback orchestration.

For example, the toolkit may expose a non-replaying request policy and explicit
session renewal. An integration decides when to renew, whether a failed write
may have committed, and whether another submission is appropriate. The toolkit
must honor its controls, but should not invent an application recovery workflow.
Likewise, Metadata API read/update primitives can belong here while certificate
renewal schedules, production safeguards, and coordinated secret rotation remain
integration concerns.

Do not use this boundary to excuse broken library guarantees, unsafe defaults, or
undocumented data loss. Document limitations and safe usage instead of silently
claiming guarantees the implementation cannot provide.

## JSON, models, and compatibility

- Salesforce response data can have arbitrary valid JSON shapes: objects,
  heterogeneous arrays, scalars, and null. Preserve unknown keys and the
  distinction between a missing key and an explicit null.
- Schema-less/raw JSON access must not require model revival or validation.
  Choosing a model, including an API helper that already returns models, selects
  automatic hydration and validation of declared fields. Keep an explicit raw
  escape hatch; do not make typed behavior opt-in on model-based APIs to accommodate
  unfamiliar data. Invalid declared values may raise; undeclared fields remain
  uncoerced data unless the caller explicitly selects a strict unknown-field policy.
- Validate fields required for a library operation, such as a usable deployment
  identifier or an authentication identity, without treating unrelated payload
  details as application policy.
- Keep API-write formatting separate from raw responses and private audit
  snapshots. Do not automatically send readonly or unknown audit fields back to
  Salesforce, and do not describe snapshots as a redaction layer.
- Treat changes to dictionary/list syntax, return types, missing/null behavior,
  and validation as compatibility changes. Prefer preserving existing JSON
  operations; document intentional changes and their migration paths.

## Implementation and documentation

- Follow the surrounding structure and naming; prefer the smallest reusable
  change over speculative abstractions, consumer-specific models, or adapter
  layers that duplicate working toolkit functionality.
- Keep sync/async behavior aligned where the capability supports both.
- Preserve existing user work and do not modify consuming repositories unless
  the user explicitly includes them in the task.
- Update `docs/source/` when behavior, extension points, or limitations change.
  Explain what the toolkit guarantees, what the caller must decide, and show a
  concrete usage example. Add compatibility/release notes when appropriate.
- Report provider assumptions honestly. Local mocks establish local behavior,
  not acceptance across every Salesforce API version, org configuration, or app
  policy.

## Verification and operational safety

Use the existing project environment. Development tests require the JWT extra:

```sh
poetry install --with dev --extras jwt
.venv/bin/python -m pytest tests/ -m 'not integration' --no-cov -q
```

Use the equivalent `poetry run` commands if the environment is elsewhere. Run
Ruff lint/format checks on changed Python files and `git diff --check`. Add tests
for the shared invariant or contract being fixed, not only one consumer's exact
example; avoid introducing application policy solely to satisfy a test.

Normal tests and public GitHub CI must not require Salesforce credentials or
provision live resources. Scratch-org tests are explicitly opt-in; see
`docs/source/testing.rst`. Do not enable live tests, create/delete orgs, deploy
metadata, inspect credentials, or publish releases as routine verification.
Obtain explicit authorization for those operations, keep targets explicit, and
report whether verification was offline, mocked, or against a real org.
