// Native enforcement e2e (mocked routes): an unavailable agent shows its reason; native
// Check it's live shows each row and both approved digests and runs triage advice on a failed row; the AgentPanel
// streams steps and the answer; Pause stays pending until the forbid reads back ACTIVE.
import { parityCapture } from "./parity-capture";
parityCapture();
import { expect, test, type Page } from "@playwright/test";

const digest = (c: string) => `sha256:${c.repeat(64)}`, at = "2026-12-22T10:00:00Z", useCase = "use-case:simple-rag";
function check(...ids: string[]) { for (const id of ids) test.info().annotations.push({ type: "ui-check", description: id }); }
const entry = { use_case_ref: useCase, state: "allowed-to-deploy", last_check: null, rollback_candidate: false, allowed: {
  schema_version: "aigp.console.allowed-to-deploy.v1", use_case_ref: useCase, candidate_ref: "candidate:simple-rag:2", version: 2, approved_digest: digest("b"),
  approved_by_ref: "user:controller", approved_at: at, deploy_notes: "Deploy with the executor role.", rollback_from_version: null,
  commands: [{ step: 1, description: "Deploy the use-case stack", command: "aws cloudformation deploy --stack-name aigp-demo-uc-simple-rag" },
    { step: 2, description: "Run the settings artifact", command: `aigp settings run --artifact ${digest("a")}` }] } };
const kinds = ["gateway-enforced", "policies-active-and-equal", "rate-limits-equal", "target-ready", "runtime-on-approved-version", "hub-security", "cost-measured", "telemetry-seen"];
const notBuilt = (lane: string) => ({ status: 501, json: { detail: `Not built yet: lane ${lane} of the aigp build plan` } });
const sse = (events: [string, unknown][]) => ({ status: 200, headers: { "content-type": "text/event-stream" },
  body: events.map(([event, data]) => `event: ${event}\ndata: ${JSON.stringify(data)}\n\n`).join("") });
const proposal = { agent_id: "observability_triage", answer: "The policy read back UPDATING; wait for ACTIVE.", cited_docs: ["docs/runbooks/check-its-live.md"],
  rejected_citations: ["docs/invented.md"], docs_pack_digest: null, evaluation: null, model_ref: "model:claude", persona: "health", prompt_version: "observability_triage@1",
  proposed_configuration: {}, recommendations: ["Run Check it's live again"], status: "proposed", summary: "One policy is still updating." };

const nativePlan = (useCaseRef: string, version: number) => ({ schema_version: "aigp.console.native-onboarding.v1", onboarded_at: null,
  approval: { schema_version: "aigp.console.native-approval.v1", use_case_ref: useCaseRef, version, settings_artifact_digest: `sha256:${"a".repeat(64)}`,
    approved_by_ref: "user:controller", approved_at: "2026-12-21T09:00:00Z", audit_ref: `audit:${useCaseRef}:1`, stack_artifact: {
      schema_version: "aigp.console.use-case-stack-artifact.v1", use_case_ref: useCaseRef, stack_name: "aigp-demo-uc", template_ref: "template:uc",
      template_digest: `sha256:${"c".repeat(64)}` } },
  commands: [{ step: 1, description: "Deploy the use-case stack", command: "aws cloudformation deploy --stack-name aigp-demo-uc" }] });

async function mock(page: Page) {
  await page.route("**/v1/execute/onboarding", route => route.fulfill({ json: [entry] }));
  // The daily estimate has its own shape (a test's broader execute/cost** route would answer it otherwise).
  await page.route("**/v1/execute/cost-estimate**", route => route.fulfill({ json: { scope_ref: useCase, periods: [], reason: "Unknown: no estimate yet." } }));
  await page.route("**/v1/control/native/settings-changes**", route => route.fulfill(notBuilt("P5a")));
  await page.route("**/v1/control/layers**", route => route.fulfill({ status: 404, json: { detail: "Not Found" } }));
  await page.route("**/v1/control/releases/deployment-plan", route => route.fulfill({ status: 503, json: { detail: "The agent model is not enabled." } }));
  await page.route("**/v1/execute/native/check-live/**", route => route.fulfill({ json: {
    schema_version: "aigp.console.native-live-check.v1", use_case_ref: useCase, live: false, checked_by_ref: "user:executor", checked_at: at,
    approval: { schema_version: "aigp.console.native-approval.v1", use_case_ref: useCase, version: 2, settings_artifact_digest: digest("a"), approved_by_ref: "user:controller",
      approved_at: at, audit_ref: "audit:simple-rag:4", stack_artifact: { schema_version: "aigp.console.use-case-stack-artifact.v1", use_case_ref: useCase,
        stack_name: "aigp-demo-uc-simple-rag", template_ref: "template:simple-rag", template_digest: digest("c") } },
    rows: kinds.map(kind => ({ kind, outcome: kind === "policies-active-and-equal" ? "UNKNOWN" : "PASS", detail: `${kind} detail`, observed_at: at })) } }));
  await page.route("**/v1/observer/triage", route => route.fulfill(sse([
    ["step", { tool: "read_records", records_read: ["policies/aigp-uc-simple-rag-tools"] }],
    ["token", { text: "The policy read back UPDATING" }], ["final", { proposal, duration_ms: 2100, trace_url: null }]])));
}

