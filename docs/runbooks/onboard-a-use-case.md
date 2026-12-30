# Onboard a spoke and a use case from an existing hub (simple-rag example)

This manual takes the demo from "hub only" to a live agent that answers questions. You add one spoke, `RAG team 2` (`spoke:rag-team-2`), and one use case, `simple-rag`. Each role signs in to the Console and clicks. There are two command-line steps. The first builds the agent's code zip on your laptop (section 3, step 0). The second is optional: it publishes a hub change as a signed bundle (section 1). The reset at the end (section 7) is also a command.

**You need:**

- The Console URL: the `ConsoleUrl` output of the Console stack.
- Three sign-ins, one per role: Builder, Controller and Executor. The menu shows each role as a heading: **Control**, **Build** and **Execute**.
- About 60 minutes. Most of it is the stack deploy in section 5.

**Pages are boxed.** Every page puts its content in boxes on a plain white page. The boxes are collapsed by default, and the summary at the top of the page is always open. If you cannot see a field or button named here, choose **Expand all** at the top of the page. **Collapse all** closes them again. The Console keeps your choice for the browser session.

| Section | Who | Time |
|---|---|---|
| 0. What's already there | Controller, Builder | 3 min |
| 1. Hub change (optional) | Controller, then owner (command line) | 5 min |
| 2. Spoke | Controller | 5 min |
| 3. Use case | Builder | 15 min |
| 4. Approval | Controller | 2 min |
| 5. Deploy and ask | Executor | 25 to 35 min |
| 6. See it running | Any role | 5 min |
| 7. Start again from zero | Owner (command line) | 10 to 15 min |

## How a control reaches the Gateway

Read this once. It explains which saves apply at once and which need a command.

- **One owner per control.** Every control lives in one control set per level: the hub, a spoke or a use case. The hub control set holds every field: 86 seeded from `control_seed.json`, plus the 4 rate, tool and budget fields the editor always lists (90 in all). A spoke or a use case may set only the 22 tightenable fields (`TIGHTENABLE` in `control_sets.py`), and only tighter than the level above.
- **Each save is a new signed version.** A save in the Console writes the next control-set version of that level, signs it with the Control signing key, writes its audit event and shows it in **Control > History**. The save is the approval. There is no second approval.
- **Runtime values apply at once.** After a hub or spoke save, the Console re-renders the settings of every use case under that level and runs its settings run. The settings run writes the Gateway rate limits and the Cedar policies. **Live on the Gateway** (Spoke controls) reads the new value back. A rate change usually applies within about a minute. Below 1 request per second the Gateway enforces rates approximately, and a change can take longer.
- **Deploy-time values need a command.** Some hub fields are read at deploy, for example `deployment.edition.policy_engine_mode`. The deploy reads them from the signed hub bundle, not from the control set, and a save never builds a bundle. To make a deploy see a hub change, run `aigp_deploy seed` (it publishes the next signed hub bundle), then deploy the stack that reads the value.
- **Spokes publish no bundle.** The spoke bundle route (`POST /v1/spokes/{id}/bundle`) was deleted in commit `0f86674a`. A spoke's values are its control set only.
- **Some values reach a stack at deploy.** A tighter `observability.retention_days` or Guardrail strength at the spoke or use case reaches the use case's stack at its next deploy, not at the save.

## 0. What's already there

**Who:** Controller (hub), Builder (route). **Time:** 3 minutes.

The hub stays after the teardown. It holds:

| Item | Value |
|---|---|
| Hub control set | `hub@N`, the version the Console saves and signs |
| Signed hub bundle | `hub:demo@M`, published from the control set by `aigp_deploy seed` |
| Policy engine mode | `ENFORCE` (the demo edition in `control_seed.json`) |
| Guardrails | on |
| Model route | a route for `us.anthropic.claude-haiku-5-5`, max tokens 4096 |
| Spoke | none |
| Use case | none |

The model route survives a use-case delete. `apps/console/infra/tools/use_case_delete.py` empties only the use case's own profile slot in the model routes stack. The route itself stays, and its slot is free for the next use case.

