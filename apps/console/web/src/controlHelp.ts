// Universal and Spoke controls wording (owner-approved mock A1 to A22, 28 Dec): the "What this controls" banner, the
// named Add button, the sub-groups of each box and the ? help of reviewed fields. Text only: values come from the
// layered read (GET /v1/control/layers); a field with no help here gets the "as today" help.

export type Help = { plain: string; change: string };
export type FieldGroup = { title: string; plain: string; fields: string[] };

export const BANNER: Record<string, string> = {
  identity: "Decides who may sign in and which identity agents and their callers carry, so every call can be traced to a person or an app.",
  policies: "The rules that allow or block each call to an agent or model. Anything not explicitly allowed is refused.",
  contracts: "The agreed shape of what goes into and comes out of an agent, so callers and agents understand each other.",
  guardrails: "Content safety on prompts and answers: blocks harmful content and attempts to trick the agent, and pauses a use case that keeps breaking the rules.",
  context: "What background information an agent may use, and how much of it.",
  "rate-limits": "How many calls and tokens a use case may use per minute, so one use case cannot overload the platform or the budget.",
  finops: "Budgets and cost limits: how much a use case may spend and what happens when it gets close.",
  hitl: "When a person must look at or approve an agent's action before it goes ahead.",
  observability: "What is logged and traced about each call, and for how long, so you can see what happened.",
  health: "The checks that tell you whether an agent is working, and when to raise an alarm.",
  ci: "The checks a use case's code must pass before it can be submitted.",
  cd: "The steps and approvals needed to move a use case from build to live.",
  deployment: "Safety rules for what a use case may deploy, and how long some steps wait. The edition switches (data safety, policy mode, demo or production) are in Owner > Settings.",
  gateway: "The limits the Gateway puts on each model request: how much text, history and documents a call may carry. Set very high at the hub; spokes tighten them.",
  registry: "The design every use case's catalogue record must follow: which record types are allowed, how the record is named and which fields must be filled. Build reads it, the approval check marks it met or missing, and Control approves only when it is met.",
  routing: "The hub's approved models and when a call switches to the backup model. Spokes and use cases only pick from what the hub approved.",
};

export const ADD: Record<string, string> = {
  identity: "Add an identity setting", policies: "Add a policy", contracts: "Add a contract", guardrails: "Add a guardrail",
  context: "Add a context source", "rate-limits": "Add a rate limit", finops: "Add a budget or cap", hitl: "Add a review rule",
  observability: "Add a logging rule", health: "Add a health check", ci: "Add a CI check", cd: "Add a promotion step",
  deployment: "Add a deployment rule", gateway: "Add a request limit", registry: "Add a record rule", routing: "Add a model or fallback",
};

// Boxes the owner has reviewed; the others carry the "As today" note.
export const REVIEWED = new Set(["identity", "policies", "guardrails", "finops", "hitl", "observability", "health", "ci", "cd", "deployment"]);

export const GROUPS: Record<string, FieldGroup[]> = {
  // A25: the field changes on main (Gateway without temperature, max_tokens under Rate limits, record design, models.primary and models.fallback).
  gateway: [
    { title: "System prompt and history", plain: "How long the instructions may be and how much earlier conversation a call may carry.", fields: ["gateway.model_request.system_chars", "gateway.model_request.history_turns", "gateway.model_request.history_turn_chars", "gateway.model_request.request_turn_chars"] },
    { title: "Documents", plain: "How many documents a call may attach, and how long each may be.", fields: ["gateway.model_request.documents", "gateway.model_request.document_chars"] },
  ],
  registry: [{ title: "Record design", plain: "What every use case's catalogue record must look like.", fields: ["registry.allowed_record_kinds", "registry.record."] }],
  routing: [
    { title: "Models", plain: "The hub's approved models for every use case's route.", fields: ["models.primary", "models.fallback", "models.allowed"] },
    { title: "Fallback rule", plain: "When a call switches from the primary to the fallback model.", fields: ["models.model_fallback."] },
  ],
  identity: [{ title: "Profile", plain: "", fields: ["identity.profiles.identity_profile_ref"] }],
  policies: [
    { title: "Profile", plain: "", fields: ["registry.profiles.policy_profile_refs"] },
    { title: "Tool catalogue (optional)", plain: "An optional list of the Gateway tools use cases may need. Unset: nothing is restricted.", fields: ["tools.allowed"] },
  ],
  finops: [
    { title: "Use case budget", plain: "How much one use case may spend per month. Going over pauses it automatically.", fields: ["budget.monthly_use_case_usd"] },
    { title: "Gateway spend caps", plain: "How much one use case may spend per UTC day. Over the cap, the use case is paused after the daily cost check.", fields: ["finops.gateway_budget."] },
    { title: "AWS Budgets backstop", plain: "A last line of defence in AWS Budgets, outside the platform, for the whole demo account.", fields: ["finops.aws_budgets_backstop."] },
    { title: "Cost estimate", plain: "The daily cost estimate shown on the dashboards.", fields: ["finops.estimate_start_date"] },
  ],
  deployment: [
    { title: "Safety rules", plain: "What nothing a use case deploys may do, and what must be encrypted.", fields: ["deployment.denied_iam_actions", "deployment.encryption_required_resource_types"] },
    { title: "Timings", plain: "How long some deployment steps wait.", fields: ["deployment.rollback_pause_days", "deployment.wiring.enforce_readiness_days"] },
    { title: "Profile", plain: "A label recorded in the signed bundle.", fields: ["deployment.profiles."] },
  ],
  health: [{ title: "Health settings", plain: "How the daily rollup judges each agent Runtime. Lower is stricter; a spoke or use case may only lower them.", fields: ["health."] }],
};

