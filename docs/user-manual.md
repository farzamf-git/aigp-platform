# AIGP user manual: from an empty AWS account to a running platform

This manual takes you from a fresh AWS account to a running AIGP: the Console, the
shared Gateway, one sample use case in dev, test and prod, and a green acceptance run.
Every command comes from the tools in this repository. Each step says what success
looks like and how long it takes. File references point at the code that does the work.

Examples use account `111122223333`, Region `us-west-2`, and `dev1` as the name of
your deployment. Replace them with your own values. The pool ID, domain and Gateway IDs
in this manual are placeholders.

## Contents

1. [What AIGP is](#1-what-aigp-is)
2. [Prerequisites](#2-prerequisites)
3. [Repository setup and the local gate](#3-repository-setup-and-the-local-gate)
4. [Create your environment config](#4-create-your-environment-config)
5. [Owner bootstrap](#5-owner-bootstrap)
6. [Deploy the Gateway foundation, the Console and the sibling stacks](#6-deploy-the-gateway-foundation-the-console-and-the-sibling-stacks)
7. [Sign in, create users and assign personas](#7-sign-in-create-users-and-assign-personas)
8. [Onboard the sample use case and promote it](#8-onboard-the-sample-use-case-and-promote-it)
9. [Check the deploy](#9-check-the-deploy)
10. [Day-2 operations](#10-day-2-operations)
11. [Switch to the production profile](#11-switch-to-the-production-profile)
12. [Teardown and costs](#12-teardown-and-costs)
13. [Troubleshooting](#13-troubleshooting)

## What's new in 3.1.0

- **Cost of the whole stack per use case.** The cost rollup runs hourly and prices model tokens, Runtime, Gateway,
  Memory, policy, guardrail checks, Lambda and logs at list price, plus one line for the AIGP platform itself. No
  cost allocation tag needs activating. Every amount is labelled "estimate, list price".
- **Execute dashboards.** One Overview with a card per section; a card opens its section. The use-case scope is
  shared with Observability, Controls in action and Human review.
- **Blocked requests.** Guardrail, model access, max_tokens, request size and tool blocks per use case, and a live
  list of the latest blocked requests with the caller (Observability "Blocked only").
- **Kit template.** New kits start from `farzamf-git/aigp-kit-template` ([onboard a use case](runbooks/onboard-a-use-case.md)).
- **Use case generations.** Every change to a use case, agent code included, is a new generation under the same
  display name (Build > Your builds > Use cases and generations). **Retire** deletes an older generation's stack and
  keeps its record, audit and cost rows; the template's DeletionPolicy decides which resources survive.
- **Guardrail blocks counted from the Policy metric.** The Controls figures and Blocked requests read AgentCore
  DenyDecisions per policy, and "Blocked only" includes guardrail blocks on model routes.
- **Smaller text.** Console text is 2px smaller across the app.

## Read this first: what the code supports today

Your deployment is a named environment, for example `dev1`. Its data file is
`apps/console/infra/config/dev1.toml`, a copy of
[`example.toml`](../apps/console/infra/config/example.toml) (section 4). Every tool takes
`--environment dev1` and loads that file. The tools derive every stack, role and resource name
from the name (`aigp-dev1-console`, `aigp-dev1-live-check`, `aigp-dev1-boundary`) and tag
everything `aigp:environment = dev1`. The live demo environment is the file `demo.toml`.

demo is the reference environment: `apps/console/infra/config/demo.toml` is the base every
environment inherits; copy `apps/console/infra/config/example.toml` to `<name>.toml` to make
yours.

In the commands below, set the name once per shell:

```sh
export AIGP_ENV=dev1
```

## 1. What AIGP is

AIGP is a governed platform for AI agents on AWS. Teams bring an agent. AIGP gives it a
controlled way to reach models and tools, a budget, an audit trail, and a reviewed path
from dev to prod.

**Planes.** The work is split three ways ([README](../README.md),
platform planes):

- **Control** sets the rules: which models, budgets, Guardrails and policies apply. Control
  publishes them as a signed "hub" bundle.
- **Build** packages an agent as a signed kit (templates, image, documents) and asks for it
  to be deployed.
- **Execution** deploys the kit through a reviewed hook-up flow, runs it, and can pause,
  restore or roll it back.

Every model, tool and agent-to-agent call goes through one shared **Gateway** (Amazon
Bedrock AgentCore Gateway with AIGP request and response interceptors). The interceptors
check identity, scope, budget and policy on each call.

**Personas.** Five Cognito groups give five menus in the Console
([roles.json](../apps/console/infra/config/roles.json),
enterprise-console.md):

| Persona | Group | Does |
|---|---|---|
| Control | `console-admin` | Publishes hub versions, approves releases and registry records |
| Build | `console-builder` | Builds kits, tries the agent (`build:test`), submits releases |
| Execute | `console-operator` | Prepares and approves hook-ups, pauses, restores, rolls back |
| Owner | `console-identity-admin` | Users, personas, scopes, settings |
| Super user | `console-superuser` | Every read, plus the Owner's actions |

**Profiles.** One file, [`production/hardening.toml`](../production/hardening.toml), holds
the active mode. The demo profile keeps every plane feature and relaxes a listed set of items,
such as one person allowed to approve their own request. The policy engine runs in `ENFORCE` in both
profiles. The production profile turns the relaxations back on; the list is in [production-hardening.md](production-hardening.md).
This manual deploys the demo profile first; section 11 switches.

## 2. Prerequisites

Time: about 1 hour if you already have the tools.

### 2.1 AWS account and Region

1. One AWS account you control, for example `111122223333`. Treat it as production for
   safety: the tools refuse many destructive calls, but not all.
2. Region `us-west-2`. Your environment file sets `region = "us-west-2"`, and `host.py`
   takes its default Region from there.
3. Two identities:
   - an **owner** role with admin rights, used only for the one-time bootstrap (section 5);
   - the **live-check role** `aigp-$AIGP_ENV-live-check`, which the bootstrap creates. Every other
     step runs as this role. `host.py` refuses Admin for live steps
     (demo-owner-bootstrap.md).
4. A source credential that renews itself: IAM Identity Center (`sso`) or a
   `credential_process` helper. Static keys are not supported as the source, and exported
   `AWS_SESSION_TOKEN` values fail the preflight with `credentials: expiry is unknown`.

### 2.2 Model access

The hub control set pins the models (`models.primary` and `models.fallback`, seeded from
[`control_seed.json`](../apps/console/infra/tools/control_seed.json) in step 8.1):

- primary `us.anthropic.claude-haiku-5-5`
- fallback `us.anthropic.claude-opus-5-5`

Open the Amazon Bedrock console in `us-west-2`, go to **Model access**, and make sure your
account can invoke both.

### 2.3 Tools

| Tool | Version | Why |
|---|---|---|
| Python | 3.12 or newer | All tools (installation.md) |
| uv | the hosted toolchain used 0.12.3; the preflight needs at least 0.4 | Frozen workspace |
| git | 2.30 or newer (preflight check) | Clean-checkout checks |
| Node.js and npm | 24 | Console web build and browser tests |
| Go | the version in the verifier's `go.mod` | Signature verifier (full gate only) |
| Gitleaks | 8.30.1 or newer | Secret scan in the gate |
| cfn-guard | 3.x | Template checks (`tools/check_cfn.py`) |
| AWS CLI | v2 | Owner bootstrap commands |
| Docker or Finch | any recent, arm64 builds | The sample agent's Runtime image |
| Google Chrome | current | `demo_console.py` and `demo_acceptance.py` sign in through Playwright |

Sources: local-validation.md, `demo.toml` `[live_runner.tools]`,
demo-live-batch-1.md.

### 2.4 A Cognito user pool

AIGP signs users in through one Cognito pool, and the environment config refuses to create
its own (`CreateCognito = "false"`, `UseExternalIdentity = "true"`, checked in
`host.py environment_config`). In a fresh account you create that pool once, with a
stand-alone Console stack named `eaip-console-shared` (step 5.4). Its template creates the
pool, the five persona groups, the hosted UI domain `eaip-console-shared-111122223333` and
the pre-token claims function `eaip-console-shared-claims`
([`console.yaml`](../apps/console/infra/templates/console.yaml), `HasBuiltInCognito`).

### 2.5 Costs

The repository has no measured monthly bill for a whole environment. What it does hold:

- The AWS Budgets backstop in the hub control set (`finops.aws_budgets_backstop`): `monthly_limit_usd = "1000000"`,
  `action_threshold_percent = 80`, deployed as one Budget Action in `MANUAL` mode
  (stack step `demo-budget-backstop`).
- A per-request budget limit of 1 USD in demo.
- Opus fallback calls cost more than Haiku calls, so budget holds are sized for the fallback
  price.
- Agent Island network isolation, used only in production network mode, is estimated at
  about USD 670 per month per prod use case.

Main cost drivers: Bedrock model calls, AgentCore Runtime, Memory and Gateway, the
Knowledge Base with S3 Vectors, KMS keys (one per Gateway, Console and use case),
CloudWatch Logs and X-Ray. Check the AWS pricing pages for current rates and set your own
AWS Budget before you start.

What the Console shows about cost:

- **Estimated cost.** The cost rollup (`cost_rollup/`) runs every hour. It rewrites today's row for each use case and
  for the AIGP platform itself, and closes yesterday's on the first run after midnight UTC; a day it could not close is
  retried for up to 7 days. Each row has a cost per component (model, Runtime, Gateway, Memory, policy, guardrail,
  Lambda, logs) at list price. The resources come from the use case's stacks (`ListStackResources`), the usage from
  AgentCore priced spans in `aws/spans`, the Bedrock invocation logs and CloudWatch metrics, and the prices from the
  AWS Price List. The estimate counts from the hub control `finops.estimate_start_date` (seeded as `2026-12-25`). It
  shows under **Estimated cost** in the Dashboard's Cost section and on Controls in action: one line per use case and one
  "AIGP platform" line, with yesterday, MTD and YTD, the components on expand, and "as of" the time of the latest row.
  Controls in action also shows YTD, MTD and "As of" per use case beside its monthly budget, and the automatic pause
  compares the same rows with the daily cap and the monthly budget.
- Every amount is labelled "estimate, list price". It does not include discounts, credits, tax, data transfer or
  storage, so it will not match the invoice. A component the rollup cannot measure shows "Unknown", never $0. No cost
  allocation tag needs to be activated.
- A role that may not read a cost (for example the Controller on Execute reads) sees "Not visible to your role", the
  API's 403 answer, not a zero or Unknown.

## 3. Repository setup and the local gate

Time: 15 minutes to set up; the gate takes about 5 to 20 minutes depending on the mode.

1. Clone the repository:

   ```sh
   git clone https://github.com/farzamf-git/aigp-platform.git
   cd aigp-platform
   ```

2. You need no kit checkout here. The sample use case,
   [simple-rag](https://github.com/farzamf-git/simple-rag), is onboarded through the Console
   ([onboard a use case](runbooks/onboard-a-use-case.md)).

3. Install the frozen workspace:

   ```sh
   uv lock --check
   uv sync --frozen
   ```

   Success: no output from `uv lock --check`, and `uv sync` ends without errors.

4. Prepare the gate's caches once (npm, Playwright Chromium, Go modules):

   ```sh
   python3 tools/local_ci.py --prepare-dependencies --output "$HOME/aigp-validation/prepare-1"
   ```

5. Run the gate from a clean, committed checkout. Each run needs a new output folder:

   ```sh
   python3 tools/local_ci.py --output "$HOME/aigp-validation/run-1"
   ```

   For a change you are about to merge, run only what it can affect:

   ```sh
   python3 tools/local_ci.py --changed-since origin/main --output "$HOME/aigp-validation/run-2"
   ```

   Success: the runner exits 0 and writes its report into the output folder. In demo mode
   it skips `release-receipts`, `sdk-build`, `detached-signature-verifier` and
   `browser-desktop-and-narrow` (`skip_gate_steps`). `AIGP_FULL_TESTS=1` runs everything
   once without switching modes.

The gate never deploys, publishes or calls AWS (local-validation.md).

## 4. Create your environment config

Time: 30 to 45 minutes of editing.

Your `dev1` deployment is the file `apps/console/infra/config/dev1.toml`. It starts as a
copy of `example.toml`, which inherits everything else from `demo.toml` (`base = "demo"`): the
stack steps, Gateway tables and live runner settings. Step names stay as they are
(`demo-gw-key`, `demo-bootstrap` and so on): the tools key approvals and receipts by step name.
The file name is the environment name: 2 to 8 lower-case letters and digits.

1. Create a branch for your environment:

   ```sh
   git checkout -b dev1-environment
   ```

2. Copy the template and replace every placeholder in it:

   ```sh
   cp apps/console/infra/config/example.toml apps/console/infra/config/$AIGP_ENV.toml
   ```

   The loader refuses the file until it sets every value `example.toml` sets. They are:

   | Key | Example value | Why |
   |---|---|---|
   | `account` | `"111122223333"` | Every live tool asserts the caller's account |
   | `region` | `"us-west-2"` | Default Region of every tool |
   | `[identity] ExternalIdentityRegion` | `"us-west-2"` | The pool's Region |
   | `[identity] ExternalLoginOrigin` | `"https://eaip-console-shared-111122223333.auth.us-west-2.amazoncognito.com"` | `live_state.py discover-pool` finds the pool by this hosted UI domain |
   | `[identity] OidcConnectSources` | `"https://cognito-idp.us-west-2.amazonaws.com https://eaip-console-shared-111122223333.auth.us-west-2.amazoncognito.com"` | Allowed sign-in origins |
   | `[release] public_key_spki_sha256` | 64 hex characters | The SPKI SHA-256 of that key's public key (step 5.2): the release trust anchor |
   | `[live_runner] evidence_bucket` | `"aigp-{environment}-evidence-111122223333"` | The bootstrap stack creates this bucket; `{environment}` becomes your name |
   | `[live_runner] dns_hosts` | the four `*.us-west-2.amazonaws.com` endpoints | The preflight resolves your Region's endpoints |
   | `[demo_acceptance.users]` | `preparer`, `operator`, `builder`, `controller` usernames, for example `ops+dev1-preparer@example.com` | The scripted test users (section 7) |
   | `[stack_steps.demo-provisioning.inputs_from] ApproverEmail` and `[stack_steps.demo-budget-backstop.inputs_from] ApproverEmail` | `"value:ops@example.com"` | The Budget Action approver |

   Do not set `environment`, `CreateCognito`, `UseExternalIdentity`, `ssm_prefix`, `[stacks]`,
   `[gateway.*]` names or the other `[stack_steps.*]` values: they come from `demo.toml`, and every
   `{environment}` in them becomes your name. The edition is not in any environment file: your
   Gateway starts in the edition that `seed-hub` saves from `control_seed.json` (step 8.1), and a
   Controller hub save changes it.

3. You create no hub file. The hub controls live in the Console's hub control set. After the
   Console stack exists, `demo_console.py seed-hub` saves them once from
   [`control_seed.json`](../apps/console/infra/tools/control_seed.json) (step 8.1). The stack
   steps read the models and the Guardrail from the hub control-set head in the register.
   Until that head is seeded (no head, or a head with only rate, tools and budget), the register
   refresh and the deploy reads take `control_seed.json`'s values for the `mode` in
   `production/hardening.toml`, so the first `up` can deploy the Console that seed-hub needs.
   Once the head is seeded it alone is read; `hub-publish` refuses an unseeded head.

4. Check the secret scan and the config tests before you commit:

   ```sh
   uv run --no-sync pytest -q apps/console/api/tests/test_demo_bootstrap.py tests/unit/test_value_owners.py \
     apps/console/api/tests/test_budget_single_owner.py
   ```

   Success: both pass. Then load your file once:

   ```sh
   uv run --no-sync python -c 'import sys; sys.path.insert(0, "apps/console/infra/tools"); import environments; print(environments.load(sys.argv[1])["stacks"]["console"])' $AIGP_ENV
   ```

   Success: it prints `aigp-dev1-console`. A missing value fails with the list of keys your
   file does not set; a wrong key name in a table fails `environment_config` with a named
   error (for example `Environment identity can only set declared identity parameters`).

5. Commit both files. Every live step refuses a dirty checkout.

## 5. Owner bootstrap

Time: about 45 minutes for steps 5.5 to 5.8 (runbook clock time), plus about 30 minutes
for the shared pool and the signing key.

These steps need the owner role because they create the identities and boundaries that
everything else runs under. The live-check role cannot create itself
(demo-owner-bootstrap.md).

Set these once in your shell:

```sh
export AWS_REGION=us-west-2 ACCT=111122223333
export AWS_PROFILE=<owner-profile>
aws sts get-caller-identity   # check the account before every owner step
```

### 5.1 Why admin, step by step

| Step | Needs admin because |
|---|---|
| Release signing key | Creates a KMS key and its policy |
| Shared pool stack | Creates a Cognito pool, its groups and a Lambda trigger |
| `aigp-$AIGP_ENV-gw-key` | Creates the environment's one KMS key |
| `aigp-$AIGP_ENV-bootstrap` | Creates IAM roles, the permissions boundary `aigp-$AIGP_ENV-boundary`, the lease table and the evidence bucket |
| Termination protection and stack policy | Protects the bootstrap stack itself |
| Account settings (Transaction Search, analyzers) | Account-wide changes, recorded as `[[account_settings]]` rows |

### 5.2 Release signing key

The demo profile signs the SDK candidate with an asymmetric KMS key
(`sdk_release = "signed-candidate"`). Allowed algorithms are `ECDSA_SHA_256` and
`RSASSA_PSS_SHA_256` ([codeartifact-publication.toml](../blueprints/release/codeartifact-publication.toml)).

`aigp_deploy owner` creates this key in the `aigp-packages` stack, and the bootstrap stack reads its ARN and
alias from that stack's outputs (`ReleaseSigningKeyArn`, `ReleaseSigningKeyAliasName`). If you run `owner`, skip
step 1 and set `KEY_ID` from the `ReleaseSigningKeyArn` output. Your environment file holds only the fingerprint
(step 3), never the key ARN.

1. Create the key and its alias:

   ```sh
   KEY_ID=$(aws kms create-key --key-spec ECC_NIST_P256 --key-usage SIGN_VERIFY \
     --description "AIGP release signing" --query KeyMetadata.KeyId --output text)
   aws kms create-alias --alias-name alias/aigp-release-signing --target-key-id "$KEY_ID"
   ```

2. Save the public key where the doctor looks for it (`.local-secrets/` is git-ignored):

   ```sh
   mkdir -p .local-secrets
   aws kms get-public-key --key-id "$KEY_ID" --query PublicKey --output text | base64 --decode > .local-secrets/release-public-key.der
   openssl pkey -pubin -inform DER -in .local-secrets/release-public-key.der -out .local-secrets/release-public-key.pem
   ```

3. Pin its fingerprint in your environment file. `build_bundle.py` and `host.py configure`
   refuse any key whose SPKI SHA-256 differs from `[release] public_key_spki_sha256`:

   ```sh
   openssl pkey -pubin -inform DER -in .local-secrets/release-public-key.der -outform DER | shasum -a 256
   ```

   Put that hex value in `[release] public_key_spki_sha256` of
   `apps/console/infra/config/$AIGP_ENV.toml`.
   Commit.

Success: `aws kms describe-key --key-id alias/aigp-release-signing` shows `KeyUsage`
`SIGN_VERIFY` and `Enabled` true.

### 5.3 Build the signed SDK candidate and the Console bundle

The source is SDK **1.0.0** (CHANGELOG). The
maintainers' signed 1.0.0 packages live on their private CodeArtifact channel, so in your
account you cut and sign your own candidate from the same source. Hosting with
`sdk_release = "published"` needs your own publication; see
blueprints/release/README.md.

1. Cut the signed candidate from your clean commit (it writes `build/packaging/aigp`):

   ```sh
   AIGP_RELEASE_SIGNING_KEY_ARN=arn:aws:kms:us-west-2:111122223333:key/$KEY_ID \
     uv run --no-sync python -m aigp_testing.publication candidate --repository-root .
   ```

2. Build the bundle (`build/console`):

   ```sh
   uv run --no-sync python apps/console/infra/tools/build_bundle.py --environment $AIGP_ENV \
     --sdk-bundle build/packaging/aigp --release-public-key .local-secrets/release-public-key.pem
   ```

Success: `build/console/bundle.json` exists, names your commit as `source_revision` and your
environment as `release_environment`.
Later rebuilds use `build_bundle.py --rebuild --environment $AIGP_ENV`, and `host.py up`, `round` and `stack-step`
run that rebuild themselves when the pin is stale (`host.rebuild_round`).
Time: about 10 to 20 minutes.

### 5.4 Create the shared Cognito pool

Deploy the stand-alone Console stack `eaip-console-shared` as the owner, with no
`--environment` (it is no environment's stack). Its template defaults to
`CreateCognito = "true"`, and its hosted UI domain is `eaip-console-shared-$ACCT`, the
`ExternalLoginOrigin` in your file (Console README, Hosting):

```sh
H="uv run --no-sync python apps/console/infra/tools/host.py"
$H bootstrap --account $ACCT --region $AWS_REGION --stack eaip-console-shared
$H deploy    --account $ACCT --region $AWS_REGION --stack eaip-console-shared
```

Read the CloudFront URL from `build/console/outputs.json` (`ConsoleUrl`), then register
the callback and upload the UI:

```sh
$H deploy    --account $ACCT --region $AWS_REGION --stack eaip-console-shared
$H configure --account $ACCT --region $AWS_REGION --stack eaip-console-shared
```

Success: `aws cognito-idp describe-user-pool-domain --domain eaip-console-shared-111122223333`
returns a pool ID such as `us-west-2_EXAMPLE`, and the pool lists the groups
`console-admin`, `console-builder`, `console-operator`, `console-identity-admin` and
`console-superuser`. Time: about 30 minutes.

Then commit a baseline of the pool, because the drift check and `discover-pool` compare
against it. `snapshot` finds the pool by your `ExternalLoginOrigin` domain and writes the
digests to your environment's `[live_runner] identity_snapshot`
(`apps/console/infra/config/$AIGP_ENV-identity-snapshot.json`). The full capture holds user
data, so it goes outside the repository:

```sh
uv run --no-sync python apps/console/infra/tools/identity_snapshot.py snapshot --environment $AIGP_ENV \
  --account $ACCT --full-output "$HOME/aigp-evidence/shared-identity-$(date +%Y%m%d)"
git add apps/console/infra/config/$AIGP_ENV-identity-snapshot.json
git commit -m "Shared identity snapshot for $AIGP_ENV"
```

### 5.5 The Gateway key

The key comes first: the bootstrap stack and every Gateway step read its output.

```sh
uv run --no-sync python apps/console/infra/tools/live_state.py stack-tags --environment $AIGP_ENV --capability gateway > build/$AIGP_ENV-gw-key-tags.json
aws cloudformation create-change-set --stack-name aigp-$AIGP_ENV-gw-key --change-set-name aigp-$AIGP_ENV-gw-key-1 \
  --change-set-type CREATE --template-body file://apps/console/infra/templates/demo-gateway-key.yaml \
  --parameters ParameterKey=AigpEnvironmentName,ParameterValue=$AIGP_ENV \
    ParameterKey=GatewayName,ParameterValue=aigp-$AIGP_ENV-gw ParameterKey=EnableKeyRotation,ParameterValue=false \
  --tags file://build/$AIGP_ENV-gw-key-tags.json
aws cloudformation describe-change-set --stack-name aigp-$AIGP_ENV-gw-key --change-set-name aigp-$AIGP_ENV-gw-key-1
aws cloudformation execute-change-set --stack-name aigp-$AIGP_ENV-gw-key --change-set-name aigp-$AIGP_ENV-gw-key-1
aws cloudformation wait stack-create-complete --stack-name aigp-$AIGP_ENV-gw-key
```

The parameter values are the `[gateway.key]` table of `demo.toml` with your name in it, and
`AigpEnvironmentName` is your environment name (`host.py` fills it itself on later changes). The bootstrap doc gives
this raw change-set path for the first bootstrap in a new account only; the key uses the same
pattern because the live-check role that `host.py` needs does not exist yet.
Success: `CREATE_COMPLETE` and a `GatewayKeyArn` output. Time: about 5 minutes.

### 5.6 The bootstrap stack

Follow demo-owner-bootstrap.md steps 1 to 7.
In short:

1. Check the template locally:

   ```sh
   uvx cfn-lint apps/console/infra/templates/demo-live-check-role.yaml
   cfn-guard validate -r apps/console/infra/guard/demo-live-check-role.guard \
     -d apps/console/infra/templates/demo-live-check-role.yaml
   uv run --no-sync pytest -q apps/console/api/tests/test_demo_bootstrap.py
   ```

2. Record the pool in the live-state register and write the parameter file. Set
   `OPERATOR_ROLE_ARN` to the role that will assume the live-check role, and
   `NP_GATEWAY_KEY_ARN` to the `GatewayKeyArn` output of step 5.5:

   ```sh
   export NP_GATEWAY_KEY_ARN="$(aws cloudformation describe-stacks --stack-name aigp-$AIGP_ENV-gw-key \
     --query "Stacks[0].Outputs[?OutputKey=='GatewayKeyArn'].OutputValue" --output text)"
   uv run --no-sync python apps/console/infra/tools/live_state.py discover-pool --environment $AIGP_ENV
   export SHARED_USER_POOL_ID="$(uv run --no-sync python apps/console/infra/tools/live_state.py require --environment $AIGP_ENV shared_identity.pool.pool_id)"
   ```

   Then write the parameter file from your environment's `[bootstrap]` values:

   ```sh
   uv run --no-sync python -c 'import json, os, sys; sys.path.insert(0, "apps/console/infra/tools"); import environments; e = os.environ["AIGP_ENV"]; v = environments.load(e)["bootstrap"]; v |= {"AigpEnvironmentName": e, "SharedUserPoolId": os.environ["SHARED_USER_POOL_ID"], "OperatorPrincipalArn": os.environ["OPERATOR_ROLE_ARN"], "NpGatewayKeyArn": os.environ["NP_GATEWAY_KEY_ARN"]}; print(json.dumps([{"ParameterKey": k, "ParameterValue": x} for k, x in v.items()]))' > build/$AIGP_ENV-bootstrap-parameters.json
   ```

3. Create the change set (tags from the tag policy, never typed by hand), review it, then
   execute and protect the stack. Every change must be `Add`: the boundary, seven roles,
   the table, the bucket and its policy, and nothing else.

   ```sh
   uv run --no-sync python apps/console/infra/tools/live_state.py stack-tags --environment $AIGP_ENV --capability bootstrap > build/$AIGP_ENV-bootstrap-tags.json
   aws cloudformation create-change-set --stack-name aigp-$AIGP_ENV-bootstrap --change-set-name aigp-$AIGP_ENV-bootstrap-1 \
     --change-set-type CREATE --template-body file://apps/console/infra/templates/demo-live-check-role.yaml \
     --parameters file://build/$AIGP_ENV-bootstrap-parameters.json --capabilities CAPABILITY_NAMED_IAM \
     --tags file://build/$AIGP_ENV-bootstrap-tags.json
   aws cloudformation describe-change-set --stack-name aigp-$AIGP_ENV-bootstrap --change-set-name aigp-$AIGP_ENV-bootstrap-1
   aws cloudformation execute-change-set --stack-name aigp-$AIGP_ENV-bootstrap --change-set-name aigp-$AIGP_ENV-bootstrap-1
   aws cloudformation wait stack-create-complete --stack-name aigp-$AIGP_ENV-bootstrap
   aws cloudformation update-termination-protection --stack-name aigp-$AIGP_ENV-bootstrap --enable-termination-protection
   aws cloudformation set-stack-policy --stack-name aigp-$AIGP_ENV-bootstrap \
     --stack-policy-body '{"Statement":[{"Effect":"Deny","Principal":"*","Action":["Update:Replace","Update:Delete"],"Resource":"*"},{"Effect":"Allow","Principal":"*","Action":"Update:Modify","Resource":"*"}]}'
   ```

4. Prove the deny. As `aigp-$AIGP_ENV-live-check`, simulate `cognito-idp:DeleteUserPool` on the
   pool ARN. Expected result: `explicitDeny`.

Success: outputs `LiveCheckRoleArn`, `BoundaryArn`, `IdentityServiceRoleArn`,
`ExecutorRoleArn`, `LiveLeaseTableName` and `EvidenceBucketName`.

Later changes to these two owner stacks never use raw `aws cloudformation`. They are the
stack steps `demo-gw-key` and `demo-bootstrap` with `executor = "owner"`:
`host.py stack-step --owner --environment $AIGP_ENV ... --step demo-bootstrap --inputs <file>`, then the same command
with `--approved-digest <digest>` (bootstrap doc, "Change the owner stacks").

### 5.7 The live-check profile

1. Write the AWS config file the tools read. Keep it under `.local-secrets/`; macOS cleans
   `/tmp`, and the doctor refuses a config under `/tmp`:

   ```sh
   uv run --no-sync python apps/console/infra/tools/demo_console.py aws-config --environment $AIGP_ENV > .local-secrets/$AIGP_ENV-aws-config
   ```

2. Edit its `[default]` section to your renewing source credential (IAM Identity Center or a
   `credential_process` helper). Set `role_session_name = dev1-<your-alias>` if you like.

3. Use it for every later step:

   ```sh
   export AWS_CONFIG_FILE=.local-secrets/$AIGP_ENV-aws-config AWS_PROFILE=aigp-$AIGP_ENV-live-check
   uv run --no-sync python apps/console/infra/tools/live_runner.py preflight --environment $AIGP_ENV
   ```

Success: every preflight line says `PASS`: caller is the live-check role, account, Region,
credentials outlive the slot, disk, DNS, tool versions, clean checkout, and the identity
drift check.

The live-check session is a chained role session, so IAM caps it at 1 hour whatever
`MaxSessionDuration` says. botocore renews it through the profile.

### 5.8 Account settings (optional)

Transaction Search (for `aws/spans` traces), IAM Access Analyzer analyzers and Bedrock
invocation logging are account-wide. The live runner refuses them until the matching
`[[account_settings]]` row of your environment (inherited from `demo.toml`) has its `before` value and `approval` filled in.
Transaction Search is needed for the `fallback`, `policy-session` and `e2e-trace` checks;
without spans those checks report `UNKNOWN`.

## 6. Deploy the Gateway foundation, the Console and the sibling stacks

Time: 1.5 to 2 hours for the Gateway window and two Console passes; 1 to 1.5 hours for the
sibling stacks and the image (runbook section 6).

Run everything in this section as `aigp-$AIGP_ENV-live-check`:

```sh
export AWS_CONFIG_FILE=.local-secrets/$AIGP_ENV-aws-config AWS_PROFILE=aigp-$AIGP_ENV-live-check
ACCT=111122223333; REGION=us-west-2
H="uv run --no-sync python apps/console/infra/tools/host.py"
COMMON="--environment $AIGP_ENV --account $ACCT --region $REGION --stack aigp-$AIGP_ENV-console"
APPROVALS=build/live/batch-1/approved-digests.json
INPUTS=build/live/batch-1/stack-inputs.json
RECEIPT=build/live/batch-1/gateway-bootstrap-receipt.json
mkdir -p build/live/batch-1
```

### 6.1 How every deploy works: plan, STOP, approve, re-run

Every stack goes through a CloudFormation change set first. The tool prints the resources
and a `Changes` digest, then stops with exit code 2:

```text
STOP: aigp-dev1-console is not approved. Review the changes above; once the owner approves, run this and re-run:
  uv run --no-sync python apps/console/infra/tools/host.py approve --environment dev1 ... --step demo-console --digest sha256:...
```

1. Read the printed changes. Look for `Remove` and replacements; a replacement not in the
   step's `allow_replacement` list is refused.
2. Run the printed `host.py approve` command. It writes the digest into
   `build/live/batch-1/approved-digests.json`. Never edit that file by hand; `approve`
   refuses a digest other than the latest plan's.
3. Re-run the same deploy command. The approved change set executes; an applied one comes
   back unchanged and is skipped.

`host.py` reads the complete change set, paging both the plain and the property-values
`DescribeChangeSet` calls and refusing when they disagree
(`describe_complete_change_set`).

### 6.2 The order

The groups below are the order.

**A. Preflight and drift** (5 minutes)

```sh
uv run --no-sync python apps/console/infra/tools/live_runner.py preflight --environment $AIGP_ENV
uv run --no-sync python apps/console/infra/tools/identity_snapshot.py drift --environment $AIGP_ENV --account $ACCT --region $REGION
```

**B. Console, first pass** (`demo-up-1`, 20 to 30 minutes). Plans `aigp-$AIGP_ENV-identity`,
`aigp-$AIGP_ENV-console-artifacts`, `aigp-$AIGP_ENV-console` and `aigp-$AIGP_ENV-console-reference`:

```sh
$H up $COMMON --approvals $APPROVALS
```

Approve each STOP and re-run. The approved re-run of the same change set reuses the plan pass's
passing live preflight. On the first pass `aigp-$AIGP_ENV-identity` comes back once more
with the CloudFront callback URL: a new digest to approve. Success: `aigp-$AIGP_ENV-console` is
`CREATE_COMPLETE` and the run ends with the post-deploy verify.

Now seed and publish the hub (step 8.1) before group C. The stack steps read the hub
control-set head from the register and the edition from the verified hub bundle; with no
head they fail closed.

**C. Gateway parameters and the disabled foundation** (10 minutes)

```sh
$H stack-step $COMMON --step demo-gw-foundation-disabled --approvals $APPROVALS
```

**D. The 15-minute bootstrap window** (steps 6 to 8 of the runbook). Write the receipt
right before the window, then run the three steps back to back. Steps refuse to start after
the receipt deadline:

```sh
$H gateway-bootstrap-receipt $COMMON --bootstrap-receipt $RECEIPT
$H stack-step $COMMON --step demo-gw-role-bootstrap      --approvals $APPROVALS --bootstrap-receipt $RECEIPT
$H stack-step $COMMON --step demo-gw-foundation-bootstrap --approvals $APPROVALS --bootstrap-receipt $RECEIPT
$H stack-step $COMMON --step demo-gw-role-pinned         --approvals $APPROVALS --bootstrap-receipt $RECEIPT
```

Each step stops for approval, so have the approve commands ready. If the window passes,
stop: a new bootstrap needs a new receipt and a new approval (runbook rollback table).
Success: Gateway `aigp-$AIGP_ENV-gw` exists with the policy engine in `ENFORCE` (the seeded edition).

**E. Approved configuration, interceptors and the ledger** (20 to 30 minutes)

```sh
$H approved-configuration $COMMON --step demo-approved-configuration --approvals $APPROVALS
uv run --no-sync python apps/console/infra/tools/live_state.py refresh --environment $AIGP_ENV
$H stack-inputs $COMMON --inputs $INPUTS --for-step demo-gw-interceptors
$H stack-step $COMMON --step demo-gw-interceptors --approvals $APPROVALS --inputs $INPUTS
$H stack-step $COMMON --step demo-gw-foundation-ledger --approvals $APPROVALS --bootstrap-receipt $RECEIPT
```

Then the three ledger follow-ups in the batch file (`demo-approved-configuration-ledger`,
`demo-gw-interceptors-ledger`, `demo-approved-configuration-pin`), each with the command line
shown there.

**F. Models and the final Gateway** (15 minutes)

```sh
$H stack-step $COMMON --step demo-gw-role-final       --approvals $APPROVALS --bootstrap-receipt $RECEIPT
$H stack-step $COMMON --step demo-gw-foundation-final --approvals $APPROVALS --bootstrap-receipt $RECEIPT
$H stack-step $COMMON --step demo-agent-registry      --approvals $APPROVALS
```

At the final stage the Gateway admits by scope and `token_use = access`, with no client
list; Cedar authorizes each client.

**G. Console, second pass** (`demo-up-2`, 15 minutes). It reads the Gateway URL, the policy
engine and the registry outputs:

```sh
$H up $COMMON --approvals $APPROVALS
```

**H. Sibling stacks** (30 to 45 minutes): `demo-source-bucket`, `demo-use-case-key-<id>`,
`demo-stage-service-role` (dev, then `-test` and `-prod`), `demo-test-call`,
`demo-ecr-repository`, `demo-hookup`, `demo-provisioning`, `demo-gateway-operator`,
`demo-budget-backstop`, `demo-bedrock-invocation-logging` and `demo-agentcore-data-events`.
Refresh their inputs first where the batch file does:

```sh
$H stack-inputs $COMMON --inputs $INPUTS --for-step demo-test-call
$H stack-inputs $COMMON --inputs $INPUTS --for-step demo-hookup
```


## 7. Sign in, create users and assign personas

Time: 20 minutes.

1. Create your owner user and put it in `console-identity-admin`. The pre-token trigger
   refuses a token ("Sign in could not be completed") unless the user has
   `custom:provider_tenant_id=aigp-console` and `custom:scope_refs` as a JSON list, and the
   tenant attribute is immutable. So set both at creation:

   ```sh
   aws cognito-idp admin-create-user --user-pool-id us-west-2_EXAMPLE --username you@example.com \
     --user-attributes Name=email,Value=you@example.com Name=email_verified,Value=true \
     Name=custom:provider_tenant_id,Value=aigp-console 'Name=custom:scope_refs,Value=[]'
   aws cognito-idp admin-add-user-to-group --user-pool-id us-west-2_EXAMPLE \
     --username you@example.com --group-name console-identity-admin
   ```

   A user created without the tenant cannot be repaired: delete and re-create it.

2. Open the Console URL:

   ```sh
   uv run --no-sync python apps/console/infra/tools/live_state.py get --environment $AIGP_ENV stacks.aigp-$AIGP_ENV-console.outputs.ConsoleUrl
   ```

   Sign in with the emailed temporary password and set a new one.

3. Create the four scripted test users in **Admin > Users > Create user**, one per
   persona, with the usernames you put in `demo.toml` `[demo_acceptance.users]`:

   | `demo_acceptance.users` key | Group |
   |---|---|
   | `preparer` | `console-operator` |
   | `operator` | `console-operator` |
   | `builder` | `console-builder` |
   | `controller` | `console-admin` |

   Admin > Users sets the two custom attributes for you. Sign in once with each, from a
   private window, and set the password.

4. Save each password in its file under `.local-secrets/` (for example
   `.local-secrets/demo-builder-password`). The tools read them from there and keep tokens in
   memory only.

Success: each user sees only its own persona menu. With the demo profile one operator may
approve its own request, and the approval records `off (demo)`. With the production profile
(section 11) the approver must be a second person, or the Console answers 403.

### 7.1 The Console menu and the use-case journey

The left menu groups pages by persona. Each persona sees only its own group; the super user sees every group.

Every page is boxed on a plain white background: each section is a box, collapsed by default, under an always-open
page summary. **Expand all** and **Collapse all** at the top of the page open or close every box; the choice is kept
for the browser session (`Boxes.tsx`). If a field or button named in a runbook is not visible, choose **Expand all**.

| Persona | Menu |
|---|---|
| Every persona | Console assistant (chat plus permission tasks), with search across every page |
| Control (`console-admin`) | Universal controls, Spokes, Spoke controls, Registry, Candidate reviews, History; Execute > Controls in action for Resume |
| Build (`console-builder`) | Build |
| Execute (`console-operator`) | Dashboard, Onboarding, Durable workflows (coming soon), Observability, Human review |
| Owner (`console-identity-admin`) | Users, Personas and spokes, Identity providers, Settings |

The Execute Dashboard (`/dashboard`) has one row of pills: Overview, Health, Usage, Cost, Blocked requests, Controls,
Models and routes, Inventory and Activities, plus links to Releases (`?tab=releases`) and Controls in action
(`?tab=controls`). Overview shows four headline figures (deployments needing attention, requests yesterday, estimated
cost yesterday, blocked requests in 24 h) and one card per section with one figure, a small chart and its freshness
(snapshot, daily or 24 h live). A card whose data the Overview does not read shows "Open to load". Open a card, or its
pill, for the section's boxes; **← Overview** goes back. `?dashboard=<section>` links still open each section
(`?dashboard=blocked` for Blocked requests). Blocked requests shows guardrail, max_tokens cap, tool, model access
(default deny) and request size (413) blocks per use case, and the latest 5 blocked requests with Refresh and Show more;
the caller shows when one use case is picked. The scope menu at the top right is the shell's use-case search: a use
case picked there stays picked on Observability, Controls in action and Human review, and the other way round.

A new use case goes through these steps. Stages are UAT and Prod; UAT is the builder's job before step 4.

| # | Who | Where | What happens |
|---|---|---|---|
| 1 | Builder | Build > New build > New use case | Clicks Create use case (Name and Owner are prefilled): creates the use case record and its one permission, and starts an empty settings draft. |
| 2 | (automatic) | Build > New use case | Create use case also makes the use case's Gateway caller (Cognito app) client in the shared pool and its Token Vault provider. |
| 3 | Controller (optional) | Control > Spoke controls | Tightens the hub for this use case's spoke. The save is a new signed spoke control-set version and applies at once; Live on the Gateway reads it back. |
| 4 | Builder | Build > New build | Defines the build and what it needs (tools, models, `max_tokens`, RPM, TPM, target), and picks an existing model route or suggests a new one. "Controls that apply" shows the layered values, the rendered Cedar and rate entries, and each hub or spoke forbid or cap that would deny a need. Then "UAT passed" and Submit both artifacts (one submit). |
| 5 | Controller (not the builder in prod) | Control > Candidate reviews | One row per use case; Open checks shows its record changes and build checks together. Reads the rendered Cedar diff against live and the LOG_ONLY findings, then approves or sends back. Each model route shows as pre-approved or new. The approval names two digests: the settings artifact and the CloudFormation template. For a new use case the same approval also approves its use-case record; there is no separate record approval. |
| 6a | (automatic) | Execute > Onboarding | The candidate shows as "Allowed to deploy" with both approved artifacts and their digests. |
| 6b | Executor | Execute > Onboarding > Deploy approved stack | Clicks "Create change set" and reviews it, then "Execute and verify": the stack (and an approved new model route), the settings run and its read-back. Long steps show live progress. Deploy shows one tile per stack resource, grouped by AWS service, with "needs" arrows read from the approved template. Settings run shows one tile per Cedar policy and rate limit, and Check it's live one tile per check row. Click a tile to open its side panel: status, needs and needed by, timeline, the failure reason, Open in AWS or a log link, and Show raw events. |
| 6c | (automatic) | Execute > Onboarding | Check it's live runs as the last step of Execute and verify and re-checks telemetry by itself. The use case is live when every row passes; UNKNOWN counts as a fail, and cost pending is a warning (the `cost-measured` row passes once the hourly cost rollup has priced the use case's usage). The older "Check it's live (stack only)" button stays on the old onboarding table. |
| 7 | Operator, Controller, all | Dashboard, Human review, Observability | Pause, drain, disable a tool (each a Cedar forbid, pending until it reads back ACTIVE) and roll back to an earlier approved artifact; resume after an automatic pause (Control only); watch policy decisions and throttles. "Blocked by policy (24 hours)" also counts the use case's own Execute forbids (pause, drain, a disabled tool) as tool rows. |

Step by step: [onboard a use case](runbooks/onboard-a-use-case.md). Steps 6a to 7 are in the
executor runbook; the deploy round is the
[aigp deploy runbook](runbooks/aigp-deploy.md). A route whose lane has not landed shows "unavailable" with the
reason, never sample or zero values.

**Console agents at each step.** Each step runs its agent inline in an agent panel, beside the deterministic result:
registry_search when you define a build, contradiction_check on Controls that apply and Spoke edit, iam_review after
Submit and on Onboarding, policy_drafting on Spoke edit, build_review and evidence_review on Candidate reviews,
deployment_planning on Onboarding, and observability_triage on a failed Check it's live row and after a pause. The
panel carries the agent name and an "AI agent" badge, shows each step it takes (the tool and the records it reads),
writes the answer as it streams, then shows the answer, reason, recommendations, citations (dropped ones flagged),
model, prompt version, duration and trace link. Agents are advisory: the check decides. If an agent fails, the panel
says "Advice unavailable" and the step goes on. A finished answer is reused when you reopen the step with the same
input. Only the Assistant chat stays free-form.

**Model routes.** The hub has one routes stack (`model-routes.yaml`); each route is a Gateway inference target. A
new route is approved with the candidate and created by Execute and verify before the settings run. Each use case
gets its own model profile on its route (up to 4 use cases per route in the demo), created by the same Create change
set step; the daily cost view counts its tokens through it. Each use case gets a Cedar permit for its route and a
`max_tokens` forbid; a route carries no model-ID forbid. `models.allowed` (hub, spoke or use case) is checked on the
route's model at Build and in Control's `model-route` row, never as Cedar: the route sees the use case's profile ARN,
not a model ID. The hub picks the models: `models.primary` is Build's default for a new route, and `models.fallback`
is every use case's fallback. Each use case also gets its own fallback profile and one Gateway rule that falls back
to it on the hub `models.model_fallback` triggers (status codes, errors, first-byte timeout, circuit breaker). A
change to those hub values reaches live when the owner runs the `demo-model-routes` step again. The daily cost view
prices fallback tokens at the fallback model's price.

**Registry record design.** Control owns what a use case's Agent Registry record must look like: an allowed record
type (`registry.allowed_record_kinds`), a name prefix (`registry.record.name_prefix`, `{use_case}` is the use-case
ID), the required record fields (`registry.record.required_fields`; a spoke or use case may only add) and the
registry's required custom metadata (`agent-registry.yaml`), with `customMetadata.use_case` equal to the use case.
Control's candidate check has a `registry-record-design` row: met passes, missing or unknown fails, so the candidate
is approved only when its record meets the design.

**Hashes and control edits.** Digests sit behind "Show hash". Hub or spoke controls are edited on one screen per
level, with one save across every box. Each save is a new signed control-set version with its audit event. Control >
History lists the hub's control-set events in its **Hub** box ("Control-set events (N), newest first") and, for the use
case picked in the Use cases bar, every save, approval and run of that use case's settings.

**The Console assistant's permit.** Under ENFORCE, the assistant's calls to a use case's agent would hit the default
deny. Each use case's rendered Cedar (Build > Controls that apply > Rendered Cedar) carries one permit for the
assistant on that use case's own Runtime target, never on its model route. The permit matches the `client_id`
principal tag of the assistant's Console client, not the principal ID, because a user token's principal ID is the
user (`native_settings.py`).

**Change a use case.** Every change, also a change to the agent code only, is a new generation: a new use-case id
under the same display name, through Build > Control > Execute. Build > Your builds > **Use cases and generations**
has **New generation** (New build pre-filled from the current generation) and **Retire** on an older live generation.
Retire deletes that generation's stack and keeps its record as `retired`, with its audit and cost rows. The template's
DeletionPolicy decides which resources survive Retire; the new generation reuses kept resources through stack
parameters (runbooks/onboard-a-use-case.md, "Change a use case").

**Delete a use case.** `uv run --no-sync python -m apps.console.infra.tools.aigp_deploy delete-use-case --use-case
use-case:<id> --environment $AIGP_ENV` runs as the owner. It prints the plan, asks for the use-case ref typed back,
deletes in order, reads each item back and keeps the use case's audit chain.

## 8. Onboard the sample use case

Time: about 60 minutes, most of it the use case's stack deploy.

AIGP starts with no use case. The sample is `simple-rag`: one Strands agent on AgentCore Runtime and one Bedrock
managed Knowledge Base ([farzamf-git/simple-rag](https://github.com/farzamf-git/simple-rag)). New kits start from
[farzamf-git/aigp-kit-template](https://github.com/farzamf-git/aigp-kit-template).

### 8.1 Publish the Control hub

Seed the hub control set once, then publish it as the next signed hub bundle (you ran this once after the Console
first pass, section 6.2):

```sh
uv run --no-sync python apps/console/infra/tools/demo_console.py seed-hub --environment $AIGP_ENV
uv run --no-sync python -m apps.console.infra.tools.aigp_deploy seed --environment $AIGP_ENV
```

`seed-hub` saves the next hub control-set version from `control_seed.json`. It only fills fields the head does not
set yet; a value already in the set (such as `rate.rpm`, or any value the Controller saved) is kept. The save is
signed and audited, and the head is recorded in the live-state register. `--edition demo|production` picks the
seed's edition; the default is the `mode` in `production/hardening.toml`. After this the live system never reads
the seed.

`seed` publishes the hub control-set head as the next signed hub bundle (`aigp.control-bundle.v2`). A later runtime
value change is only a Control edit (section 10.7): it applies at once. A change to a hub-only value that a deploy
reads (the edition, such as `deployment.edition.policy_engine_mode`) also needs `seed` and a deploy of the stack
that reads it. Spokes publish no bundle.

### 8.2 Build, approve and deploy the use case

Follow the [onboard a use case runbook](runbooks/onboard-a-use-case.md). In short:

1. Build the kit's code zip on your computer:

   ```sh
   git clone https://github.com/farzamf-git/simple-rag.git && cd simple-rag
   ./scripts/build_package.sh
   ```

2. The Builder creates the use case in the Console and uploads the zip.
3. The Controller approves the candidate.
4. The Executor opens **Execute > Onboarding**: **Create change set**, then **Execute and verify**, which ends with
   "Check it's live".

## 9. Check the deploy

The post-deploy smoke (`host.py up` and `stack-step`) makes one governed call to the deployed sample agent as the
builder test user, then reads every read route once. It prints one `SMOKE PASS`, `SMOKE FAIL` or `SMOKE UNKNOWN`
line. A missed answer is `UNKNOWN`, never a pass.

## 10. Day-2 operations

### 10.1 Check health first

Use the shell variables from section 6 (`H`, `COMMON`, `INPUTS`, `APPROVALS`, `RECEIPT`).

```sh
$H control-delivery $COMMON
```

`control-delivery` prints one `REPORT` line per hop (for example `5-gateway-head`,
`9-versions`, `11-dead-letters`, `12-console-siblings`) and exits 3 when a blocking family
fails. Time: 2 to 5 minutes.

### 10.2 Pause, drain and disable a tool

On Dashboard > Controls in action, each use case has Pause, Drain and Disable tool. Each is a Cedar forbid that the
Console writes directly on the policy engine; it never waits on an AppConfig deployment. The Traffic column shows
Pending until `GET /v1/execute/native/pause` reads the forbid back ACTIVE, then Paused; an unread state is Unknown.
After a change the forbid can show `UPDATING` for about a minute; wait for it to settle before you call it failed.
All three need `execute:resilience` on the use case.

### 10.3 Rollback

| What | How |
|---|---|
| A use case's settings to v<N-1> | Dashboard > Controls in action > Roll back to v<N-1> (`POST /v1/execute/native/rollback`): runs the v<N-1> approved settings artifact and reads it back. Redeploy the v<N-1> stack from Onboarding, then Check it's live |
| `aigp-$AIGP_ENV-console`, `aigp-$AIGP_ENV-gw-interceptors`, `aigp-$AIGP_ENV-hookup`, `aigp-$AIGP_ENV-budget-backstop` | Execute the previous change set |
| Key, foundation, execution role, source bucket, bootstrap stack | Never delete. Fix forward with a new reviewed change set. On `UPDATE_ROLLBACK_FAILED`, run `ContinueUpdateRollback` with a listed skip |

Source: runbook section 5 and enterprise-console.md.

### 10.4 Roll the sibling stacks after a Console deploy

`host.py up` deploys only the Console stack. It records the new component artifacts
(`artifacts.console-lambda`, `artifacts.gateway-interceptors`, `artifacts.hookup-task`) but
does not roll the stacks that run them: `demo-gw-interceptors`, `demo-hookup`, `demo-test-call`,
`demo-provisioning` and `demo-gateway-operator`. After any Console deploy that changed shared
code, run:

run `stack-step` for each stale stack.
It skips every stack whose artifact pin did not change, then checks each Lambda's
`CodeSha256`.

The skew check is hop `12-console-siblings` of `control-delivery`: it names each stale stack
and its roll. It reports in demo and blocks in production
([preflight-modes.yaml](../apps/console/infra/iam-catalog/preflight-modes.yaml),
`console_siblings`). Time: 15 to 30 minutes.

For web-only changes use `build_bundle.py --web-only`, then `$H web $COMMON`, or run
`aigp_deploy web`; it updates no stack. For a Console change alone, run `aigp_deploy up --only console`
(the Console pass, no other stack step). The [deploy runbook](runbooks/aigp-deploy.md) lists what
these commands refuse and print.

### 10.5 Logs and traces

| Where | What |
|---|---|
| Console, Observe > platform logs (`GET /v1/observe/platform/logs`) | Logs and traces across use cases in your `fleet:read` scope, up to 24 hours. The Logs tab's "Blocked only" toggle (`blocked_only=true`, a live read) shows only requests the Gateway denied (model access, guardrail, tool). With one use case picked and `execute:read` on it, each blocked row shows the caller: the Gateway token's username, else its `sub` (for a client_credentials token, the app client ID), else "Unknown" |
| `/aws/lambda/aigp-$AIGP_ENV-console-api`, `/aws/lambda/aigp-$AIGP_ENV-console-worker` | Console API and worker |
| `/aws/lambda/<console stack>-control-bundle-outbox` | The outbox that builds the Gateway head |
| `/aws/vendedlogs/bedrock-agentcore/` | Gateway and Runtime `APPLICATION_LOGS`, including policy decisions |
| `aws/spans` (Transaction Search) | Gateway and Runtime spans; the acceptance checks read them |
| `/aigp/` | Log groups AIGP names, such as the use cases' tool logs |

Those prefixes are `ConversationLogPrefixes` in `demo.toml`. The refusal codes are in
[error-table.md](error-table.md). AWS errors pass through unchanged, with
their request ID.

### 10.6 Rebuild the Gateway head

When the alarm `ControlBundleOutboxDeadLetterAlarm` fires or hop `11-dead-letters` fails,
read the outbox log for the cause, fix it, then:

```sh
$H rebuild-head $COMMON
$H control-delivery $COMMON
```

It prints `{"gateway_head": "deployed"}` or `{"gateway_head": "unchanged"}` and is safe to run
more than once (runbook, "Rebuild the Gateway head").

### 10.7 Controls in the control store

Control edits never create a hub bundle version. Each save (`POST /v1/control/control-sets`, level hub, spoke or use
case) is a control-set version signed with the Control signing key, audited, listed in Control > History, and applied
at runtime. With the interceptor overrides path, it goes through the Gateway overrides document. On native enforcement
(the demo), the save re-renders the settings of every use case under that level and runs each settings run, which
writes the Gateway rate limits and Cedar (`propagate` in `native_settings.py`); a rate change usually applies within
about a minute. Hub-only values that a deploy reads come from the signed hub bundle: publish with `aigp_deploy seed`,
then deploy the stack that reads them.

The hub control set owns every control: 87 fields seeded from `control_seed.json` plus the 4 rate, tool and budget
fields the editor always lists (91). A spoke or a use case may set 15 of them. The Gateway verifies every set and refuses every call (503 `CONTROL_BUNDLE_INVALID`) on an
unsigned or altered one. A spoke or a use case may only tighten the level above (409 `CONTROL_SET_LOOSENS`
otherwise). `GET /v1/control/layers?scope_ref=use-case:<id>` shows hub, spoke, use case and the value in effect per
field.

| Field | What it does | Over the limit or broken | Status |
|---|---|---|---|
| `rate.requests_per_minute`, `rate.tokens_per_minute` | RPM and TPM per use case, one-minute windows shared by every interceptor; metrics `Requests` and `Tokens` for the Dashboard | 429 `ADMISSION_DENIED` | Built |
| `context.function_arn`, `context.function_sha256` | An `aigp-<env>-ctx-*` Lambda version that shapes the `context` argument of tool calls | An error or timeout refuses the call | Built |
| `contract.allowed_versions` | The MCP protocol versions a caller may use | 403 `ADMISSION_DENIED` | Built |
| `guardrails.lambdas` | `aigp-<env>-guard-*` Lambdas checked on every request and response; a lower level only adds | A block, error or timeout refuses the call | Built |
| `budget.monthly_use_case_usd` | Monthly budget per use case; unset is unknown and never pauses | Automatic pause until Control resumes | Built |
| `registry.allowed_record_kinds` | The Agent Registry record types a search may show | Other kinds are hidden | Built |

Fields a spoke or a use case may set (`TIGHTENABLE` in `control_sets.py`; every other field is hub-only, 422):

| Field | Tighter means | Where it is enforced |
|---|---|---|
| `rate.rpm`, `rate.tpm`, `max_tokens`, `models.allowed`, `tools.allowed` | lower, or a subset | the use case's rendered Cedar and rate entries. The hub's `max_tokens` is also the bundle's `model_request.max_tokens`; the use case's cap is the lowest of Build's need, the model route's cap and every level's `max_tokens`. |
| `rate.hub_tpm` | lower | the hub-wide TPM rate entry (`rl-hub-tpm`), rendered by a hub save |
| `guardrails.prompt_attack.threshold`, `guardrails.content_filter.threshold` | lower (a score 0 to 1) | a Cedar forbid in the use case's rendered settings that denies an input scoring above it |
| `budget.monthly_use_case_usd` | lower | the automatic pause; Check it's live row `budget-in-effect` |
| `observability.retention_days` | higher (a minimum) | the use case's stack parameter `LogRetentionDays` at deploy, rounded up to a CloudWatch value; row `retention-in-effect` |
| `guardrails.guardrail.prompt_attack_input_strength`, `guardrails.guardrail.content_filter_strength` | up the order `NONE < LOW < MEDIUM < HIGH` | the use case's own Guardrail at deploy (a stronger strength makes a new numbered version) |
| `guardrails.enabled` | on stays on | the Cedar `guard_in_*` rules in the use case's rendered settings |
| `guardrails.lambdas` | only added | the Gateway's guard chain |
| `gateway.model_request.system_chars`, `.history_turns`, `.history_turn_chars`, `.request_turn_chars` | lower | the size interceptor on every model route call: the settings publish writes the values in effect per client to the AppConfig `limits` profile (step A3, no redeploy); over a limit is 413 `MODEL_REQUEST_TOO_LARGE: <field>`, logged in `/aws/lambda/aigp-<env>-gw-size`. Cedar cannot measure text, so these are not policies. |

Hub-only `observability.policy_logs.enabled` (seeded `true`): the Gateway writes its request and policy decision logs
(`APPLICATION_LOGS`) to CloudWatch Logs. The foundation step reads it (`hub:policy_logs.enabled`), so a change applies
at the next `demo-gw-foundation` deploy; `false` removes the log source and delivery, traces stay.

Use-case values: Build proposes them in **Proposed use-case control values** (Build > Rendered Cedar). The
Controller's candidate approval saves them as the use case's control set. After that only Control edits them.

A field no level sets is not enforced. When a control blocks or pauses the AIGP assistant during a live run, switch
that control off in the control store, fix the cause, then switch it back on.

## 11. Switch to the production profile

Time: 30 minutes to switch and test; the redeploy is a full round (1 to 2 hours).

1. Switch and commit:

   ```sh
   production/switch.sh production
   git commit -am "Switch dev1 to the production profile"
   ```

2. Re-run the tests and the gate. Nothing is skipped now:

   ```sh
   uv run --no-sync pytest -q
   python3 tools/local_ci.py --output "$HOME/aigp-validation/prod-1"
   ```

3. Redeploy after step 4. `host.py` passes the verified hub head's edition values (`Retain`,
   point-in-time recovery, versioning, 30-day logs, `HardeningMode = production`) to the Console stack. It refuses to
   lower `DataDeletionPolicy`, `NamedDataDeletionPolicy`, `PointInTimeRecovery` or
   `TableDeletionProtection` on an existing stack.

   ```sh
   $H up $COMMON --approvals $APPROVALS
   ```

4. Save the production edition into the hub control set, then publish a new hub version
   (as in step 8.1). On a new account, `demo_console.py seed-hub --environment $AIGP_ENV
   --edition production` seeds it. On a hub that is already seeded, the seed changes nothing
   (it only fills unset fields): the Controller sets each `deployment.edition.*` field to its
   production value (`control_seed.json` `editions.production` lists them) in the Console hub
   editor and saves. Then run `hub-publish`. `hub-publish` signs the head's `deployment.edition.*` values into the
   bundle's `edition`; stack steps and hook-up requests
   read the edition from the verified head only, so the production profile's own
   `policy_engine_mode = "ENFORCE"` now applies,
   and the ENFORCE readiness below must pass first.

What changes at run time ([production-hardening.md](production-hardening.md)):

| Value | Demo | Production |
|---|---|---|
| `iam_analysis` | `report` | `block` |
| `separation_of_duties` | `false` | `true`: you need a second operator and a second controller |
| `use_case_approvers` | `1` | `2` |
| `model_fault_injection` | `on` | `off`: a hub with a fallback drill is refused (`FallbackDrillRefused`) |
| `sdk_release` | `signed-candidate` | `published`: hosting needs a published SDK with receipt and attestation, and `build/release/codeartifact-outputs.json` |
| `onboarding_window_hours` | `8` | `4` |

Before `ENFORCE`, every Gateway target and every principal and action seen in the last 7 days
needs an `ACTIVE` permit, and the shadow deny metrics must sum to 0. Follow the runbook
section "Switch the demo Gateway to ENFORCE". The open production items are listed in
[production-hardening.md](production-hardening.md), Remaining for production.

## 12. Teardown and costs

Time: 30 to 60 minutes; KMS keys wait 30 days before deletion.

1. See the plan first. It is read-only:

   ```sh
   $H teardown-plan $COMMON
   $H teardown-plan $COMMON --use-case use-case:<id>
   ```

2. Remove the use case: every stage stack, then its one key stack (30-day pending window).
   The key stack goes only when no stage stack is left:

   ```sh
   $H down $COMMON --use-case use-case:<id>
   ```

3. Remove the stateless stacks (`aigp-$AIGP_ENV-console-reference`, `aigp-$AIGP_ENV-console`,
   `aigp-$AIGP_ENV-identity`, consumers first) and their SSM outputs:

   ```sh
   $H down $COMMON
   ```

   It writes `demo-teardown-receipt.json` in the bundle folder.

4. What `down` never removes: `aigp-$AIGP_ENV-bootstrap`, the Gateway key, foundation and execution
   role, the source bucket and the Cognito pool. These are retained on purpose; removing
   them is a separate guarded owner step. Demo buckets with `Delete` must be emptied before
   their stack is deleted.

   To remove all of it at once (everything except the shared Cognito pool and its users), use the
   full teardown: `$H teardown-plan $COMMON --everything`, then
   `$H down $COMMON --everything --execute --confirm $AIGP_ENV:<digest>`. Runbook:
   Full teardown of an environment.

5. Undo the account settings you turned on, using each `[[account_settings]]` row's
   `x9_action`.

Costs stop when the stacks are gone, except for retained resources: KMS keys until deletion,
retained buckets and tables, and log groups until their retention ends.

## 13. Troubleshooting

Each entry gives the message you see, the cause and the fix. Most come from live runs in this
project.

### 13.1 Credentials expire or the source credential hangs (SSO or credential_process)

- **Message:** `credentials: expiry is unknown`.
  **Cause:** exported static or session keys. **Fix:** use the role profile from step 5.7.
- **Message:** a `CredentialTimeout` refusal naming the profile, or `credential_process is
  most likely waiting on its session: renew your SSO or credential_process session`.
  **Cause:** the source credential is waiting on a sign-in. The check is bounded by
  `credential_timeout_seconds` (60). **Fix:** renew your SSO or credential_process session
  (for example `aws sso login` for IAM Identity Center), then retry.
- **Optional hints:** `.local-secrets/credential-hints.toml` (git-ignored, demo.toml
  `[live_runner.doctor] credential_hints`) names your own sign-in tool: `process` (the
  credential_process program), `renew` (the command the fix line suggests), `error_patterns`
  (error words that mean its session lapsed), and `session_file` plus `session_cookie` (a
  Netscape cookie file whose expiry must outlive the run; the doctor's `credential-session`
  check). Without the file only the generic checks above run.
- **Message:** an `aws-config` doctor line saying the file `is under /tmp, which the OS cleans`.
  **Fix:** keep the config in `.local-secrets/demo-aws-config`.
- **Limit:** a chained live-check session lasts at most 1 hour; `AssumeRole` with
  `DurationSeconds` above 3600 fails. Use the profile so botocore renews it.

### 13.2 Stale register

- **Message:** `<path> was observed at <time>, more than 12:00:00 ago; run live_state.py refresh --environment $AIGP_ENV`.
  **Cause:** the live-state register (`build/live/demo/live-state.json`) holds an old read.
  **Fix:**

  ```sh
  uv run --no-sync python apps/console/infra/tools/live_state.py refresh --environment $AIGP_ENV
  ```

  It sends only Describe, List and Get calls. Deploying commands refresh it themselves;
  read-only ones may reuse a refresh up to `register_reuse_minutes` (5) old.
- **Related:** `stack-step` refuses an inputs file whose code pin differs from the register.
  Run `host.py stack-inputs ... --for-step <step>` to refresh that step's inputs.

### 13.3 The stale-bundle refusal

- **Message:** `STOP: Bundle built from <a> is stale at <b>...; rebuild the bundle: ...`, or a
  `StaleSdkCandidate` error.
  **Cause:** a component's sources or the SDK changed since the bundle or the signed candidate
  was built. A candidate cut before an SDK merge ships the old SDK.
  **Fix:** commit or stash your changes and re-run; `up`, `round` and `stack-step` rebuild the
  candidate and bundle at HEAD themselves. By hand:
  `uv run --no-sync python apps/console/infra/tools/build_bundle.py --rebuild --environment $AIGP_ENV`.
- **Message:** `STOP: the round pin is stale and the checkout has changes, so no rebuild at HEAD`.
  **Fix:** commit or stash, then re-run.

### 13.4 Console `up` did not roll the siblings

- **Symptom:** after a Console deploy, a sibling stack still runs old code.
  **Cause:** `up` rolls only the Console stack.
  **Signal:** `control-delivery` hop `12-console-siblings` names each stale stack.
  **Fix:** `host.py stack-step` for each stale stack (section 10.4).
- **Message:** `Missing artifacts.gateway-interceptors`.
  **Cause:** a coded step ran before a Console `up` recorded the per-component artifacts.
  **Fix:** run Console `up` first, then the step.

### 13.5 The policy engine is `UPDATING` or stuck

- **Symptom:** after a restore, the answer still lists the target as blocking while the engine
  shows its forbid `UPDATING` towards `LOG_ONLY`.
  **Cause:** Cedar `UpdatePolicy` settles in about a minute. **Fix:** wait.
- **Symptom:** every new temporal policy fails with "An internal error occurred during
  creation", even after undoing changes.
  **Cause:** the attached engine reached a state that refused every new
  temporal policy; a fresh engine with the same rules worked. **Fix:** move to a new engine:
  set a new `PolicyEngineName` in `[gateway.foundation]`, deploy `demo-gw-foundation-final`,
  then run `$H rotate-receipt-engine $COMMON --bootstrap-receipt $RECEIPT`
  (read-only on AWS) and deploy `demo-gw-role-final` and `demo-gw-foundation-final`. Without the
  rotation `demo-gw-role-final` refuses with `Policy engine differs from receipt`.

### 13.6 AgentCore Policy throttling (5 TPS)

- **Message:** `POST /v1/execute/pause` answers 429 `ThrottlingException`.
  **Cause:** `GetPolicy` allows 5 transactions per second per account and is not adjustable;
  back-to-back pause and restore writes read one policy at a time. **What the code does:** the
  Console retries throttling only, at most 3 attempts with 1 s and 2 s backoff inside 6 s, and
  passes the last throttle through with the AWS request ID. Policies now converge from
  `ListPolicies` pages. **Fix:** space out pause and restore writes by a few seconds and retry
  the one request.

### 13.7 Release approve answers 409 from an old hook-up request

- **Symptom:** in the hosted journey, `evidence/approve` answers 200 and the candidate
  Approve answers 409.
  **Cause:** after a 200 evidence approve, a 409 is a moved bundle head, or the Agent Registry
  refusing records that are no longer `PENDING_APPROVAL` because they belong to an older kit's
  request (for example attempt `<id>-dev-45`).

### 13.8 Other errors seen live

| Message | Cause | Fix |
|---|---|---|
| "Sign in could not be completed" | The user lacks `custom:provider_tenant_id` or `custom:scope_refs` | Delete and re-create the user with both (section 7) |
| 409 `client_version_mismatch` for 1 to 3 minutes | A configuration-only change before the v2 Gateway head | Wait; with `GatewayHeadSchema = "v2"` it no longer happens |
| 503 `control_state_stale` | The Gateway head's pin differs from the interceptor's loaded configuration | Fails closed until the next call builds the right host; check hop `9-versions` |
| 409 `GATEWAY_OVERRIDES_SCHEMA_V1` on a budget cap | The Console still writes v1 overrides | Set `GatewayOverridesSchema = "v2"` after the interceptors read v2 (runbook 11a) |
| A template over 51,200 bytes refused | `--template-body` limit | Use `--template-url` (S3); `host.py` owner steps do this for you |
| `NoSuchEntity` or `AccessDenied` from `hookup_learning.py start` | The `aigp-$AIGP_ENV-access-analyzer` role does not exist yet | Expected until that role is deployed; the error passes through unchanged |

### 13.9 When something fails twice

Stop retrying. Read the receipt under `build/live/`, the stack events and the log group for
the failing request ID. Never retry a failed apply blindly, and never widen a role to get
past a denial: fix the cause, then plan again.
