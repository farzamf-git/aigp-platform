// Execute deploy details e2e (mocked routes): the page resumes from AWS state; the one Execute flow shows only the plan's steps;
// while the stack deploys, the progress block is open with one plain line per
// resource (status icon, usual time for slow ones); once it is done, the flow lists every step as Done and
// the resources fold away. Screenshots go to AIGP_UI_SHOTS when set (the by-eye check), else nowhere.
import { parityCapture } from "./parity-capture";
parityCapture();
import { expect, test, type Page } from "@playwright/test";

const at = "2026-12-25T04:00:00Z", useCase = "use-case:simple-rag", digest = (c: string) => `sha256:${c.repeat(64)}`;
const approval = { schema_version: "aigp.console.native-approval.v1", use_case_ref: useCase, version: 2, settings_artifact_digest: digest("a"),
  approved_by_ref: "user:controller", approved_at: at, audit_ref: "audit:simple-rag:4", stack_artifact: { schema_version: "aigp.console.use-case-stack-artifact.v1",
    use_case_ref: useCase, stack_name: "aigp-demo-uc-simple-rag", template_ref: "template:simple-rag", template_digest: digest("c") } };
const changes = ["Add AgentRole AWS::IAM::Role", "Add DocsBucket AWS::S3::Bucket", "Add VectorCollection AWS::OpenSearchServerless::Collection",
  "Add KnowledgeBase AWS::Bedrock::KnowledgeBase", "Add AgentRuntime AWS::BedrockAgentCore::Runtime"];
const deploy = (stack_status: string, execution_status: string | null, progress: unknown = null, list = changes) => ({ use_case_ref: useCase, stack_name: "aigp-demo-uc-simple-rag",
  change_set_name: "aigp-v2", change_set_status: "CREATE_COMPLETE", change_set_reason: null, changes: list, parameters: [], execution_status, stack_status,
  stack_reason: null, progress, route_pending: false, route_ref: null, route_status: null, edges: [], region: "ap-southeast-1", settings_function: "gw-settings-apply",
  worker_function: "console-worker", observed_at: at });
const kinds = ["stack-digest-match", "gateway-enforced", "policies-active-and-equal", "rate-limits-equal", "target-ready", "runtime-on-approved-version", "hub-security", "cost-measured", "telemetry-seen"];
const shots = process.env.AIGP_UI_SHOTS;

async function mock(page: Page, read: () => unknown, onboarded: boolean) {
  await page.route("**/v1/execute/onboarding", route => route.fulfill({ json: [] }));
  await page.route("**/v1/control/native/settings-changes**", route => route.fulfill({ status: 501, json: { detail: "Not built yet" } }));
  await page.route("**/v1/control/native/settings?**", route => route.fulfill({ status: 501, json: { detail: "Not built yet" } }));
  await page.route("**/v1/control/layers**", route => route.fulfill({ status: 404, json: { detail: "Not Found" } }));
  await page.route("**/v1/control/releases/deployment-plan", route => route.fulfill({ status: 503, json: { detail: "The agent model is not enabled." } }));
  await page.route("**/v1/execute/native/onboarding", route => route.fulfill({ json: [{ schema_version: "aigp.console.native-onboarding.v1",
    approval, commands: [], onboarded_at: onboarded ? at : null }] }));
  await page.route("**/v1/execute/native/deploys/**", route => route.fulfill({ json: read() }));
  await page.route("**/v1/execute/native/settings-runs", route => route.fulfill({ json: { schema_version: "aigp.console.settings-save-result.v1",
    use_case_ref: useCase, settings_artifact_digest: digest("a"), outcome: "effective", reasons: [], audit_digest: digest("d"), observed_at: at } }));
  await page.route("**/v1/execute/native/check-live/**", route => route.fulfill({ json: { schema_version: "aigp.console.native-live-check.v1",
    use_case_ref: useCase, approval, live: true, cost_pending: false, checked_by_ref: "user:executor", checked_at: at,
    rows: kinds.map(kind => ({ kind, outcome: "PASS", detail: `${kind} detail`, observed_at: at, expected: false })) } }));
}