test("Onboarding: unavailable settings artifact, native Check it's live rows with both digests, streamed triage advice", async ({ page }) => {
  check("native-01", "native-02", "native-03", "agent-01", "agent-02", "agent-03");
  await mock(page);
  // The native approval is the only Onboarding view (the legacy Use cases table is gone).
  await page.route("**/v1/execute/native/onboarding", route => route.fulfill({ json: [nativePlan(useCase, 2)] }));
  await page.goto("/onboarding");
  await expect(page.getByLabel("deployment_planning AI agent")).toContainText("Advice unavailable");
  await page.getByRole("button", { name: "Check it's live (native)" }).click();
  const rows = page.getByRole("table", { name: "Native Check it's live rows" });
  await expect(rows.getByRole("row")).toHaveCount(2);  // the header and the one non-PASS row; passed rows are collapsed
  await expect(page.getByText("Not live: 1 row did not pass. UNKNOWN counts as a failure.")).toBeVisible();
  // The approved digests sit in each approval's detail panel, behind Show hash.
  await expect(page.getByText(digest("a")).first()).toBeAttached();
  await expect(page.getByText(digest("c")).first()).toBeAttached();
  const agent = page.getByLabel("observability_triage AI agent");
  await expect(agent.getByText("AI agent", { exact: true })).toBeVisible();
  await expect(agent).toContainText("read_records");
  await expect(agent).toContainText("The policy read back UPDATING; wait for ACTIVE.");
  await expect(agent).toContainText("observability_triage@1");
  await expect(agent).toContainText("dropped: not in the docs pack");
});

test("Dashboard: Pause stays pending until the forbid reads back ACTIVE; metrics unavailable show the reason", async ({ page }) => {
  check("native-04", "native-05");
  await mock(page);
  let paused = false;
  await page.route("**/v1/execute/pause**", route => route.fulfill({ json: { routing_scope: useCase, overrides: [], blocking_target_refs: [], capped_target_refs: [],
    engine_active_without_override: [], engine_state: {}, expired_target_refs: [], failed_target_refs: {}, gateway_published: true } }));
  await page.route("**/v1/execute/native/pause**", route => route.fulfill({ json: { schema_version: "aigp.console.pause-forbid.v1", use_case_ref: useCase,
    state: paused ? "paused" : "running", forbid_policy_name: paused ? "aigp-pause-simple-rag" : null, policy_status: paused ? "ACTIVE" : null, status_reasons: [], reason: null, observed_at: at } }));
  await page.route("**/v1/execute/native/metrics**", route => route.fulfill(notBuilt("P7")));
  // Metrics now have their own section after Cost and Rate usage (one use-case table): answer those reads here, so the
  // local API's live CloudWatch calls do not hold the browser's connections while metrics wait.
  await page.route("**/v1/execute/cost**", route => route.fulfill({ status: 503, json: { detail: "Cost is not wired in this test." } }));
  await page.route("**/v1/execute/rate-usage**", route => route.fulfill({ status: 503, json: { detail: "Rate usage is not wired in this test." } }));
  await page.route("**/v1/execute/native/onboarding", route => route.fulfill({ json: [nativePlan(useCase, 2)] }));
  await page.goto("/dashboard?tab=controls");
  await expect(page.getByText("Not built yet: lane P7 of the aigp build plan").first()).toBeVisible();
  await page.route("**/v1/execute/native/forbids**", route => route.fulfill({ json: { schema_version: "aigp.console.pause-forbid.v1", use_case_ref: useCase,
    state: "pending", forbid_policy_name: "aigp-pause-simple-rag", policy_status: "CREATING", status_reasons: [], reason: null, observed_at: at } }));
  await page.getByRole("button", { name: `Pause ${useCase} (native)`, exact: true }).click();
  await expect(page.getByText("Pending: waiting for the forbid to read back ACTIVE").first()).toBeVisible({ timeout: 15_000 });
  paused = true;
  await expect(page.getByText("Paused (forbid aigp-pause-simple-rag ACTIVE)").first()).toBeVisible({ timeout: 15_000 });
});

