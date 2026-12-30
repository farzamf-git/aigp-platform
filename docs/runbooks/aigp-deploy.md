# aigp deploy and teardown (demo environment)

Run these commands from a clean checkout of `main`. Each step asserts the account named in
`apps/console/infra/config/demo.toml` and prints its change set. You approve a step by typing its name, or the
teardown digest, back. A failure stops the run and shows the AWS error. Rollback is off: a failed stack stays as
it is so you can fix it forward with an update. Rerunning a command is safe, because steps that are already
deployed report `unchanged`.

## Before you start

1. Write the AWS config the tools read. It holds your own source profile and the live-check role profile:
   `uv run --no-sync python -m apps.console.infra.tools.demo_console aws-config --environment demo > .local-secrets/demo-aws-config`
2. `export AWS_CONFIG_FILE=.local-secrets/demo-aws-config AWS_PROFILE=aigp-demo-live-check`
3. Put `{"demo-bootstrap": {"OperatorPrincipalArn": "<your role ARN>"}}` in `build/live/demo/stack-inputs.json`.

## Deploy

```sh
D="uv run --no-sync python -m apps.console.infra.tools.aigp_deploy"
$D owner --environment demo --owner-profile <your profile>   # packages, Gateway key, bootstrap
$D up --environment demo --owner-profile <your profile>      # IAM-gap check, Console, every stack step, Console again
$D seed --environment demo                                   # publish the hub control-set head as the next signed hub bundle
```

Deploy only what changed:

- A Console change (API, worker or web): `$D up --only console --environment demo`. It runs the Console pass alone
  (identity, artifacts, Console) and no other stack step.
- A web-only change: `$D web --environment demo`. It builds the web bundle alone (`build_bundle --web-only`, which
  refuses a changed backend), uploads the assets and makes one CloudFront invalidation. It updates no stack.
- When the bundle pin is stale and no backend source changed, `up` rebuilds the web assets only. When a backend
  source changed, it rebuilds the bundle, and the signed SDK candidate only when an SDK source changed.

What the tools print and refuse:

- `up`, `web` and `seed` run `git fetch origin main` first. They refuse a checkout behind `origin/main`
  ("the checkout is N commits behind origin/main ... nothing ran"). Pull, then run the command again.
- If a Console pass changes nothing while HEAD is not the bundle's source revision, `up` prints
  `WARNING: deployed nothing: the bundle is pinned to <sha>, HEAD is <sha>`.
- `host.py` prints a progress line at least every 30 seconds with the current phase, for example
  `... host.py up still running: <phase>, 120 s`. A long preflight or CloudFormation wait is not stuck.
- The live preflight runs once per change set. The approved pass reuses the plan pass's passing preflight for the
  same change set (it prints `"preflight": "reused from the plan pass"`).

On a new account the hub control set is empty, and `up` stops at the first step that reads the edition. The order
is: deploy the Console stack (`up`'s first pass), then
`uv run --no-sync python apps/console/infra/tools/demo_console.py seed-hub --environment demo` (saves the hub control
set once from `control_seed.json`), then `$D seed`, then `$D up` again.

`up` fails before any change set if the live-check role is missing an action that CloudFormation will call. It
prints the full list. Add the actions to `demo-live-check-role.yaml` and `live-check-actions.yaml`, then run
`owner` again.

With `--yes`, a step whose change set replaces a resource (Replacement `True` or `Conditional`) stops with nothing
executed, unless the type is on `[deploy] allow_replacement_types` in `demo.toml`. Without `--yes`, the typed
confirmation names the replacements.

## Hub changes: what applies at once and what needs `seed`

- A Controller save in the Console (hub, spoke or use case) is a new signed, audited control-set version and a
  History event. It reaches the Gateway at once: the Console re-renders each member use case's settings and the
  settings run writes its rate limits and Cedar. No command is needed.
- Hub-only values that a deploy reads (the edition, for example `deployment.edition.policy_engine_mode`) come from the
  signed hub bundle. A save never builds a bundle. Run `$D seed --environment demo` to publish the head as the next
  hub bundle, then deploy the stack that reads the value.
- `observability.policy_logs.enabled` (hub-only, seeded `true`) switches the Gateway's request and policy decision
  logs to CloudWatch Logs; `demo-gw-foundation` reads it at its next deploy. A head saved before the field existed
  needs `demo_console.py seed-hub` once (it adds missing seed fields), or the foundation step fails closed.
- Spokes publish no bundle (the spoke bundle route was deleted in `0f86674a`).

## Policy engine mode

The demo edition in `control_seed.json` is `ENFORCE`, and the deploy keeps it (no Gateway mode flip). The hub control
set is the only owner of the mode. To change it:

1. As a Controller, save `deployment.edition.policy_engine_mode` in the hub control set (Console hub editor).
2. `$D seed --environment demo` publishes the next hub version with the head's edition.
3. `$D enforce --environment demo` updates the Gateway foundation stack.

## Onboard a use case

Onboard `simple-rag` through the Console journey (Build, Control, Execute): the
[onboard a use case runbook](onboard-a-use-case.md) and, for Execute, the
executor runbook. Every step is a Console click; no shell step is needed.

## Delete a use case

```sh
$D delete-use-case --use-case use-case:<id> --environment demo --owner-profile <your profile>
```

It prints what the use case owns, takes the use-case ref typed back, deletes in order and reads every item back
(`READBACK use-case:<id>: nothing it owned remains`). The use case's audit chain stays. It keeps the AppConfig
settings version that a current deployment serves, and removes the use case's values (for example its model-route
slot) from `build/live/<env>/stack-inputs.json`, so the next `up` does not stop on them.