const SAVE = "A Controller save; no redeploy.", PUB = "A Controller save, then publish (aigp_deploy seed). No stack deploy.";
const HUB_ONLY = "Hub-only. The Controller edits the hub, then publishes (aigp_deploy seed). No stack deploy.";
const ROUTE = "Hub-only. A Controller save; the route rebuilds, no redeploy.";
export const FIELD_HELP: Record<string, Help> = {
  "gateway.model_request.system_chars": { plain: "The longest system prompt (the agent's instructions), in characters.", change: `${SAVE} A spoke or use case may only lower it.` },
  "gateway.model_request.history_turns": { plain: "How many earlier turns of the conversation a call may carry.", change: `${SAVE} A spoke or use case may only lower it.` },
  "gateway.model_request.history_turn_chars": { plain: "The longest earlier turn, in characters.", change: `${SAVE} A spoke or use case may only lower it.` },
  "gateway.model_request.request_turn_chars": { plain: "The longest new message in one call, in characters.", change: `${SAVE} A spoke or use case may only lower it.` },
  "gateway.model_request.documents": { plain: "The most documents in one call.", change: `Hub-only. ${SAVE}` },
  "gateway.model_request.document_chars": { plain: "The longest document, in characters.", change: `Hub-only. ${SAVE}` },
  "registry.allowed_record_kinds": { plain: "The record types a use case may publish. A record of another type is refused at the approval check.", change: `${SAVE} A spoke or use case may only narrow the list.` },
  "registry.record.name_prefix": { plain: "Every record name must start with the use case ID and a dot, for example simple-rag.agent.", change: `Hub-only. ${SAVE}` },
  "registry.record.required_fields": { plain: "These record fields must be filled (Name, RecordType and Descriptors are always required).", change: `${SAVE} A spoke or use case may only add fields.` },
  "models.primary": { plain: "The model every call goes to first.", change: ROUTE },
  "models.fallback": { plain: "The backup model a call switches to when the fallback rule below fires.", change: ROUTE },
  "models.model_fallback": { plain: "The call switches to the fallback model on a connection error, when no first byte arrives in time, or on the listed status codes. The circuit breaker stops sending to a failing model for a while.", change: ROUTE },
  "identity.profiles.identity_profile_ref": { plain: "The name of the identity profile this hub uses. A label recorded in the signed bundle.", change: HUB_ONLY },
  "registry.profiles.policy_profile_refs": { plain: "The name of the policy profile this hub uses: a label in the signed bundle. The rules that decide each call are the Cedar policies.", change: HUB_ONLY },
  "tools.allowed": { plain: "Tool catalogue (optional). Each use case declares the tools it needs when it is built (Build reads them from its template), and its Cedar permit is written from that. If this list is set, a needed tool outside it is a conflict and gets no permit; if it is unset, nothing is restricted.", change: "A spoke or use case may only narrow the list." },
  "budget.monthly_use_case_usd": { plain: "The monthly spend limit for each use case, in USD. When a use case reaches it, it is paused until the Controller resumes it.", change: `${SAVE} A spoke or use case may only lower it.` },
  "finops.gateway_budget.use_case_daily_usd": { plain: "The most one use case may spend in one UTC day, in USD. Over the cap, the use case is paused after the daily cost check until the Controller resumes it.", change: `${SAVE} A spoke or use case may only lower it.` },
  "finops.aws_budgets_backstop.monthly_limit_usd": { plain: "The account-wide monthly budget in AWS Budgets.", change: "Edit the hub, publish, then a stack deploy (budget-backstop stack)." },
  "finops.aws_budgets_backstop.action_threshold_percent": { plain: "At this share of that budget, AWS Budgets runs its action (the alert and the backstop step).", change: "Edit the hub, publish, then a stack deploy (budget-backstop stack)." },
  "observability.policy_logs.enabled": { plain: "The Gateway writes its request and policy decision logs to CloudWatch Logs.", change: "Hub-only. Edit the hub, publish, then a stack deploy (gw-foundation stack)." },
  "finops.estimate_start_date": { plain: "The first day the daily cost estimate counts from.", change: SAVE },
  "guardrails.guardrail.content_filter_strength": { plain: "How strictly the Bedrock Guardrail blocks harmful content (hate, insults, sexual, violence, misconduct) in prompts and answers. LOW lets more through, HIGH blocks more.", change: "A spoke or use case may only raise it. A use case gets the new strength at its next deploy (Execute)." },
  "guardrails.guardrail.prompt_attack_input_strength": { plain: "How strictly the guardrail blocks prompt attacks: inputs that try to override the agent's instructions or jailbreak it.", change: "A spoke or use case may only raise it. A use case gets the new strength at its next deploy (Execute)." },
  "guardrails.automatic_pause.violation_limit": { plain: "After this many policy or guardrail violations in the window, the use case is paused automatically until the Controller resumes it.", change: SAVE },
  "guardrails.automatic_pause.window_minutes": { plain: "The time window, in minutes, in which violations are counted for the automatic pause.", change: SAVE },
  "ci.ci_cd.ci_required_gates": { plain: "The checks the use case's code must pass before its build can be submitted (tests: its own test suite).", change: `${SAVE} A spoke or use case may only add gates.` },
  "ci.profiles.ci_profile_ref": { plain: "The name of the CI profile: a label recorded in the bundle.", change: HUB_ONLY },
  "cd.stages": { plain: "The stages a new version moves through: dev first, then test, then production.", change: "Stage list is a Controller save; promotion between stages needs approval." },
  "cd.ci_cd.cd_stages": { plain: "The stages a new version moves through: dev first, then test, then production.", change: "Stage list is a Controller save; promotion between stages needs approval." },
  "cd.ci_cd.flow_steps": { plain: "preflight checks account, permissions, quotas and the change set; apply executes the reviewed change set; read_back compares the deployed resources with what was approved; test_call calls the deployed agent once through the Gateway.", change: "Part of the CD recipe; changing the steps is a Controller save." },
  "cd.ci_cd.promotion_approval_required": { plain: "Moving a version to the next stage needs an approval.", change: SAVE },
  "cd.ci_cd.rollback_rule_ref": { plain: "The rule used when a version is rolled back.", change: HUB_ONLY },
  "cd.ci_cd.retirement_rule_ref": { plain: "The rule used when a version is retired.", change: HUB_ONLY },
  "cd.profiles.cd_profile_ref": { plain: "The name of the CD profile: a label recorded in the bundle.", change: HUB_ONLY },
  "deployment.denied_iam_actions": { plain: "Nothing a use case deploys may create IAM users or access keys, change permission boundaries, schedule KMS key deletion, change or delete the user pool, or change or delete the Gateway. Check it's live checks each use case's roles for these.", change: "A Controller save; the Console's explicit denies follow at the next Console deploy." },
  "deployment.encryption_required_resource_types": { plain: "These resource types must be encrypted with a KMS key; a build that creates one unencrypted is refused.", change: SAVE },
  "deployment.rollback_pause_days": { plain: "After a rollback, the rolled-back version stays blocked for this many days.", change: SAVE },
  "deployment.wiring.enforce_readiness_days": { plain: "How many days of clean traffic a use case needs before it may switch from log-only to enforce.", change: "A Controller save; the next deploy check uses it." },
  "deployment.profiles.deployment_profile_ref": { plain: "The name of the deployment profile: a label, not rules.", change: HUB_ONLY },
  "health.error_rate_percent_max": { plain: "The error rate, in percent, above which the daily rollup marks an agent Runtime as degraded. Not set: 5.", change: `${SAVE} A spoke or use case may only lower it.` },
  "health.min_invocations": { plain: "How many calls an agent Runtime needs in a day before the rollup judges its error rate. Not set: 10.", change: `${SAVE} A spoke or use case may only lower it.` },
};