test("Onboarding: the stack deploy shows open, one plain line per resource with its status and usual time", async ({ page }) => {
  const progress = { resources_total: 5, resources_complete: 2, in_progress: ["KnowledgeBase"],
    latest_event: { logical_id: "KnowledgeBase", status: "CREATE_IN_PROGRESS", reason: null, at } };
  let executed = false;
  await mock(page, () => executed ? deploy("CREATE_IN_PROGRESS", "EXECUTE_IN_PROGRESS", progress) : deploy("REVIEW_IN_PROGRESS", "AVAILABLE"), false);
  await page.route("**/v1/execute/native/deploys/**/execute", route => { executed = true; return route.fulfill({ json: deploy("CREATE_IN_PROGRESS", "EXECUTE_IN_PROGRESS", progress) }); });
  await page.goto("/onboarding");
  await page.getByRole("button", { name: "Approve and deploy", exact: true }).click();  // the Deploy node's one action
  const resources = page.getByRole("group", { name: "Stack resources" });
  await expect(resources).toBeVisible();  // open while it deploys, no click
  await expect(resources.getByRole("button")).toHaveCount(5);
  await expect(resources).toContainText("Agent Runtime");
  await resources.getByRole("button", { name: /Knowledge base/ }).click();
  await expect(page.getByRole("complementary", { name: "Tile detail" }).first()).toContainText("usually takes 10 to 15 min");
  await expect(page.getByText("2 of 5 resources done", { exact: false }).first()).toBeVisible();
  await expect(page.getByRole("list", { name: "Execute flow steps" }).locator("li strong")).toHaveText(["Deploy", "Settings run", "Check it's live"]);
  await expect(page.getByRole("button", { name: "Create change set" })).toHaveCount(0);  // no loose buttons
  await expect(page.getByRole("button", { name: /^(Execute and verify|Verify)$/ })).toHaveCount(0);
  if (shots) await page.screenshot({ path: `${shots}/onboarding-running-${test.info().project.name}.png`, fullPage: true });
});

test("Onboarding: once deployed, every step reads Done and the resources fold away", async ({ page }) => {
  await mock(page, () => deploy("CREATE_COMPLETE", "EXECUTE_COMPLETE"), true);
  await page.goto("/onboarding");
  // Every node is done, so the last one (Check it's live) is open, with its own action.
  await page.getByRole("region", { name: "Check it's live detail" }).getByRole("button", { name: "Check it's live (native)" }).click();
  await expect(page.getByRole("table", { name: "Native Check it's live rows" })).toBeVisible();
  const steps = page.getByRole("list", { name: "Execute flow steps" });
  await expect(steps.getByText("Done", { exact: true })).toHaveCount(3);
  await expect(page.getByRole("group", { name: "Stack resources" })).toBeHidden();  // Deploy's panel is closed once done
  if (shots) await page.screenshot({ path: `${shots}/onboarding-done-${test.info().project.name}.png`, fullPage: true });
});

test("Onboarding resumes from AWS state: a COMPLETE stack with settings not written runs the settings run without a click", async ({ page }) => {
  await mock(page, () => deploy("CREATE_COMPLETE", "EXECUTE_COMPLETE"), false);
  let runs = 0;
  await page.route("**/v1/execute/native/settings-runs", route => { runs += 1; return route.fulfill({ json: { schema_version: "aigp.console.settings-save-result.v1",
    use_case_ref: useCase, settings_artifact_digest: digest("a"), outcome: "effective", reasons: [], audit_digest: digest("d"), observed_at: at } }); });
  await page.goto("/onboarding");
  await expect(page.getByRole("table", { name: "Native Check it's live rows" })).toBeVisible();  // Check it's live ran next, no click
  expect(runs).toBe(1);
  await expect(page.getByLabel("Onboarding status use-case:simple-rag")).toHaveText("Live. Every check passed. Optional: Try a question in Check it's live.");
  await expect(page.getByRole("link", { name: /^Deploy running: use-case:simple-rag/ })).toBeVisible();  // the top bar badge
  await expect(page.getByText("Deploy API calls")).toHaveCount(0);
});

