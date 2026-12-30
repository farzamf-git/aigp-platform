# AIGP Console API

The Console API is the product-neutral composition boundary for AIGP's Control,
Build, and Execute planes. It exposes stable UI contracts while delegating
domain behavior to the Runtime and Delivery SDKs.

Run locally:

```bash
uv run aigp-console-api
```

Development authentication is explicit and header-based. Production deployments
must configure an Identity capability token verifier and disable development auth.
For Cognito, authorize APIs with the short-lived access token. Application
tenant, scope, and authentication-context claims that are not native access
token claims must be projected by a Pre Token Generation V2 trigger; storing
custom attributes on a user does not by itself add them to the access token.
The Console rejects missing or unmapped identity claims with a bounded `401`
rather than leaking provider details.

Hosted execution requires the `aws` extra and uses adaptive, bounded SDK
retries:

```bash
uv sync --package aigp-console-api --extra aws
```

The API accepts CI/CD commands, writes an idempotent projection, and dispatches
bounded events. Adopter workers own the actual CodeBuild/CodePipeline execution
and return evidence through projection adapters.

> **Target design (plan CTL-3, BLD-2, EXE-1):** CI runs in Build and CD in
> Execution, from a CI and CD baseline that Control defines at the hub; spokes
> add or tighten steps, never remove one. See platform planes and the plan.

Approved consumer observation storage has a separate retention clock from
current-proof freshness. The pinned platform configuration's
`consumer_observation_retention_seconds` defaults to thirty days, bounded from
one to ninety days. Cost/request/trace history retains original timestamps and
provenance; expired observations remain stale and cannot establish current
health, budget availability or activation. Both receiver writers and exact
partition readers use that reviewed value. Bounded queries report partial
coverage, and legacy short-TTL data already deleted cannot be recovered.

The committed [`openapi.json`](openapi.json) is generated with:

```bash
uv run aigp-console-openapi
```

Known native success and settled accounting do not establish acceptance when
the original captured delivery is unverifiable. The distinct
`aigp.acceptance-terminal-nonacceptance.v1` proof preserves the original
plan, effective snapshot, source revision, SDK release, reader/configuration
digests and claimed target epoch. It is never a provider-failure proof or a
successful postcondition.

An installed owner can publish a separately signed, operation-bound
`resolve-nonacceptance` permission through
`POST .../coordination/nonacceptance-permissions`, using the current scoped
`onboarding:fence:authorize` action. The closed payload selects only the
approved policy and signed artifact. The native port authenticates the
original dispatch receipt and historical owner statement, reads every current
approved native pin, preserves immutable old liabilities and validates the
operation's exact SDK reservation/settlement deltas against captured counters.
Actual admitted UTC window keys govern those deltas; an untouched historical
window must remain byte-identical. This check covers the originally signed
counter keys. A separately trusted retained source reader supplies the complete
native settlement evidence, including any newly admitted windows, without
claiming successful business verification or delivered usage outboxes.

Normal read-only reconciliation can consume this current permission after the
original acceptance grants expire or are revoked. Its final transaction checks
the exact permission, grant-use index, original receipt, current owner
publication, preserved legacy records and infrastructure together with the
current operation, effect, source snapshot and target claim. It invalidates the
acceptance plan, records `terminal_disposition=acceptance_not_established`,
and releases only that claim at its existing epoch. It does not change
admission, grant authority, money, delivery obligations or another unresolved
claim. A separate revoke command can revoke the new resolution permission.

The hosted bridge reads the normal published original observation with its
original timestamps; it neither invokes another effect factory nor renews
proof freshness. An SDK upgrade must retain an explicitly compatible recovery
deployment until original attempts are resolved. Skipping an incompatible
factory, reinterpreting an old plan with a new SDK, or signing new timestamps
around expired read facts does not provide recovery authority.

Onboarding allocation is removed: there is no allocate, allocation-policy or
environment-extension route. A use case gets its one permission when its
registry record is approved (`/v1/admin/use-cases`); that registered use-case
scope covers its environment scopes. An unregistered scope is never authority.

Ordinary onboarding coordination uses a maximum twenty-minute window for
new owner review evidence, current owner observations, console-issued plans,
owner coordination permissions and approved native application execution
permissions. Issuers still take the earliest applicable plan, signed owner
statement and authenticated identity expiry. Current native reads, exact
read-set comparisons, scoped permissions and transaction revision checks
continue to run at their existing boundaries.

New owner publication requires `aigp.coordination-owner-statement.v2`, whose
signed interval is at most twenty minutes. The v1 reader retains its historical
thirty-minute limit for authenticating previously issued original bytes; a
new v1 publication is rejected. Replaying an already accepted command returns
its original stored result. None of these limits renews an existing record:
stored observations, reviews, plans, grants and signed statements keep their
actual timestamps and remain unusable once expired.

The safe identity-directory response retains its sixty-second limit.
Actual Cognito token expiry, maintenance permissions and evidence,
financial retention and reservation windows, and provider timeouts are
independent of the ordinary workflow maximum.
