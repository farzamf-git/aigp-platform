// Render tests for the native views: unavailable reads show their reason and no values, native Check it's live shows
// every row with both approved digests and triage advice on a failure, and the Build preview shows both artifacts,
// the rendered Cedar and each conflict.
import { describe, expect, it } from "vitest";
import { renderToStaticMarkup } from "react-dom/server";
import type * as Wire from "./contracts.generated";
import { AgentAnswer, ApprovalDigests, BlockedByPolicy, LiveSettingsTables, NATIVE_CHECK, NativeLiveRows, ReadBoundary, onboardingStatus, onboardingTone, resourceRows } from "./NativeViews";
import { RenderedPreview } from "./BuildPage";
import { CandidateCheckRows } from "./ControllerWorkspace";

const at = "2026-12-22T10:00:00Z", digest = (c: string) => `sha256:${c.repeat(64)}`;
const approval: Wire.NativeApproval = { schema_version: "aigp.console.native-approval.v1", use_case_ref: "use-case:demo", version: 3,
  settings_artifact_digest: digest("a"), approved_by_ref: "user:controller", approved_by_name: "ana@example.com", approved_at: at, audit_ref: "audit:demo:7",
  stack_artifact: { schema_version: "aigp.console.use-case-stack-artifact.v1", use_case_ref: "use-case:demo", stack_name: "aigp-demo-uc-demo", template_ref: "template:demo", template_digest: digest("b") } };
const rows = (failed: Wire.NativeLiveCheckKind[]): Wire.NativeLiveCheckRow[] => (Object.keys(NATIVE_CHECK) as Wire.NativeLiveCheckKind[]).filter(kind => kind !== "route-cap-enforced")  // only with a model route
  .map(kind => ({ kind, outcome: failed.includes(kind) ? "UNKNOWN" : "PASS", detail: `${kind} detail`, observed_at: at, expected: false }));
const result = (failed: Wire.NativeLiveCheckKind[]): Wire.NativeLiveCheckResult => ({ schema_version: "aigp.console.native-live-check.v1", use_case_ref: "use-case:demo",
  approval, rows: rows(failed), live: failed.length === 0, cost_pending: false, checked_by_ref: "user:executor", checked_at: at });

