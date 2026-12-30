# AIGP Foundations

Version 3.1.0. AIGP is a governed platform for AI agents on AWS. Teams bring an
agent. AIGP gives it a controlled way to reach models and tools, a budget, an
audit trail and a reviewed path to production.

The repository holds three Python SDKs and the AIGP Console, a web app that
composes them into Control, Build and Execute workspaces.

Licensed under [Apache 2.0](LICENSE); see [NOTICE](NOTICE).

![How AIGP works: Control, Build and Execute in the Console, one shared Gateway in front of models, tools and agents, and the observability, cost and audit views](docs/assets/how-aigp-works.png)

## Start here

1. [INSTALLING.md](INSTALLING.md) takes you from nothing to a local Console and
   then to a deploy in your own AWS account.
2. The [user manual](docs/user-manual.md) explains every deploy step, each
   persona's menu, day-2 operations and troubleshooting.
3. The [onboarding runbook](docs/runbooks/onboard-a-use-case.md) takes a fresh
   deploy to a live agent that answers questions, with the
   [simple-rag](https://github.com/farzamf-git/simple-rag) sample.

## What you can do

- **Set the rules (Control).** Save hub, spoke and use-case control sets:
  models, rate limits, budgets, guardrails and tool access. A spoke or a use
  case can only make a control tighter. Each save is a signed, audited version.
- **Package an agent (Build).** Upload a use case kit. Every change to a use
  case, agent code included, is a new generation under the same name.
- **Deploy and run (Execute).** Deploy a reviewed generation, pause, restore,
  roll back, and **Retire** an older generation. Retire deletes its stack and
  keeps its record, audit and cost rows.
- **Route every call through one Gateway.** Every model, tool and
  agent-to-agent call goes through a shared Amazon Bedrock AgentCore Gateway
  with a Cedar policy engine, rate limits, a request size check and Amazon
  Bedrock Guardrails.
- **See what happened.** Execute dashboards show one card per section for the
  selected use case. **Blocked requests** lists guardrail, model access,
  max_tokens, request size and tool blocks, with the caller.
- **See the cost of the whole stack.** An hourly rollup estimates the cost of
  each use case (model tokens, Runtime, Gateway, Memory, policy, guardrail
  checks, Lambda and logs) at list price, plus one line for the platform.

Five personas sign in through Amazon Cognito, and each one has its own menu:

| Persona | Cognito group | Does |
|---|---|---|
| Control | `console-admin` | Saves controls, approves releases and registry records |
| Build | `console-builder` | Builds kits, tries the agent, submits releases |
| Execute | `console-operator` | Deploys, pauses, restores, rolls back and retires |
| Owner | `console-identity-admin` | Users, personas, scopes and settings |
| Super user | `console-superuser` | Every read, plus the Owner's actions |

### What is in the repository

| Folder | Contents |
|---|---|
| `sdk/` | The Python SDKs: `aigp-runtime` (import `aigp`), `aigp-delivery` (`aigp_delivery`) and `aigp-testing` (`aigp_testing`) |
| `apps/console/` | The Console: `api/` (FastAPI), `web/` (React), `infra/` (CloudFormation templates, deploy tools and environment config) |
| `blueprints/` | Capability documentation and release records. The version source is [`blueprints/release/version.toml`](blueprints/release/version.toml) |
| `docs/` | User manual, runbooks and [architecture](docs/architecture/control-delivery.md) |
| `tests/`, `tools/` | Tests and the local gate (`tools/local_ci.py`) |

The SDK never imports an application. Applications pick capabilities and wire
their own adapters. Each capability's `BOUNDARIES.md` says what it owns.

## Run locally

You need Python 3.12 or newer, `uv`, Node.js 24 or newer and npm. Step by step
instructions are in [INSTALLING.md](INSTALLING.md).

```sh
uv sync --frozen
npm --prefix apps/console/web ci
```

Start the API and the web app in two terminals:

```sh
AIGP_CONSOLE_AUTH_MODE=development uv run --frozen --no-sync aigp-console-api
```

```sh
npm --prefix apps/console/web run dev -- --host 127.0.0.1
```

Open <http://127.0.0.1:5173/>. Development mode trusts request headers and
signs you in with every persona, so keep both servers on `127.0.0.1`. The local
Console has no AWS resources: deploys, model calls and dashboards need the AWS
deploy.

## Demo mode

The repository runs in demo mode ([production/hardening.toml](production/hardening.toml)).
The demo keeps every plane feature and relaxes a listed set of items, for example
one person may approve their own request. The list is in
[docs/production-hardening.md](docs/production-hardening.md). The contributor rules are lighter
too: see [CONTRIBUTING.md](CONTRIBUTING.md#demo-mode). Section 11 of the
[user manual](docs/user-manual.md#11-switch-to-the-production-profile) explains
how to switch to the production profile.

## Tear down

One command removes every stack and leftover of an environment, except the
shared Cognito pool and its users. It prints the full plan first and runs it
only after you type the plan's digest back:

```sh
uv run --no-sync python -m apps.console.infra.tools.aigp_deploy teardown \
  --environment <name> --owner-profile <your profile>
```

To remove one use case only, use `delete-use-case`; see
[INSTALLING.md](INSTALLING.md#9-tear-down).

## Contribute

Read [CONTRIBUTING.md](CONTRIBUTING.md) and the `BOUNDARIES.md` of the
capability you change. Validation is a local gate; no hosted CI is needed:

```sh
python3 tools/local_ci.py --changed-since origin/main --output ../aigp-validation/run-1
```

The full gate (`python3 tools/local_ci.py --output <new folder>`) runs before a
release. It also needs Gitleaks for the secret scan.

Repository contributions are distributed under the Apache License, Version 2.0.
Third-party dependencies keep their own licenses.