test("Onboarding: a failed settings run shows in its node, red and open, with its retry action", async ({ page }) => {
  await mock(page, () => deploy("CREATE_COMPLETE", "EXECUTE_COMPLETE"), false);
  await page.route("**/v1/execute/native/settings-runs", route => route.fulfill({ json: { schema_version: "aigp.console.settings-save-result.v1",
    use_case_ref: useCase, settings_artifact_digest: digest("a"), outcome: "not-effective", reasons: ["ValidationException: unexpected token"], audit_digest: digest("d"), observed_at: at } }));
  await page.goto("/onboarding");
  const panel = page.getByRole("region", { name: "Settings run detail" });
  await expect(panel.getByText("Settings run failed")).toBeVisible();
  await expect(panel).toContainText("ValidationException: unexpected token");
  await expect(panel.getByRole("button", { name: "Run settings artifact again" })).toBeVisible();
  await expect(page.getByLabel("Onboarding status use-case:simple-rag")).toContainText("Next: Settings run failed");
});

test("Onboarding: the flow shows only this plan's steps (no route, no knowledge base, an extra Lambda)", async ({ page }) => {
  const own = ["Add AgentRole AWS::IAM::Role", "Add ToolFunction AWS::Lambda::Function", "Add AgentRuntime AWS::BedrockAgentCore::Runtime",
    "Add ToolTarget AWS::BedrockAgentCore::GatewayTarget"];
  await mock(page, () => deploy("REVIEW_IN_PROGRESS", "AVAILABLE", null, own), false);
  await page.goto("/onboarding");
  const nodes = page.getByRole("list", { name: "Execute flow steps" }).locator("li strong");
  await expect(nodes).toHaveText(["Deploy", "Settings run", "Check it's live"]);  // no model route node: this plan has no new route
  await expect(page.getByLabel("Onboarding status use-case:simple-rag")).toHaveText("Allowed to deploy. Next: Deploy.");
  const panel = page.getByRole("region", { name: "Deploy detail" });
  await expect(panel).toContainText("4 to add, 0 to modify, 0 to remove");
  await expect(panel.locator(".deploy-column h3")).toHaveText(["Agent", "Lambda", "Security"]);  // service groups, no fixed list
  await expect(panel).toContainText("AWS::Lambda::Function");
  await expect(panel).not.toContainText("Knowledge base");
  await expect(panel.getByRole("button", { name: "Approve and deploy" })).toBeEnabled();
});

test("Controls in action: sections carry their accent (act here, live, needs attention)", async ({ page }) => {
  await mock(page, () => deploy("CREATE_COMPLETE", "EXECUTE_COMPLETE"), true);
  await page.route("**/v1/execute/native/pause**", route => route.fulfill({ json: { schema_version: "aigp.console.pause-forbid.v1", use_case_ref: useCase,
    state: "running", forbid_policy_name: null, policy_status: null, status_reasons: [], reason: null, observed_at: at } }));
  await page.route("**/v1/execute/native/metrics**", route => route.fulfill({ status: 501, json: { detail: "Not built yet" } }));
  await page.route("**/v1/execute/cost**", route => route.fulfill({ status: 503, json: { detail: "Cost is not wired in this test." } }));
  await page.route("**/v1/execute/rate-usage**", route => route.fulfill({ status: 503, json: { detail: "Rate usage is not wired in this test." } }));
  await page.goto("/dashboard?tab=controls");
  await expect(page.locator('[data-tone="act"]').first()).toBeVisible();
  await expect(page.locator('[data-tone="attention"]').first()).toBeVisible();
  if (shots) await page.screenshot({ path: `${shots}/controls-in-action-${test.info().project.name}.png`, fullPage: true });
});