**See the hub:**

1. Sign in as the Controller.
2. Open **Control > Universal controls**.
3. Choose **Expand all**.
4. Choose a box, for example **Rate limits**. Its header says "What Control sets: Rate limits". The line under it names the hub control-set version and says "spoke no control set saved · use case no control set saved."
5. Open the **Deployment** box. The row `deployment.edition.policy_engine_mode` shows `ENFORCE` in the **Hub** and **In effect** columns.
6. Open **Control > History**. The **Hub** box lists "Control-set events (N), newest first", with the columns **Action**, **Control set**, **By**, **Recorded** and **Event**. The newest event names the current hub version.

The Console does not show the signed bundle version (`hub:demo@M`). No page reads the bundle head. Only the control-set version is visible.

**See the route:**

1. Sign in as the Builder.
2. Open **Build** and choose **New build**.
3. Under **Model route**, keep **Use an existing route** and open **Route**. You see the route with "us.anthropic.claude-haiku-5-5 · max tokens 4096" under it.
4. Leave the page without saving. Nothing is created until you choose **Create use case**.

**When it worked:** you see the hub control-set version, ENFORCE, and the route in the list. The **Spokes** page says "No spoke yet."

## 1. Hub change (optional)

**Who:** Controller (save), then the owner (publish, command line). **Time:** 2 minutes to save, 3 minutes to publish.

Skip this section if the hub values are fine. Do not change `deployment.edition.policy_engine_mode` here. Switching the mode needs the separate `enforce` step in [aigp-deploy.md](aigp-deploy.md).

### Save a hub value in the Console

1. Sign in as the Controller. Open **Control > Universal controls**.
2. Choose **Expand all**.
3. Choose the box that holds the value, for example **Rate limits**.
4. On the row of the value, choose **Edit**. The **Edit hub controls** screen opens. It names the hub control-set version the save creates.
5. In the **Hub** column, type the new value, for example `rate.rpm` = `120`. Values are JSON: numbers, `true` or `false`, or lists such as `["simple-rag-agent___POST:/invocations"]`.
6. Type a **Reason**.
7. Choose **Save**. **Save** stays disabled until you change a value and type a reason.

**When it worked:** you see **"Saved as hub control set vN"**, with its audit record and signature. A runtime value applies to every use case under the hub, with no deploy. With no use case yet, the save applies to nothing. **Control > History** lists the new event.

### Publish the change as a signed bundle (command line)