describe("native views", () => {
  it("shows an unavailable live read with its reason and no tables", () => {
    const html = renderToStaticMarkup(<LiveSettingsTables live={{ schema_version: "aigp.console.native-settings.v1", use_case_ref: "use-case:demo", gateway_ref: "gateway:demo",
      status: "unavailable", reason: "GetPolicyEngine AccessDenied", engine_mode: null, policies: [], rate_limits: [], gateway_targets: [], observed_at: at }} />);
    expect(html).toContain("GetPolicyEngine AccessDenied");
    expect(html).not.toContain("Cedar policies");
  });
  it("shows every native row and both approved digests; live when all pass", () => {
    const html = renderToStaticMarkup(<NativeLiveRows result={result([])} />);
    for (const row of result([]).rows) expect(html).toContain(NATIVE_CHECK[row.kind]);
    expect(html).toContain(digest("a"));
    expect(html).toContain(digest("b"));
    expect(html).toContain("Live: every row passed");
    expect(html).not.toContain("observability_triage");
  });
  it("counts UNKNOWN as a failure and adds triage advice on a failed row", () => {
    const html = renderToStaticMarkup(<NativeLiveRows result={result(["policies-active-and-equal"])} />);
    expect(html).toContain("Not live: 1 row did not pass");
    expect(html).toContain("observability_triage");
    expect(html).toContain("AI agent");
  });
  it("labels each summary chip with its row's own result: UNKNOWN amber, FAIL red", () => {
    const unknown = result(["retention-in-effect"]);
    const html = renderToStaticMarkup(<NativeLiveRows result={unknown} />);
    expect(html).toContain("log retention unknown");
    expect(html).not.toContain("log retention failed");
    const failedRow = { ...unknown, rows: unknown.rows.map(row => row.kind === "retention-in-effect" ? { ...row, outcome: "FAIL" as const } : row) };
    expect(renderToStaticMarkup(<NativeLiveRows result={failedRow} />)).toContain("log retention failed");
  });
  it("sums up the rows, keeps the non-PASS rows in the open table and names an expected row pending without triage", () => {
    const pending = result(["cost-measured"]);
    const html = renderToStaticMarkup(<NativeLiveRows result={{ ...pending, live: true, cost_pending: true,
      rows: pending.rows.map(row => row.kind === "cost-measured" ? { ...row, expected: true } : row) }} />);
    expect(html).toContain("11 of 12 passed");
    expect(html).toContain("cost pending");
    expect(html).toContain("Passed checks (11)");
    expect(html).not.toContain("observability_triage");
  });
  it("shows the approver by name, then the digests and the approver ID in one panel", () => {
    const html = renderToStaticMarkup(<ApprovalDigests approval={approval} />);
    expect(html).toContain("ana@example.com on");
    expect(html).not.toContain("Technical details");
    expect(html.indexOf("ana@example.com on")).toBeLessThan(html.indexOf("Settings artifact"));
    expect(html).toContain("user:controller");
  });
  it("states one status line with one next action from the plan and the newest check", () => {
    const plan: Wire.NativeOnboardingPlan = { schema_version: "aigp.console.native-onboarding.v1", approval, commands: [], onboarded_at: null };
    expect(onboardingStatus(plan)).toMatch(/^Allowed to deploy\. Next: /);
    const pending = result(["cost-measured"]);
    expect(onboardingStatus({ ...plan, onboarded_at: at }, { ...pending, live: true, cost_pending: true }))
      .toBe("Live. Cost is measured (an estimate at list price) pending. Next: cost-measured detail");
    // UNKNOWN rows are pending (amber), never "failed"; an Onboarded use case shows one amber line naming them
    expect(onboardingStatus(plan, result(["target-ready"]))).toMatch(/^Not live yet: 1 check pending \(Gateway target\)\. Next: Gateway target is READY/);
    expect(onboardingStatus({ ...plan, onboarded_at: at }, result(["target-ready", "telemetry-seen"]))).toBe("Onboarded · 2 checks pending (Gateway target, telemetry)");
    expect(onboardingTone({ ...plan, onboarded_at: at }, result(["target-ready"]))).toBe("warning");
    const failing = result(["target-ready"]);
    const failed = { ...failing, rows: failing.rows.map(row => row.kind === "target-ready" ? { ...row, outcome: "FAIL" as const } : row) };
    expect(onboardingStatus(plan, failed)).toMatch(/^Not live: 1 check failed \(Gateway target\)\. Next: /);
    expect(onboardingTone(plan, failed)).toBe("error");
  });
  it("renders the agent's answer and source file, with the raw reply in data-json and Technical details", () => {
    const reply = { outcome: "answered", answer: "The office opens at 9.", citations: ["s3://kb/docs/harbour-lane.md"], fact: "Opens 09:00.", prompt_version: "3" };
    const html = renderToStaticMarkup(<AgentAnswer answer={reply} />);
    expect(html).toContain("The office opens at 9.");
    expect(html).toContain("Source: <code>harbour-lane.md</code>");
    expect(html).toContain("Technical details");
    const json = /data-json="([^"]*)"/.exec(html)?.[1].replaceAll("&quot;", '"');
    expect(JSON.parse(json ?? "{}")).toEqual(reply);
  });
  it("shows a Gateway 403 the agent names as the policy that blocked it, not an error", () => {
    const blocked = { outcome: "blocked", policy: "guard_in_prom", answer: null, citations: [] };
    expect(renderToStaticMarkup(<AgentAnswer answer={blocked} />)).toContain("Blocked by: Prompt attack guardrail");
    expect(renderToStaticMarkup(<AgentAnswer answer={{ ...blocked, trace_id: "6b33b1f0d2b18d382f588298e9b7c037" }} />)).toContain("6b33b1f0d2b18d382f588298e9b7c037");
    expect(renderToStaticMarkup(<AgentAnswer answer={{ ...blocked, outcome: "guard_error", policy: null }} />)).toContain("Guardrail could not be evaluated");
    expect(renderToStaticMarkup(<AgentAnswer answer={{ ...blocked, outcome: "default_deny", policy: null }} />)).toContain("No policy allows this call");
  });
  it("lists blocked-by-policy rows with faults apart, and a failed read as unknown", () => {
    const read = { schema_version: "aigp.console.native-metrics.v1", use_case_ref: "use-case:demo", window_start: "2026-12-28T00:00:00Z", window_end: "2026-12-29T00:00:00Z",
      observed_at: "2026-12-29T00:00:00Z", status: "available", reason: null, allow_decisions: 3, deny_decisions: 1, no_determining_policies: 2, throttles: 0,
      policy_blocks: [{ label: "max_tokens cap", kind: "blocked", count: 1 }, { label: "Prompt attack guardrail: could not be evaluated", kind: "not_evaluated", count: 39 }],
      policy_blocks_reason: null } satisfies Wire.NativeMetricsRead;
    const html = renderToStaticMarkup(<BlockedByPolicy read={read} />);
    for (const text of ["max_tokens cap", "Prompt attack guardrail: could not be evaluated", "39", "No policy allows this call (default deny)", "not requests"]) expect(html).toContain(text);
    expect(renderToStaticMarkup(<BlockedByPolicy read={{ ...read, policy_blocks: null, policy_blocks_reason: "AccessDenied" }} />)).toContain("Unknown, not zero");
  });
  it("shows the build's two artifacts, its rendered Cedar and each conflict", () => {
    const html = renderToStaticMarkup(<RenderedPreview read={{ status: "available", data: {
      settings_artifact: { schema_version: "aigp.console.settings-change.v1", use_case_ref: "use-case:demo", digest: digest("c"), gateway_target: { name: "demo", target_ref: "target:demo" },
        rate_limits: [{ name: "rl-uc-rpm", dimension_keys: ["$.context.jwt.client_id"], entries: [{ values: ["client-1"], metric: "requests", limit: 60, period_seconds: 60 }] }],
        cedar_policies: [{ name: "aigp-use-case-demo-tools", definition: "permit(principal, action, resource);", enforcement_mode: "ACTIVE" }], guardrail_rules: [], agent_flags: {}, model_route: null, request_limits: null },
      stack_artifact: approval.stack_artifact,
      conflicts: [{ level: "hub", policy_name: "aigp-hub-max-tokens", need: "max_tokens 8192", reason: "The hub caps max_tokens at 4096." }], reason: null, check: null, record_design: [] } }} />);
    for (const text of [digest("c"), digest("b"), "aigp-use-case-demo-tools", "permit(principal, action, resource);", "rl-uc-rpm", "aigp-hub-max-tokens", "The hub caps max_tokens at 4096."])
      expect(html).toContain(text);
  });
  it("shows why the settings artifact cannot render yet", () => {
    const html = renderToStaticMarkup(<RenderedPreview read={{ status: "available", data: { settings_artifact: null, stack_artifact: null, conflicts: [], reason: "No owner Cognito client ID on the record.", check: null, record_design: [] } }} />);
    expect(html).toContain("No owner Cognito client ID on the record.");
  });
  it("shows each check row of both artifacts and blocks the approval on a failed row", () => {
    const html = renderToStaticMarkup(<CandidateCheckRows check={{ schema_version: "aigp.console.native-candidate-check.v1", use_case_ref: "use-case:demo",
      settings_artifact_digest: digest("a"), stack_template_digest: digest("b"), passed: false, checked_at: at,
      rows: [{ name: "cedar-dry-run", artifact: "settings", outcome: "FAIL", detail: "A permit beyond the catalogue", level: null }, { name: "guard-rules", artifact: "stack", outcome: "UNKNOWN", detail: "No change set yet", level: null }] }} />);
    for (const text of ["A row fails: the approval is blocked", digest("a"), digest("b"), "cedar-dry-run", "A permit beyond the catalogue", "UNKNOWN"]) expect(html).toContain(text);
  });
  it("shows the Build preview as unavailable until its route lands", () => {
    const html = renderToStaticMarkup(<RenderedPreview read={{ status: "unavailable", reason: "Not on this API yet (lane P5b): /v1/build/native/preview." }} />);
    expect(html).toContain("lane P5b");
    expect(html).toContain("Nothing is shown as met.");
  });
});