// The deploy view by eye: a stack with no knowledge base but a DynamoDB table and an RDS instance (generic grouping),
// running, failed and done. Screenshots only when AIGP_UI_SHOTS is set.
const ownStack = ["Add Key AWS::KMS::Key", ...["A", "B", "C", "D", "E"].map(id => `Add Role${id} AWS::IAM::Role`), "Add Orders AWS::DynamoDB::Table",
  "Add OrdersDb AWS::RDS::DBInstance", "Add Seed Custom::SeedData", "Add SeedFunction AWS::Lambda::Function", "Add AgentRuntime AWS::BedrockAgentCore::Runtime",
  "Add ToolTarget AWS::BedrockAgentCore::GatewayTarget", "Add AppLogs AWS::Logs::LogGroup"];
const ownEdges = ["Orders Key", "OrdersDb Key", "OrdersDb Orders", "RoleA Key", "SeedFunction RoleA", "Seed SeedFunction", "Seed OrdersDb", "AgentRuntime RoleB",
  "AgentRuntime Orders", "AgentRuntime OrdersDb", "ToolTarget AgentRuntime", "AppLogs Key"];
const t0 = Date.now() - 120_000;  // the fixture's deploy started two minutes ago, so running times read like a real deploy
const ev = (logical_id: string, status: string, s: number, reason: string | null = null) => ({ logical_id, status, reason, at: new Date(t0 + s * 1000).toISOString() });
const done = (id: string, from: number, to: number) => [ev(id, "CREATE_COMPLETE", to), ev(id, "CREATE_IN_PROGRESS", from)];
const early = [...done("AppLogs", 12, 20), ...["A", "B", "C", "D", "E"].flatMap(id => done(`Role${id}`, 11, 30)), ...done("Orders", 12, 40), ...done("Key", 1, 10),
  ev("aigp-demo-uc-simple-rag", "CREATE_IN_PROGRESS", 0)];
for (const [name, read, onboarded] of [
  ["running", () => deploy("CREATE_IN_PROGRESS", "EXECUTE_IN_PROGRESS", { resources_total: 13, resources_complete: 9, in_progress: ["OrdersDb", "SeedFunction"],
    latest_event: null, events: [ev("SeedFunction", "CREATE_IN_PROGRESS", 31), ev("OrdersDb", "CREATE_IN_PROGRESS", 41), ...early] }, ownStack), false],
  ["failed", () => ({ ...deploy("ROLLBACK_COMPLETE", "EXECUTE_FAILED", { resources_total: 13, resources_complete: 9, in_progress: [], latest_event: null,
    events: [ev("OrdersDb", "CREATE_FAILED", 95, "Resource handler returned message: \"The DB instance class db.t2.micro is not supported for engine postgres 16.3\""),
      ...done("SeedFunction", 31, 38), ev("OrdersDb", "CREATE_IN_PROGRESS", 41), ...early] }, ownStack), stack_reason: "OrdersDb: The DB instance class is not supported" }), false],
  ["done", () => deploy("CREATE_COMPLETE", "EXECUTE_COMPLETE", null, ownStack), true],
] as const) test(`Deploy view (${name}): tiles grouped by service with needs arrows`, async ({ page }) => {
    await mock(page, () => ({ ...read(), edges: ownEdges }), onboarded);
    await page.setViewportSize({ width: 1440, height: 1000 });
    await page.goto("/onboarding");
    if (name === "done") await page.getByRole("button", { name: /Deploy/ }).first().click();
    const canvas = page.getByRole("group", { name: "Stack resources" });
    await expect(canvas.locator(".deploy-column h3")).toHaveText(["Security", "DynamoDB", "Logs and traces", "Lambda", "RDS", "Agent", "Custom"]);
    await expect(canvas).not.toContainText("Knowledge");
    await expect(canvas.locator("svg path[d]")).not.toHaveCount(0);
    if (name === "failed") await expect(canvas).toContainText("not started (needs Database)");
    if (name === "running") await canvas.getByRole("button", { name: /Database/ }).click();
    if (shots) await page.getByRole("region", { name: "Deploy detail" }).screenshot({ path: `${shots}/exec-deploy-view-${name}.png` });
  });