export function helpOf(field: string, tightenable: boolean): Help {
  const list = field.replace(/\.\d+$/, ""), parent = field.slice(0, field.lastIndexOf("."));
  return FIELD_HELP[field] ?? FIELD_HELP[list] ?? FIELD_HELP[parent] ?? { plain: "Current hub value, shown as it is today. Its plain explanation is written when the owner reviews this box.",
    change: tightenable ? "Today: a Controller save; a spoke or use case may only tighten it." : "Today: a Controller save; hub-only." };
}

// A plain label from the code name: the last part, words spaced, "usd" as (USD).
export function labelOf(field: string) {
  const parts = field.split("."), last = /^\d+$/.test(parts.at(-1)!) ? `${parts.at(-2)} ${Number(parts.at(-1)) + 1}` : parts.at(-1)!;
  const text = last.replace(/_/g, " ").replace(/ usd$/, " (USD)").replace(/ refs?$/, "");
  return text[0].toUpperCase() + text.slice(1);
}

// The CI and CD recipes in the repo (A16).
const REPO = "https://github.com/aigp-foundations/aigp-platform/blob/main/";
export const RECIPES: Record<string, { label: string; href: string }[]> = {
  ci: [{ label: "Open the CI recipe", href: `${REPO}tools/local_ci.py` }, { label: "Open the land gate", href: `${REPO}tools/land.sh` }],
  cd: [{ label: "Open the CD recipe", href: `${REPO}apps/console/infra/config/demo.toml` }, { label: "Open the deploy runbook", href: `${REPO}docs/runbooks/aigp-deploy.md` }],
};
