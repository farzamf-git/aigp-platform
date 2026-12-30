# Demo mode and production hardening

AIGP runs with one of two hardening profiles. The **demo** profile keeps every
Build, Control and Execute plane feature and relaxes the items listed below.
The **production** profile turns them back on. This page is the one place that
lists what demo relaxes and what a production deployment must change.

## Where the switches live

| Switch point | What it holds |
|---|---|
| [`production/hardening.toml`](../production/hardening.toml) | The active `mode`, and per profile `skip_tests`, `skip_gate_steps` and the `[profiles.*.console]` hooks. |
| [`control_seed.json`](../apps/console/infra/tools/control_seed.json) `editions` | The seed of the hub control-set fields `deployment.edition.*`. `demo_console.py seed-hub` saves them; `hub-publish` signs them into the bundle's `edition`. Stacks and hook-ups read the edition from the verified hub head only. |
| [`production/switch.sh`](../production/switch.sh) | Sets `mode`, checks that the profile exists, and writes `production/generated/` (not committed): the local Console env and per-template parameter overrides. |
| `conftest.py`, `tools/local_ci.py` | Skip the profile's `skip_tests` and `skip_gate_steps`. Set `AIGP_FULL_TESTS=1` to run everything without switching. |

## How to switch

1. Run `production/switch.sh production` and commit `production/hardening.toml`.
2. Run the affected tests and the local gate.
3. In the Console hub editor set each `deployment.edition.*` field to its
   production value (table below), save, then run `demo_console.py hub-publish`.
4. Redeploy each hosted stack with `apps/console/infra/tools/host.py plan` and `deploy`.
   `host.py` refuses to lower `DataDeletionPolicy`, `NamedDataDeletionPolicy`,
   `PointInTimeRecovery` or `TableDeletionProtection` on an existing stack.

## What demo mode relaxes

Edition values (generated from `control_seed.json` `editions` on 30 Dec 2026; the seed is the owner):

| Field | Demo | Production |
|---|---|---|
| `aigp_agents_evaluations` | `off` | `on` |
| `bucket_versioning` | `Suspended` | `Enabled` |
| `data_deletion_policy` | `Delete` | `Retain` |
| `hardening_mode` | `demo` | `production` |
| `iam_analysis` | `report` | `block` |
| `key_mode` | `per_use_case` | `per_purpose` |
| `log_retention_days` | `7` | `30` |
| `model_fault_injection` | `on` | `off` |
| `named_data_deletion_policy` | `Delete` | `RetainExceptOnCreate` |
| `onboarding_window_hours` | `8` | `4` |
| `point_in_time_recovery` | `false` | `true` |
| `report_live_reads` | `skip` | `run` |
| `sdk_release` | `signed-candidate` | `published` |
| `separation_of_duties` | `false` | `true` |
| `table_deletion_protection` | `false` | `true` |
| `use_case_approvers` | `1` | `2` |

`policy_engine_mode` is `ENFORCE` in both seeds. Before `ENFORCE` on a Gateway, every
target, principal and action seen in the last 7 days needs an `ACTIVE` permit.

Mechanics (`production/hardening.toml`):

| Item | Demo | Production |
|---|---|---|
| Gate steps skipped | `release-receipts`, `sdk-build`, `detached-signature-verifier`, `browser-desktop-and-narrow` | none |
| Approval issuer | `aigp_console_api.demo_mode:approval_issuer_factory`: an unsigned digest proof. The approve step stays required. | `aigp_console_api.providers.aws.approval_signing:approval_issuer_factory`: a KMS-signed approval proof. |
| Contributor rules | Short PR text, tests for the changed area only ([CONTRIBUTING.md](../CONTRIBUTING.md)). | Full rules in the same file. |

## Always on in both modes

Secret scan (Gitleaks), lint and lock checks; a credential-free gate; authorization and
Cedar policy checks; account, Region and teardown ownership guards; FinOps budget
reservation; Gateway interceptors.

## Remaining for production

The demo build does not have these. They are documented, not built:

| Area | Demo (built) | Production must add |
|---|---|---|
| IAM | Three broad roles (deployer and executor, Console runtime, Gateway service role), scoped to the account and the `aigp:environment` tag; no permissions boundary | Per-component least-privilege roles from the IAM catalog and a permissions boundary |
| KMS | AWS-managed keys plus at most one environment key | Per-purpose customer managed keys, key policies from the KMS access matrix, rotation |
| Audit and releases | SHA-256 hash-chained audit records without KMS signing; KMS-signed candidate SDK wheels, not published | KMS-signed audit chain with offline verification, a published and attested SDK release (CodeArtifact), stack digest checks |
| Approvals | One approver; the preparer may approve | Two distinct approvers and separation of duties |
| Data | Stack deletion deletes tables, buckets and logs | Retained data, point-in-time recovery, versioning, longer log retention |
| Capacity | Non-adjustable AgentCore quotas, for example 40 TPS per account for Policy authorizations | Plan per-account capacity before go-live; check the current AgentCore quotas page |