## Swapping the Gateway or policy engine

One SSM parameter, `[gateway] active_parameter` in `demo.toml` (`/aigp/demo/gateway/active`), records the live
Gateway and policy engine. Only the deploy tool writes it. The Console reads it and caches it for 60 s, so a swap
needs no Console redeploy.

Seed it once from the live foundation outputs (it refuses if the record exists):

```sh
$D gateway-record --init --environment demo --owner-profile <your profile> --deploy-role owner
```

To swap the Gateway:

1. In `demo.toml`, set `[gateway.foundation] ActiveGatewaySlot` to the other slot (`A` or `B`). For the first swap
   to `B`, also set `GatewayBName` (for example `aigp-{environment}-gw-b`; it is empty until then). Do not change
   `GatewayName` (slot A), a set `GatewayBName`, `[gateway] name`, `[gateway.key]` or `[gateway.execution_role]`.
   CloudFormation renames a Gateway in place when its `Name` changes ("Update requires: No interruption",
   [AWS::BedrockAgentCore::Gateway](https://docs.aws.amazon.com/AWSCloudFormation/latest/TemplateReference/aws-resource-bedrockagentcore-gateway.html)),
   so a fresh Gateway is the second logical resource `GatewayB`, created while `GatewayBName` is set.
2. Run `$D swap-gateway --environment demo --yes --owner-profile <your profile> --deploy-role owner`.

The tool refuses if the slot already names the record's Gateway. It runs `demo-gw-foundation` (creates slot B,
attaches the same policy engine, moves the rate limit, log and trace deliveries and the outputs to the active slot)
and `demo-model-routes` (the route targets move to the active Gateway). Then it writes the record
(`previous_gateway_id` is the old Gateway), re-runs settings for each onboarded use case (each policy's resource
becomes the new Gateway), and reads back: Gateway `READY`, every target `READY`, every policy `ACTIVE`. It prints the
old Gateway ID and keeps it: it stays attached to the engine and its permits no longer name it, so it denies by
default. With no onboarded use case it says so and skips the use-case steps. With onboarded use cases it refuses
before any change for now: it cannot yet drive their stack updates and settings runs.

To swap the policy engine, set `[gateway.foundation] PolicyEngineName` to a new name that starts with
`aigp_demo_gw` (the engine family the execution role trusts) and run `$D swap-engine` with the same flags. It runs
`demo-gw-foundation` only, then the record, the settings re-runs and the readback.

Hub and spoke settings need no separate re-run: a hub or spoke save writes no Cedar policy of its own, its values
are rendered into each use case's settings, which the swap re-runs. The daily cost rollup reads size-check refusals
from the size check's own function (`SizeCheckFunctionArn`), so a swap leaves them in place. Native Execute reads the
engine from the record on each use (60 s cache).

Receipts: `build/live/<env>/gateway-swap-<time>.json`, `engine-swap-<time>.json`, `gateway-record-init-<time>.json`.

Rollback: set `ActiveGatewaySlot` back to `A`, keep both slot names, and run `swap-gateway` again. Only the slot
flips: slot B stays in the stack (and is Retained), so a later swap back to `B` reuses it.

To retire the inactive slot, set its name to `""` (`GatewayAName` for slot A; unset, it is `GatewayName`) and run the
`demo-gw-foundation` step. The change set shows one `Remove` of that Gateway; it is Retained, so it only leaves the
stack (the step's `allow_retained_removal`). Then delete the live Gateway:

```sh
$D delete-gateway --gateway <old Gateway ID> --environment demo --yes --owner-profile <your profile> --deploy-role owner
```

It refuses the record's active Gateway, a Gateway the foundation still owns and a Gateway with targets. It deletes
the Gateway's leftover log deliveries and delivery sources, then the Gateway, and writes
`build/live/<env>/gateway-delete-<time>.json`.

## Teardown

```sh
$D teardown --environment demo --owner-profile <your profile>
```

It prints the full teardown plan (environment_teardown.py) and runs it only after you type its
`demo:<digest>` back. It never touches the shared Cognito pool or its users. The identity stack's clients and
resource server are removed only by deleting that stack.

## If something fails

1. Read the AWS error as printed. Do not retry an authorization or validation failure.
2. A policy in `CREATE_FAILED` or `UPDATE_FAILED` lists its `statusReasons`. Fix the control value and run `seed` again.
3. A failed stack keeps its state. Fix the template or the grant, then run the same command again to update it.