describe("a native read of the wrong shape", () => {
  it("fails that one panel with its reason, never the page (an error boundary per read)", () => {
    const boundary = new ReadBoundary({ what: "Audit chain", children: null });
    boundary.state = ReadBoundary.getDerivedStateFromError(new TypeError("data.records is not iterable"));
    const html = renderToStaticMarkup(<>{boundary.render()}</>);
    expect(html).toContain("Audit chain unreadable");
    expect(html).toContain("data.records is not iterable");
  });

  it("lists each stack resource in plain words with a status derived from the read and the resources seen running", () => {
    const changes = ["Add Role AWS::IAM::Role", "Add Kb AWS::Bedrock::KnowledgeBase", "Add Runtime AWS::BedrockAgentCore::Runtime", "Add Thing AWS::Foo::WidgetPool"];
    const progress: Wire.StackProgress = { resources_total: 4, resources_complete: 1, in_progress: ["Kb"],
      latest_event: { logical_id: "Runtime", status: "CREATE_FAILED", reason: "Role not ready", at }, events: [] };
    const { rows, betweenReads } = resourceRows(changes, progress, new Set(["Role"]), false);
    expect(rows.map(row => [row.name, row.state])).toEqual([["IAM role", "done"], ["Knowledge base", "running"], ["Agent Runtime", "failed"], ["Widget Pool", "waiting"]]);
    expect(rows[2].reason).toBe("Role not ready");
    expect(betweenReads).toBe(0);
    expect(resourceRows(changes, { ...progress, resources_complete: 2, latest_event: null }, new Set(), false).betweenReads).toBe(2);
    expect(resourceRows(changes, null, new Set(), true).rows.every(row => row.state === "done")).toBe(true);
  });
});