test("Control: History and live settings show unavailable reasons, never values", async ({ page }) => {
  check("native-06", "native-07");
  await page.route("**/v1/control/native/audit**", route => route.fulfill(notBuilt("P5a")));
  await page.route("**/v1/execute/onboarding", route => route.fulfill({ json: [] }));
  await page.goto("/controller/overview");
  await expect(page.getByText("Not built yet: lane P5a of the aigp build plan").first()).toBeVisible();
});

test("Controls in action fit at 1500 px: one-line State and Traffic, Unknown cost with its reason in a popover, route targets name their use cases", async ({ page }) => {
  await mock(page);
  await page.setViewportSize({ width: 1500, height: 1200 });
  const why = "no cost row this month yet: the cost rollup has not priced this use case";
  await page.route("**/v1/execute/native/pause**", route => route.fulfill({ json: { schema_version: "aigp.console.pause-forbid.v1", use_case_ref: useCase,
    state: "running", forbid_policy_name: null, policy_status: null, status_reasons: [], reason: null, observed_at: at } }));
  await page.route("**/v1/execute/native/metrics**", route => route.fulfill(notBuilt("P7")));
  await page.route("**/v1/execute/rate-usage**", route => route.fulfill({ status: 503, json: { detail: "Rate usage is not wired in this test." } }));
  await page.route(url => url.pathname === "/v1/execute/cost", route => route.fulfill({ json: { source_ref: "cost-rollup", observed_at: at, items: [{ use_case_ref: useCase,
    label: "estimate, list price", as_of: null, month_to_date: null, year_to_date: null, status: "unavailable", reason: why, observed_at: at }] } }));
  await page.route("**/v1/execute/gateway-targets", route => route.fulfill({ json: { gateway_ref: "gateway:e2e", status: "available", reason: null, observed_at: at, targets: [
    { target_id: "T1", name: "aigp-route-r-1", status: "READY", use_case_ref: null, route_use_case_refs: [useCase], updated_at: null },
    { target_id: "T2", name: "aigp-route-r-2", status: "READY", use_case_ref: null, route_use_case_refs: [], updated_at: null },
    { target_id: "T3", name: "simple-rag-agent", status: "READY", use_case_ref: useCase, route_use_case_refs: [], updated_at: null }] } }));
  await page.route("**/v1/execute/native/onboarding", route => route.fulfill({ json: [{ ...nativePlan(useCase, 5), onboarded_at: at }] }));
  await page.goto("/dashboard?tab=controls");
  const uses = page.getByRole("table", { name: "Native use cases" });
  for (const word of ["Onboarded", "Running"]) {
    const box = await uses.getByText(word, { exact: true }).boundingBox();
    expect(box && box.height, `${word} stays on one line`).toBeLessThan(30);
  }
  const cost = page.getByRole("table", { name: "Cost and budget" });
  await expect(cost.getByText("Unknown", { exact: true }).first()).toBeVisible();
  for (const header of ["YTD cost", "MTD cost", "Monthly budget", "As of"]) {
    const box = await cost.getByRole("columnheader", { name: header }).boundingBox();
    expect(box && box.x + box.width, `${header} is inside the 1500 px window`).toBeLessThanOrEqual(1500);
  }
  await cost.getByText("Unknown", { exact: true }).first().click();
  await expect(page.getByText(why)).toBeVisible();
  await page.keyboard.press("Escape");
  const targets = page.getByRole("table", { name: "Gateway targets" });
  await expect(targets.getByRole("row", { name: /aigp-route-r-1/ })).toContainText(useCase);
  await expect(targets.getByRole("row", { name: /aigp-route-r-2/ })).toContainText("No use case yet");
  if (process.env.AIGP_DISPLAY_SHOTS) await page.screenshot({ path: `${process.env.AIGP_DISPLAY_SHOTS}/controls-in-action.png`, fullPage: true });
  await page.goto("/onboarding");
  await expect(page.getByText(/^a Console user on /).first()).toBeVisible();
  if (process.env.AIGP_DISPLAY_SHOTS) await page.screenshot({ path: `${process.env.AIGP_DISPLAY_SHOTS}/onboarding.png`, fullPage: true });
});
