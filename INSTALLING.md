# Install and run AIGP

This guide starts from a computer with nothing set up. Follow the steps in
order. Steps 1 to 5 run the Console on your computer with no AWS account.
Steps 6 to 9 deploy AIGP to your own AWS account.

Run every command from the repository folder unless a step says otherwise.
Text in angle brackets, such as `<ACCOUNT_ID>`, is a value you fill in. The
[user manual](docs/user-manual.md) has the detail behind each step.

## 1. Get the tools

| Tool | Version | Check with |
|---|---|---|
| Git | 2.30 or later | `git --version` |
| uv (Python package manager) | 0.4 or later | `uv --version` |
| Python | 3.12 or later (uv downloads it if it is missing) | `python3 --version` |
| Node.js and npm | Node.js 24 or later | `node --version` |

- uv: see <https://docs.astral.sh/uv/>.
- Node.js: see <https://nodejs.org/>. npm comes with it.

For steps 6 to 9 you also need the AWS tools in step 6. The full local gate
also needs Gitleaks, cfn-guard and Go; see
[user manual, section 2.3](docs/user-manual.md#23-tools).

## 2. Get the code

```sh
git clone https://github.com/farzamf-git/aigp-platform.git
cd aigp-platform
```

You should see `README.md`, `INSTALLING.md`, `sdk/`, `apps/` and `blueprints/`.

## 3. Install the Python side

```sh
uv sync --frozen
```

This creates `.venv` and installs the three SDKs (`aigp-runtime`,
`aigp-delivery`, `aigp-testing`) and the Console API from the frozen lock
file, with every extra. It ends without errors.

## 4. Install the UI

```sh
npm --prefix apps/console/web ci
```

You should see `added ... packages`.

## 5. Try it locally

You need two terminals, both in the repository folder.

1. In the first terminal, start the API in development mode:

   ```sh
   AIGP_CONSOLE_AUTH_MODE=development uv run --frozen --no-sync aigp-console-api
   ```

   You should see `Uvicorn running on http://127.0.0.1:8080`. The API refuses
   to start without `AIGP_CONSOLE_AUTH_MODE`. `AIGP_CONSOLE_PORT` changes the
   port.

2. In the second terminal, start the UI:

   ```sh
   npm --prefix apps/console/web run dev -- --host 127.0.0.1
   ```

   You should see `Local:   http://127.0.0.1:5173/`. The UI sends `/v1` and
   `/healthz` to the API on port 8080.

3. Check that the API answers:

   ```sh
   curl http://127.0.0.1:8080/healthz
   ```

   You should see `{"status":"ok"}`.

4. Open <http://127.0.0.1:5173/>. You are signed in with every persona.

Development mode trusts the `X-AIGP-*` request headers, so keep both servers
on `127.0.0.1`. The API refuses development mode inside AWS Lambda. The local
Console has no AWS resources behind it: deploys, model calls, dashboards and
costs need the AWS deploy. To stop, press Ctrl+C in each terminal.

## 6. Prepare your AWS account

Your deployment is a named environment, for example `dev1`. Every tool takes
`--environment <name>` and names its stacks, roles and resources
`aigp-<name>-...`. In the commands below, set the name once per shell:

```sh
export AIGP_ENV=<name>
```

You need:

1. An AWS account and the AWS CLI v2. Check with
   `aws sts get-caller-identity`.
2. An owner profile with admin rights. You use it only for the one-time
   bootstrap and for teardown. Every other step runs as the live-check role
   `aigp-<name>-live-check`, which the bootstrap creates.
3. A source credential that renews itself: IAM Identity Center (`sso`) or a
   `credential_process` helper. Static keys and exported `AWS_SESSION_TOKEN`
   values fail the preflight.
4. Amazon Bedrock model access in your Region for the hub models. The seed
   ([`control_seed.json`](apps/console/infra/tools/control_seed.json)) sets
   `models.primary` to `us.anthropic.claude-haiku-5-5` and `models.fallback`
   to `us.anthropic.claude-opus-5-5`.
5. Docker or Finch for arm64 builds (the sample agent's Runtime image), and
   Google Chrome (the scripted sign-in uses Playwright).
6. A Cognito user pool with a hosted UI domain. AIGP never creates its own
   pool. To create one, follow
   [user manual, section 5.4](docs/user-manual.md#54-create-the-shared-cognito-pool).
7. Your environment file. Copy the template and replace every placeholder
   (account, Region, pool domain, signing key fingerprint, approver email, test
   users). The loader refuses the file until every value is set:

   ```sh
   cp apps/console/infra/config/example.toml apps/console/infra/config/$AIGP_ENV.toml
   ```

   Each key is explained in [user manual, section 4](docs/user-manual.md#4-create-your-environment-config).
   Commit the file: every live step refuses a dirty checkout.
8. The AWS config file the tools read, and your own role ARN for the bootstrap:

   ```sh
   mkdir -p .local-secrets build/live/$AIGP_ENV
   uv run --no-sync python -m apps.console.infra.tools.demo_console aws-config \
     --environment $AIGP_ENV > .local-secrets/$AIGP_ENV-aws-config
   echo '{"demo-bootstrap": {"OperatorPrincipalArn": "<your role ARN>"}}' \
     > build/live/$AIGP_ENV/stack-inputs.json
   ```

   The generated file has a `[default]` section with your Region and a
   `[profile aigp-<name>-live-check]` section that assumes the live-check role
   from `default`. Add your source credential (`sso_*` settings or
   `credential_process`) to `[default]`, and add your owner profile to the
   same file: step 7 sets `AWS_CONFIG_FILE` to it.

## What the deploy creates and the permissions it needs

The templates are in `apps/console/infra/templates/`. The stack steps and their
order are in `apps/console/infra/config/demo.toml`, which every environment
inherits.

### Stacks

| Stack | What it owns | Created by |
|---|---|---|
| `aigp-packages` | CodeArtifact domain `aigp` and the release signing key | `owner` |
| `aigp-<name>-gw-key` | The Gateway KMS key | `owner` |
| `aigp-<name>-bootstrap` | The live-check, identity service and executor roles, the permissions boundary, a lease table and the evidence bucket | `owner` |
| `aigp-<name>-identity` | The Console's app clients and resource server in your pool, and 2 AgentCore OAuth2 credential providers | `up` |
| `aigp-<name>-console` | The Console: CloudFront, HTTP API, Lambda functions, DynamoDB, SQS, EventBridge, AppConfig, alarms and keys | `up` |
| `aigp-<name>-control-guardrail` | The hub Bedrock guardrail and its version | `up` |
| `aigp-<name>-size-interceptor` | The request size check (Lambda) | `up` |
| `aigp-<name>-gw-execution-role` | The role the Gateway signs model calls with | `up` |
| `aigp-<name>-gw-foundation` | The AgentCore Gateway, its policy engine, rate limit, settings (AppConfig) and log deliveries | `up` |
| `aigp-<name>-model-routes` | Gateway model targets and rules, and one application inference profile per route and use case | `up` |
| `aigp-<name>-audit-archive` | The S3 audit archive bucket (Object Lock) | `up` |
| `aigp-<name>-agent-registry` | AgentCore agent registries | `up` |
| `aigp-<name>-ecr` | The ECR repository for agent images | `up` |
| `aigp-<name>-budget-backstop` | An AWS Budget and a Budget Action in manual approval mode | `up` |
| `aigp-<name>-bedrock-invocation-logging` | The Bedrock invocation log group and its role | `up` |
| `aigp-<name>-agentcore-data-events` | A CloudTrail trail for AgentCore data events and its bucket | `up` |

Each use case you deploy adds its own stacks: a key stack (one KMS key) and a
stage stack with an AgentCore Runtime and Memory, a Bedrock Knowledge Base on
S3 Vectors, a guardrail, Gateway targets and log deliveries
([`use-case-dedicated-services.yaml`](apps/console/infra/templates/use-case-dedicated-services.yaml)).

### IAM roles

| Stack | Roles |
|---|---|
| Bootstrap | `LiveCheckRole` (runs every deploy step after the bootstrap), `IdentityServiceRole`, `ExecutorRole` |
| Console | API, worker, auth, control bundle outbox, automatic pause, cost rollup and reference roles |
| Gateway foundation | Settings extension and settings validator roles |
| Gateway execution role | `GatewayExecutionRole` (signs model calls through the inference profiles) |
| Size interceptor, invocation logging, budget backstop | One role each |

The bootstrap stack creates the permissions boundary `aigp-<name>-boundary`.
`up` checks before any change set that the live-check role may call every
action CloudFormation needs, and prints the list of any gap.

### KMS keys

| Stack | Keys |
|---|---|
| `aigp-packages` | The release signing key |
| `aigp-<name>-gw-key` | The Gateway key |
| `aigp-<name>-console` | The Console key, the candidate key, the approval key and the control bundle signing key |
| Each use case | One use case key |

### What you need to deploy

- The owner profile for `owner` and `teardown`. It creates KMS keys, IAM roles,
  the permissions boundary and CodeArtifact.
- Amazon Bedrock AgentCore (Gateway, Policy, Runtime, Memory, Registry) and
  Bedrock Knowledge Bases with S3 Vectors in your Region.
- Bedrock model access for the hub models (step 6.4).

### What costs money

The repository has no measured monthly bill for a whole environment. Set your
own AWS Budget before you start.

| Bills while idle | Bills per request or run |
|---|---|
| KMS keys (one per stack key above, plus one per use case) | Bedrock model tokens and guardrail checks |
| The CloudTrail data events trail | AgentCore Gateway, Policy, Runtime and Memory |
| CloudWatch alarms and log storage | Lambda, API Gateway and CloudFront requests |
| Scheduled Lambda runs (the hourly cost rollup) | Knowledge Base queries and S3 Vectors |
| S3 and DynamoDB storage, Secrets Manager secrets | Log ingestion, SQS and DynamoDB requests |

Once deployed, the Console shows an hourly cost estimate per use case and for
the platform, at list price. It excludes discounts, credits, tax, data
transfer and storage, so it does not match the invoice.

## 7. Deploy to your AWS account

Every step asserts the account in your environment file, prints its change set
and waits until you type the step name back. Rollback is off: a failed stack
stays as it is, so you can fix it and run the same command again. Steps that
are already deployed report `unchanged`.

1. Point the tools at the config file from step 6.8:

   ```sh
   export AWS_CONFIG_FILE=.local-secrets/$AIGP_ENV-aws-config AWS_PROFILE=aigp-$AIGP_ENV-live-check
   D="uv run --no-sync python -m apps.console.infra.tools.aigp_deploy"
   ```

2. Create the packages, Gateway key and bootstrap stacks as the owner:

   ```sh
   $D owner --environment $AIGP_ENV --owner-profile <your profile>
   ```

3. Deploy the Console and every other stack:

   ```sh
   $D up --environment $AIGP_ENV --owner-profile <your profile>
   ```

   `up` builds the Console bundle, and the signed SDK candidate when an SDK
   source changed. On a new account the hub control set is empty, so `up`
   stops at the first step that reads the edition, after the Console stack is
   deployed.

4. Seed the hub control set once, publish it as a signed hub bundle, then run
   `up` again:

   ```sh
   uv run --no-sync python apps/console/infra/tools/demo_console.py seed-hub --environment $AIGP_ENV
   $D seed --environment $AIGP_ENV
   $D up --environment $AIGP_ENV --owner-profile <your profile>
   ```

   `up` and `seed` refuse a checkout behind `origin/main`. Pull, then run the
   command again.

Later, deploy only what changed: `$D up --only console` for a Console change,
or `$D web` for a web-only change. See the
[deploy runbook](docs/runbooks/aigp-deploy.md).

## 8. Sign in and onboard your first use case

1. Create your users in the Cognito pool and add each one to the group of its
   persona: `console-admin` (Control), `console-builder` (Build),
   `console-operator` (Execute), `console-identity-admin` (Owner) or
   `console-superuser`. See
   [user manual, section 7](docs/user-manual.md#7-sign-in-create-users-and-assign-personas).
2. Open the `ConsoleUrl` output of the `aigp-<name>-console` stack and sign in.
3. Onboard the sample use case. The sample kit is
   [farzamf-git/simple-rag](https://github.com/farzamf-git/simple-rag).
   The [onboarding runbook](docs/runbooks/onboard-a-use-case.md) takes about
   60 minutes: one spoke, one use case, an approval, a deploy and a first
   answer. It has one command-line step, building the kit's code zip:

   ```sh
   git clone https://github.com/farzamf-git/simple-rag.git && cd simple-rag
   ./scripts/build_package.sh
   ```

4. To build your own use case, start from
   [farzamf-git/aigp-kit-template](https://github.com/farzamf-git/aigp-kit-template).

Every later change to a use case is a new generation under the same name
(**Build > Your builds > Use cases and generations**). **Retire** deletes an
older generation's stack and keeps its record, audit and cost rows.

## Region and Bedrock routing

- `region` in your environment file is the Region of every AIGP stack and of
  your Cognito pool. Every tool takes its default Region from it. AgentCore
  Gateway, Policy, Runtime and Memory must be available in that Region.
- Model calls go through the Gateway. Each route is an application inference
  profile copied from the system inference profile that the hub names
  (`models.primary`, `models.fallback`).
- The seeded models use `us.` cross-Region inference profiles. Bedrock can
  process a prompt in any US Region of that profile. To keep processing in
  another geography, save hub models whose profile belongs to that geography,
  and check that your Region offers them.
- When the primary model fails with a listed status code or error, the
  Gateway retries on the fallback model (`models.model_fallback.*` in the hub).

## 9. Tear down

Remove one use case. It prints what the use case owns, takes the use case ref
typed back, deletes in order and reads every item back. The audit chain stays:

```sh
$D delete-use-case --use-case use-case:<id> --environment $AIGP_ENV --owner-profile <your profile>
```

Remove the whole environment. It prints the full plan and runs it only after
you type its `<name>:<digest>` back:

```sh
$D teardown --environment $AIGP_ENV --owner-profile <your profile>
```

The teardown never touches the shared Cognito pool or its users. KMS keys and
secrets outside a stack get the minimum waiting window (7 days). Costs stop
when the stacks are gone, except for keys until they are deleted and for log
groups until their retention ends.

## Troubleshooting

| What you see | Fix |
|---|---|
| `AIGP_CONSOLE_AUTH_MODE is not set` | Start the local API with `AIGP_CONSOLE_AUTH_MODE=development` (step 5.1) |
| The UI cannot reach the API | Start the API first and keep it on port 8080, or set `AIGP_CONSOLE_API_ORIGIN` for `npm run dev` |
| The loader lists keys your file does not set | Set every value `example.toml` sets (step 6.7) |
| `the checkout is N commits behind origin/main ... nothing ran` | Pull, then run the command again |
| `up` fails before any change set with a list of actions | The live-check role is missing actions. Add them to `demo-live-check-role.yaml` and `live-check-actions.yaml`, then run `owner` again |
| `credentials: expiry is unknown` | Use an `sso` or `credential_process` source credential, not exported session tokens (step 6.3) |
| `WARNING: deployed nothing: the bundle is pinned to <sha>, HEAD is <sha>` | The Console pass changed nothing. Commit your change and run `up` again |
| A stack fails | Read the AWS error as printed. Fix the template or the grant, then run the same command again |

More entries, from real runs, are in
[user manual, section 13](docs/user-manual.md#13-troubleshooting).