A save in the Console does not publish a bundle. The save route (`POST /v1/control/control-sets` in `control_set_routes.py`) writes, signs and audits the control set and re-applies use-case settings. It never builds `hub:demo@N`. The signed bundle comes only from `aigp_deploy seed` (`cmd_seed`, which runs `demo_console.py hub-publish`). Deploys that read the hub edition (for example the Gateway foundation's PolicyEngineMode) read the bundle, so publish after any hub change you want those deploys to see.

Run from a clean checkout of `main`:

```
AWS_CONFIG_FILE=~/.aws/aigp-demo-aws-config AWS_REGION=<region> \
  uv run --no-sync python -m apps.console.infra.tools.aigp_deploy seed --environment demo
```

1. Run the command.
2. Read the line "Publish control set hub@N as demo hub vM, PolicyEngineMode ENFORCE".
3. Type `seed` to confirm.

**When it worked:** the command ends with no error, and the next hub bundle is `hub:demo@M`. If nothing changed since the last publish, you see a `SKIP seed:` line that names the bundle version that already holds the control set.

Notes:

- `seed` does not read `AIGP_RELEASE_SIGNING_KEY_ARN`. The repo uses that variable only to cut the signed SDK candidate ([user manual](../user-manual.md) 5.3). The bundle is signed with the KMS alias `alias/aigp-control-bundle-signing`.
- `hub-publish` runs as the live-check role and signs in to the Console as the scripted Controller test user. That sign-in must be set up on your laptop.

## 2. Spoke

**Who:** Controller. **Time:** 5 minutes.

A spoke sits under the hub. Each use case picks one spoke for its whole life. A spoke can only tighten the hub: a looser value is refused.

### Create the spoke

1. Sign in as the Controller. Open **Control > Spokes**.
2. The **Existing spokes** tab is selected and says "No spoke yet."
3. Open the **New spoke** tab and fill in:

   | Field | Value |
   |---|---|
   | Spoke ID | `rag-team-2` |
   | Display name | `RAG team 2` |
   | Hub | `hub:demo` |
   | Owner group | `owner:platform` |

4. Choose **Create spoke**. The button stays disabled until all four fields have a value.

**When it worked:** you see **"Created spoke:rag-team-2."** The **Spokes** table lists the spoke with hub scope `hub:demo` and owner `owner:platform`.

### Tighten one value

Tightening is on its own page. The **Spokes** page only lists and creates spokes.

1. Open **Control > Spoke controls**.
2. Open **Spoke to edit** and choose `spoke:rag-team-2`.
3. Choose the **Rate limits** box.
4. On the `rate.rpm` row, choose **Tighten**. The **Edit spoke values** screen opens. **Level** shows "Spoke (spoke:rag-team-2)". Hub values are read-only.
5. In the **Spoke** column, set `rate.rpm` to `60` (lower than the hub).
6. Optional, same screen: `rate.tpm` = `100000` and `budget.monthly_use_case_usd` = `100`. These are the journey kit's values.
7. Type a **Reason**, for example `RAG team: RPM, TPM and budget`.
8. Choose **Save**.

Do not set `tools.allowed` on the spoke. A spoke list narrows every use case under the spoke. The use case declares its own tools in Build (**What the build needs > Tools**, section 3), and the approval writes them into its Cedar permit.

**When it worked:** you see **"Saved as spoke control set v1"**. The **In effect** column shows 60 with a "spoke" badge.

**To see the tighten-only rule:** edit again and set `rate.rpm` higher than the hub. You see **"Refused"**, with a reason that says the value is looser than the hub. Choose **Cancel**.

## 3. Use case

**Who:** Builder. **Time:** 5 minutes to build the zip, 3 minutes to create the use case, 5 to 10 minutes to define and submit.

This section describes the **Build** page as it works today. The Build page is being simplified (plan items 18, 20 and 22). Until those changes merge, the boxes and buttons below are the ones you see. The files the Builder uploads follow the [kit file contract](#kit-file-contract) at the end of this runbook.

### Step 0: build the agent's code zip (laptop, command line)

```
git clone https://github.com/aigp-foundations/simple-rag.git && cd simple-rag
git checkout main && git pull
git rev-parse HEAD                        # the kit commit: you type it in "Create the use case"
./scripts/build_package.sh                # writes build/simple-rag.zip (about 40 MB)
```

The Console has no step for this. The Builder uploads the zip in the build below. The kit's own KMS key carries the tag `aigp:component=use-case-key` (simple-rag commit `9f211ac`). The platform roles describe a use case's key only by that tag and the use-case ref tag.

### Create the use case

1. Sign in as the Builder. Open **Build** and choose **New build**.
2. Choose **Expand all**.
3. In the **Define the build** box, set **Use case** to **New use case**. Do this first: it clears **Name** and **Owner**.
4. Fill in **Name** `simple-rag` and **Owner** `owner:<you>`.
5. In the **New use case** box, fill in:

   | Field | Value |
   |---|---|
   | Use case ID | `simple-rag` |
   | Data classification | `classification:internal` |
   | Kit repository | `https://github.com/aigp-foundations/simple-rag.git` |
   | Kit commit | the full ID from `git rev-parse HEAD` in step 0 |
   | Kit path | `.` |
   | Settings generator | `simple-rag` |
   | Runtime target | `kit:simplerag/main.py` |
   | Environment | `demo` |
   | Group granted | `console-builder, console-admin, console-operator` |
   | Reason | for example, `Onboard simple-rag` |

6. Open **Spoke** and choose the option for `spoke:rag-team-2`. The spoke is fixed for the use case's life. If the list says "No spoke yet: the Controller creates one in Spoke controls.", do section 2 first (Control > Spokes).
7. Choose **Create use case**.

**When it worked:** you see **"Drafted simple-rag (version 1)"**. **Gateway client ID** now shows the client the Console created in the shared pool. Its secret is in Token Vault only. The Controller approves the record with the first candidate in section 4, so there is no separate record approval.

### Define and submit the build

1. Choose **New build** again. Open **Use case** and choose `simple-rag`. It is listed as pending until the approval. **Name** and **Owner** are now read-only, "From the use-case record."
2. In **What the build needs**, fill in:

   | Field | Value |
   |---|---|
   | Tools | `simple-rag-agent___POST:/invocations` |
   | Models | `us.anthropic.claude-haiku-5-5` |
   | Target | `target:simple-rag-agent` |
   | Model target | leave empty |
   | max_tokens | `1024` |
   | RPM | `60` |
   | TPM | `100000` |

3. Under **Model route**, keep **Use an existing route**. Open **Route** and choose the route with "us.anthropic.claude-haiku-5-5 · max tokens 4096". If no route fits, choose **Suggest a new route**, then pick a **Model ID** and type **Max tokens**. The Controller approves a new route with the build, and Execute creates it at deploy.
4. In **CloudFormation artifact**, fill in **Stack name** `aigp-demo-simple-rag-agent`.
5. Choose the files from your simple-rag checkout:

   | Field | File |
   |---|---|
   | CloudFormation template | `infra/simple-rag.yaml` |
   | Stack parameters | `infra/parameters/demo.json` |
   | Code zip | `build/simple-rag.zip` from step 0 |
   | Documents | the three files in `samples/docs/` (`it-support.md`, `office-hours.md`, `travel-policy.md`) |

   Each file's format is in the [kit file contract](#kit-file-contract).

6. In the **Controls that apply** box (step 2 of 3), open the **Rendered Cedar** tab. The Cedar is rendered for this use case only. When the Console assistant's client is set, it holds one permit for the assistant on the use case's own Runtime target, matched on the `client_id` principal tag (`native_settings.py`). Leave **Proposed use-case control values (optional)** empty, or type values tighter than the spoke as JSON, for example `{"observability.retention_days": 90}`. Build only proposes them.
7. Choose **Check needs against the controls**.
8. In the **Submit** box (step 3 of 3), select **UAT passed**.
9. Choose **Submit both artifacts**. The zip upload takes a few minutes on a home connection, and the button stays busy until it ends.

**When it worked:** after step 7 you see **Candidate artifacts** and "No hub or spoke forbid or cap denies a declared need." The **Catalogue record design** box shows "6 of 6 met" for the simple-rag template (record type, name prefix, the two required fields, the 9 metadata keys and the `use_case` value). Control approves only when every item is met. A proposed value looser than the hub or spoke shows as a conflict. After step 9 you see **"Candidate submitted"**. The candidate waits in **Candidate reviews**.

## 4. Controller approval

**Who:** Controller (a different person from the Builder). **Time:** 2 minutes.

1. Sign in as the Controller. Open **Control > Candidate reviews**.
2. **Waiting for approval** has one row per use case. In the `use-case:simple-rag` row, choose **Open checks**.
3. Read **Record changes**: approving the candidate also approves record v1.
4. Read the route line. An existing route says it is pre-approved because it is already in the hub routes list. A new route says "is new" instead.
5. Under **Checks of both artifacts**, read the rows. The status says **"No row fails"**. A row marked UNKNOWN, such as `cedar-diff` when the live policies are not read, does not block, and it is never a pass.
6. Type a **Reason**, for example `Approve simple-rag: every check row passes`.
7. Choose **Approve**. It stays off until every check is met.

**When it worked:** you see **"Approved v1"**. This is the only approval: it covers the candidate, both digests and the use-case record. If the build proposed control values, the approval saves them as the use case's control set (signed and audited). After that, only Control edits them. If a row fails, the status says "A row fails: the approval is blocked".

## 5. Executor: deploy, verify and ask

**Who:** Executor. **Time:** 25 to 35 minutes, most of it waiting.

1. Sign in as the Executor. Open **Execute > Onboarding**.
2. Choose **Expand all**. Find `use-case:simple-rag`, shown as "Allowed to deploy". If it is not there, reload the page after a minute. The new access can take up to about a minute to arrive (the Console re-reads approved records every 45 seconds). If the page asks for a use case, choose `simple-rag` in the **Use cases** bar at the top.
3. Choose **Create change set**. The Console first gives the use case its own profile on the model route (the **Create model route** step, 1 to 3 minutes, every first deploy), then creates the change set. The daily cost estimate counts the use case's tokens through this profile.
4. Read the changes. Under **Deploy**, each resource tile shows its change set action (for example `Add`) and its type.
5. Choose **Execute and verify**. The change set takes the use case's log retention and Guardrail strengths from the values in effect (hub, spoke and use case; never lower than the template's own value). The step tracker and progress bar show each step:
   - Execute: the stack and its knowledge base take 15 to 20 minutes. **Stack status** ends at `CREATE_COMPLETE`.
   - Settings run.
   - Check it's live.

   Under Deploy, each stack resource is a tile, grouped by AWS service. Arrows show "needs", read from the approved template (DependsOn, Ref, GetAtt, Sub). The header counts the resources done and links to **Stack events in AWS**. Settings run has one tile per Cedar policy and rate limit, with a link to the Settings Lambda log. Check it's live has one tile per check row, with a link to the Console worker log.
   Click a tile to open its side panel. It shows the status, what the resource needs and what needs it, its timeline and, on a failure, **Why it failed**. It also has **Open in AWS** or a log link, and **Show raw events**.
6. In **Question for the agent**, type `When does the Harbour Lane office open?`
7. Choose **Ask**.
8. Wait. Check it's live runs again by itself every 60 seconds, for up to 30 minutes, until the telemetry arrives.

**When it worked:**

- After step 7, the agent's answer shows its source, `office-hours.md`.
- After step 8, you see "Live: every row passed against the approved artifacts." Two rows show the control values in effect: **budget-in-effect** (the monthly budget the automatic pause holds the use case to) and **retention-in-effect** (the stack keeps logs at least that long).
- If the cost row has not cleared yet, the header says **Cost pending**. Cost Explorer shows the use-case tag's spend up to 24 hours after the deploy. The use case is Onboarded either way.
- Under **Passed checks (N)**, the row "A call above max_tokens on the use case's model route is denied" shows PASS.

## 6. See it running

**Who:** any role. **Time:** 5 minutes.

1. Open **Dashboard** and choose the **Controls in action** tab. The **Native use cases** table shows `use-case:simple-rag` as Onboarded and Running, with its allowed calls, denies, throttles and RPM usage. Under it, **Estimated cost** shows yesterday, MTD and YTD per use case, per spoke (the sum of its use cases) and for the hub.
2. Optional, as the Executor: choose **Pause** on the use case's row. You see "Paused (forbid ...)". The Console writes a Cedar forbid and waits until it reads back active.
3. Optional, as the Controller: choose **Resume** on the same row. The row goes back to Running. Only the Controller can resume, because resuming loosens a control.
4. Open **Control > History** and choose `simple-rag` in the **Use cases** bar. The **Use case use-case:simple-rag** box lists every save, approval and run of the use case's settings. The **Hub** box still lists the hub control-set events.
5. Open **Execute > Observability**. Under **Platform logs and traces**, choose the use case to see its log events and traces. The use-case table has a **Cost (MTD estimate)** column.
6. Optional, as the Controller: open **Control > Spoke controls**, choose `spoke:rag-team-2` in **Spoke** at the top, and choose **Tighten** on a row. The **Live on the Gateway** box reads the new value back.

**When it worked:** every view names `simple-rag` with live values. "unavailable" shows only for spend while cost is pending. A Controller sees **"Not visible to your role"** for the Execute reads its role may not make (cost cells, Gateway targets and rollbacks on Controls in action). That is a 403 answer from the API. It is not a missing value.

## See use-case cost

The Console shows two kinds of cost:

- **Estimated cost (hourly rollup).** Every hour a rollup rewrites today's list-price cost record per use case and for the AIGP platform line, by component, from the use case's stack resources, AgentCore priced spans, the Bedrock invocation logs, CloudWatch metrics and AWS Price List prices (`cost_rollup/`, `console.yaml`). Yesterday's record is closed on the first run after midnight UTC; a day it could not close is retried for up to 7 days. The estimate counts from the hub control `finops.estimate_start_date` (seeded as `2026-12-25`), so MTD and YTD can read "since 25 Dec". An estimate is list price times usage. It is not proof of the billed amount.
- **Billed cost (Cost Explorer).** One-time setup in the payer account:
  1. Find the payer account: `aws organizations describe-organization --query Organization.MasterAccountId`. A member account gets "Linked account doesn't have access", even with Admin.
  2. In the payer account, open **Billing and Cost Management > Cost allocation tags**. Select `aigp:use-case-ref` and `aigp:component`, then choose **Activate**. Or run:

     ```
     aws ce update-cost-allocation-tags-status --region us-east-1 \
       --cost-allocation-tags-status TagKey=aigp:use-case-ref,Status=Active TagKey=aigp:component,Status=Active
     ```

  3. Wait. A tag can take up to 24 hours after the first tagged usage to appear in the list, and cost up to 24 hours more to show in Cost Explorer.

Until both tags are active, billed cost shows as Unknown. This is a warning only: the use case still goes live. The cost of a spoke is the sum of the cost of its use cases. Shared hub resources are not split per use case.

## Change a use case: a new generation

Every change to a use case is a new generation, also a change to the agent code only. Build cannot update a running agent in place. In Build > Your builds, **Use cases and generations** shows each use case by its display name, with one row per generation (its use-case id and status: current, live, retired or pending). Click **New generation**: New build opens pre-filled from the current generation, and you set a new id, for example `simple-rag-g2`. The generation then goes through the normal Build > Control > Execute flow. At approval, AIGP checks the models, routes, limits, tools and targets, guardrails, budget, and the stack's IAM and required parts. It does not check the agent logic. Each generation keeps its own approval, control set, audit, cost and dashboard rows.

You own the stack lifecycle. To keep a resource (for example a bucket or a knowledge base) for the next generation, give it `DeletionPolicy: Retain` in the template, and pass its ID to the new generation as a stack parameter. When the new generation is live, click **Retire** on the older generation and confirm. AIGP deletes that generation's stack (with the executor role, `execute:promote`) and marks its record `retired`; the record, its audit chain and its cost rows stay. CloudFormation keeps or deletes each resource as its DeletionPolicy says. AIGP does not choose what to keep. Retire refuses the only live generation of a display name: to remove a use case fully, use "Delete the use case" below.

## 7. Start again from zero

**Who:** owner (command line). **Time:** 10 to 15 minutes.

### Delete the use case

The Console has no delete-use-case action. Run:

```
cd <aigp checkout>
AWS_CONFIG_FILE=~/.aws/aigp-demo-aws-config AWS_REGION=<region> \
  uv run python -m apps.console.infra.tools.aigp_deploy delete-use-case \
  --use-case use-case:simple-rag --environment demo --deploy-role owner --owner-profile default
```

1. Run the command. It shows the plan: everything the use case owns, in delete order.
2. Type the use-case ref, `use-case:simple-rag`, to confirm.

**When it worked:** the command ends with "READBACK use-case:simple-rag: nothing it owned remains". It deletes the use case's Cedar policies and rate-limit entries, its own profile slot on the model route, its stacks and what they retain, its log groups, its Gateway client, its AppConfig versions and Build bundle, and its Console records. The use case's audit chain stays.

What stays: the hub, the spoke and the model route. In Build, the route is still in the **Route** list. In **Candidate reviews**, the next candidate that picks it shows the route as pre-approved.

### Delete the spoke

The Console has no delete-spoke button, and the repo has no command for it. Only the API has it: `DELETE /v1/spokes/{spoke_id}` (`spoke_routes.py`), which needs the `control:activate` grant on the hub scope. It removes the spoke record and its scope.

For a rerun, you do not need to delete the spoke. Keep `spoke:rag-team-2`, skip "Create the spoke" in section 2, and start at section 3. The journey spec does the same: it creates the spoke only when the **Spokes** table does not list it.

This runbook does not show whether a spoke delete removes the spoke's saved control sets. A spoke you create again with the same ID can show its old values.

## Kit file contract

The Builder uploads four kinds of file in **Define and submit the build**. This is the one place that says what each file must hold. The simple-rag kit (`aigp-foundations/simple-rag`) meets every item, so copy from it when you write a new kit. To start a new kit, use the template repo `aigp-foundations/aigp-kit-template` (**Use this template** on GitHub): it meets every item with a minimal agent, and its `ONBOARDING.md` lists what to change.

### CloudFormation template

**Format:** one CloudFormation template, YAML or JSON (simple-rag: `infra/simple-rag.yaml`).

**It must contain:**

- **The use case's own stack contents only.** The Runtime, its knowledge base and data source, its KMS key, log groups and log and trace delivery, its Gateway target and its registry record. Shared identity (the user pool) and the shared Gateway are inherited through parameters, never created. The kit's guard file checks this (`inherits_shared_identity_and_gateway`).
- **The required tags on every taggable resource**, from `apps/console/infra/guard/tag-policy.json`: `aigp:project` = `AIGP`, `aigp:owner` = `AIGP` or `build`, `aigp:managed-by` = `cloudformation`, `aigp:capability` = `use-case`, `aigp:environment` from the `AigpEnvironment` parameter, plus the kit tags `aigp:stage` from `AigpStage` and `aigp:use-case-ref` from `UseCaseRef`. Literal tag values use only the IAM tag character set.
- **Encryption with the use case's KMS key** on every resource type the hub lists in `encryption_required_resource_types`: S3 buckets, log groups, DynamoDB tables and AgentCore memories. A KMS key states `DeletionPolicy` and `UpdateReplacePolicy`. The use-case key carries `aigp:component` = `use-case-key`.
- **No hub-denied IAM action** (`deployment.denied_iam_actions`) and no wildcard action in an Allow. Every service trust policy has a source-account condition. Every role takes the `PermissionsBoundary` parameter.
- **One `AWS::AgentRegistry::RegistryRecord` that meets the hub record design.** Build's **Catalogue record design** box and the approval check read it with `registry_visibility.record_design_result`:
  - `RecordType` is a literal from `registry.allowed_record_kinds` (default: AGENT, CUSTOM, GATEWAY, MCP, SKILL).
  - `Name` is a literal that starts with `registry.record.name_prefix`, `{use_case}.` in the seed. For simple-rag that is `simple-rag.`.
  - Every property in `registry.record.required_fields` is set (seed: `Description` and `DisplayName`).
  - `CustomMetadata` has all 9 keys the registry schema requires (`apps/console/infra/templates/agent-registry.yaml`): `owner`, `owner_contact`, `use_case`, `risk_tier` (low, medium, high or critical), `data_classification` (public, internal, confidential or restricted), `keywords` (comma-separated), `artifact_digest`, `source_revision` and `publisher`. Each value is at most 128 characters.
  - `customMetadata.use_case` is the literal use-case ref, for example `use-case:simple-rag`. A `!Sub` or `!Ref` there shows as unknown, and the approval stays blocked. A `Ref` to a parameter counts as its `Default`.

**Minimal example (the record):**

```yaml
RegistryRecord:
  Type: AWS::AgentRegistry::RegistryRecord
  Properties:
    RegistryId: !Ref AgentRegistryArn
    Name: simple-rag.agent
    DisplayName: simple-rag agent
    Description: Answers one question from the simple-rag knowledge base, with citations.
    RecordType: CUSTOM
    Descriptors: {Custom: {Data: '{"gateway_target": "simple-rag-agent"}'}}
    CustomMetadata:
      owner: build
      owner_contact: !Ref OwnerContact
      use_case: use-case:simple-rag
      risk_tier: low
      data_classification: internal
      keywords: rag,knowledge-base,citations
      artifact_digest: !Ref ArtifactDigest
      source_revision: !Ref SourceRevision
      publisher: !Sub "cloudformation:${AWS::StackName}"
    Tags:
      - {Key: aigp:use-case-ref, Value: !Ref UseCaseRef}
      # ... and the other required tags
```

Only the values that vary per deploy are parameters. The kit's `scripts/check.sh` runs cfn-lint, its guard file and the platform's `common.guard` on the template.

### Stack parameters

**Format:** a JSON list of `{"ParameterKey": ..., "ParameterValue": ...}` objects, the AWS CLI form (simple-rag: `infra/parameters/demo.json`).

**It must contain:** one entry for every template parameter, except the ones Execute adds at deploy (`ModelRouteTarget`, `ModelRouteModelArn`, `GatewayCallerProvider` and `LogRetentionDays` in simple-rag). A value that comes from the platform is a `{{...}}` placeholder that Execute fills at deploy from the approval, the bundle and the platform: `{{gateway_id}}`, `{{allowed_gateway_ids}}` (the Gateways the Runtime accepts: the active one and, during a swap, the previous one), `{{gateway_record}}` (the SSM name of the platform's Gateway record), `{{registry_arn}}`, `{{bundle_bucket}}`, `{{bundle_code_key}}`, `{{bundle_code_version}}`, `{{bundle_documents_prefix}}`, `{{permissions_boundary}}` and `{{identity:<output>}}` for the shared identity outputs. Use no other placeholder names.

**Minimal example:**

```json
[
  {"ParameterKey": "UseCaseRef", "ParameterValue": "use-case:simple-rag"},
  {"ParameterKey": "GatewayId", "ParameterValue": "{{gateway_id}}"},
  {"ParameterKey": "AgentRegistryArn", "ParameterValue": "{{registry_arn}}"},
  {"ParameterKey": "BundleBucket", "ParameterValue": "{{bundle_bucket}}"},
  {"ParameterKey": "CodeKey", "ParameterValue": "{{bundle_code_key}}"},
  {"ParameterKey": "CodeVersionId", "ParameterValue": "{{bundle_code_version}}"}
]
```

### Code zip

**Format:** one `.zip` for AgentCore Runtime direct code deployment: arm64 Linux (`aarch64-manylinux2014`) wheels for Python 3.12 and the agent's code at the zip root. Build it with the kit's `scripts/build_package.sh` (simple-rag: `build/simple-rag.zip`). The script prints the zip's SHA-256.

**It must contain:** the entry point that the use case's **Runtime target** names (simple-rag: `kit:simplerag/main.py`, so `main.py` at the zip root) and every package it imports. The template's Runtime reads the zip from `BundleBucket` at `CodeKey` and the approved `CodeVersionId`, never a later object version.

**Minimal example (zip root):**

```
main.py
simple_rag/...
config/...
<arm64 wheels, unpacked>
```

### Documents

**Format:** Markdown (`.md`) or plain text (`.txt`) files, one topic per file (simple-rag: `samples/docs/*.md`).

**It must contain:** the content the knowledge base answers from, and nothing secret: the documents carry the use case's data classification. The bundle stores them under `DocumentsPrefix`. The knowledge base reads only that prefix, and the stack starts the ingestion itself.

**Minimal example:**

```markdown
# Office hours

The office is open from 09:00 to 18:00, Monday to Friday.
```
