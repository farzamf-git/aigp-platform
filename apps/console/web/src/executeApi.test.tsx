// Unit tests for the Execute screens' rules: unavailable routes, roll back to v<N-1>,
// the monthly budget read, the Control-only resume and the coming-soon Durable workflows page.
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { renderToStaticMarkup } from "react-dom/server";
import { ApiError, configureMutationIdentity, configureTokenProvider, invalidateSessionRequests } from "./api";
import type * as Wire from "./contracts.generated";
import * as execute from "./executeApi";
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { HubEvents } from "./ControllerWorkspace";
import { ControlsInAction, Cost, CostEstimates, DurableComingSoon, createChangeSetThrough, executeAndVerify, explainRows, failureHint, nativeRollbackRequest, type ChangeProgress, type VerifyStep } from "./ExecuteWorkspace";

beforeEach(() => {
  const pending = new Map<string, string>();
  vi.stubGlobal("sessionStorage", { getItem: (key: string) => pending.get(key) ?? null,
    setItem: (key: string, value: string) => pending.set(key, value), removeItem: (key: string) => pending.delete(key) });
  configureMutationIdentity("issuer:fixture/client:fixture/actor:1");
  configureTokenProvider(async () => "opaque-test-token");
});
afterEach(() => { invalidateSessionRequests(); vi.unstubAllGlobals(); vi.restoreAllMocks(); });

const json = (body: unknown, status = 200) => new Response(JSON.stringify(body), { status, headers: { "content-type": "application/json" } });
const digest = `sha256:${"a".repeat(64)}`;
const entry = (state: Wire.OnboardingState, version: number): Wire.OnboardingEntry => ({ use_case_ref: "use-case:demo", state, last_check: null, rollback_candidate: false, allowed: {
  schema_version: "aigp.console.allowed-to-deploy.v1", use_case_ref: "use-case:demo", candidate_ref: `candidate:demo:${version}`, version, approved_digest: digest,
  approved_by_ref: "user:controller", approved_at: "2026-12-21T09:00:00Z", deploy_notes: "Deploy the stack.", rollback_from_version: null,
  commands: [{ step: 1, description: "Deploy", command: "aws cloudformation deploy" }] } });

describe("Execute reads", () => {
  it("keeps a 404 as an error, never as unavailable", async () => {
    vi.stubGlobal("fetch", vi.fn().mockResolvedValue(json({ detail: "Not Found" }, 404)));
    await expect(execute.cost("use-case:demo")).rejects.toThrow("Not Found");
  });
  it("shows a route not built yet (503) as unavailable with the server's reason", async () => {
    vi.stubGlobal("fetch", vi.fn().mockResolvedValue(json({ detail: "not built yet: lane 3.L" }, 503)));
    expect(await execute.onboardingEntries()).toEqual({ status: "unavailable", reason: "not built yet: lane 3.L" });
  });
  it("keeps other failures as errors", async () => {
    vi.stubGlobal("fetch", vi.fn().mockResolvedValue(json({ detail: "You may not read this." }, 403)));
    await expect(execute.onboardingEntries()).rejects.toThrow("You may not read this.");
  });
});

describe("roll back", () => {
  it("rolls an onboarded v<N> back to v<N-1> with a reason", () => {
    expect(execute.rollbackRequest(entry("onboarded", 4), " bad release ")).toEqual({ use_case_ref: "use-case:demo", from_version: 4, to_version: 3, reason: "bad release" });
  });
  it("refuses v1, a use case not yet onboarded, or no reason", () => {
    expect(execute.rollbackRequest(entry("onboarded", 1), "x")).toBeNull();
    expect(execute.rollbackRequest(entry("allowed-to-deploy", 4), "x")).toBeNull();
    expect(execute.rollbackRequest(entry("onboarded", 4), "  ")).toBeNull();
  });
  it("also rolls back a rollback candidate whose later health gate failed", () => {
    expect(execute.rollbackRequest({ ...entry("check-failed", 4), rollback_candidate: true }, "health")?.to_version).toBe(3);
  });
});

describe("budget, resume and durable workflows", () => {
  it("reads the monthly budget in effect and keeps a missing one unknown", () => {
    const field = (name: string, value: unknown): Wire.ControlFieldLayers => ({ field: name, hub: 200, spoke: null, use_case: null, in_effect: value, in_effect_level: "hub", tightenable: true });
    expect(execute.monthlyBudget({ fields: [field("budget.monthly_use_case_usd", "150")] })).toBe("150");
    expect(execute.monthlyBudget({ fields: [field("budget.monthly_use_case_usd", null)] })).toBeNull();
    expect(execute.monthlyBudget(undefined)).toBeNull();
  });
  it("lets only the Control persona resume an automatic pause", () => {
    expect(execute.canResume(["controller"])).toBe(true);
    expect(execute.canResume(["executor", "builder"])).toBe(false);
  });
  it("shows Durable workflows as coming soon", () => {
    expect(renderToStaticMarkup(<DurableComingSoon />)).toContain("Coming soon");
  });
});

describe("Controls in action on native use cases", () => {
  const plan = (version: number) => ({ approval: { use_case_ref: "use-case:demo", version } }) as Wire.NativeOnboardingPlan;
  it("rolls a native v<N> back to v<N-1> only with a reason, never below v1", () => {
    expect(nativeRollbackRequest(plan(3), " bad answers ")).toEqual({ use_case_ref: "use-case:demo", from_version: 3, to_version: 2, reason: "bad answers" });
    expect(nativeRollbackRequest(plan(1), "bad")).toBeNull();
    expect(nativeRollbackRequest(plan(2), " ")).toBeNull();
  });
});

describe("Execute and verify", () => {
  const plan = { approval: { use_case_ref: "use-case:demo", version: 2, settings_artifact_digest: digest } } as Wire.NativeOnboardingPlan;
  const deploy = (stack_status: string | null, execution_status: string | null = null, stack_reason: string | null = null) => ({ status: "available" as const,
    data: { use_case_ref: "use-case:demo", stack_name: "stack", change_set_name: "aigp-v2", change_set_status: null, change_set_reason: null,
      execution_status, changes: [], parameters: [], route_pending: false, route_ref: null, route_status: null, stack_status, stack_reason, progress: null, edges: [], custom_functions: [], region: null, settings_function: null, worker_function: null, observed_at: "2026-12-24T10:00:00Z" } });
  const saved = (outcome: Wire.SettingsOutcome, reasons: string[] = []) => ({ outcome, reasons }) as unknown as Wire.SettingsSaveResult;
  const run = async (states: ReturnType<typeof deploy>[], settings: Wire.SettingsSaveResult) => {
    const steps: VerifyStep[] = [], reads = [...states];
    const calls = { deployState: vi.fn(async () => reads.length > 1 ? reads.shift()! : reads[0]), executeChangeSet: vi.fn(async () => reads[0].data),
      runSettings: vi.fn(async () => settings), nativeSettings: vi.fn(), wait: async () => undefined };
    const passed = await executeAndVerify(plan, step => steps.push(step), calls);
    return { passed, calls, last: steps[steps.length - 1] };
  };
  it("executes, waits for the stack, runs the settings artifact, then hands over to Check it's live", async () => {
    const { passed, calls, last } = await run([deploy("UPDATE_COMPLETE", "AVAILABLE"), deploy("UPDATE_IN_PROGRESS", "EXECUTE_IN_PROGRESS"), deploy("UPDATE_COMPLETE", "EXECUTE_COMPLETE")], saved("effective"));
    expect(passed).toBe(true);
    expect(calls.executeChangeSet).toHaveBeenCalledOnce();
    expect(last).toMatchObject({ name: "Run settings artifact", state: "done" });
  });
  it("stops at the first failure with its reason: a rolled-back stack runs no settings", async () => {
    const { passed, calls, last } = await run([deploy("UPDATE_COMPLETE", "AVAILABLE"), deploy("UPDATE_ROLLBACK_COMPLETE", "EXECUTE_FAILED", "Role: denied")], saved("effective"));
    expect(passed).toBe(false);
    expect(last).toEqual({ name: "Stack settles", state: "failed", detail: "Role: denied" });
    expect(failureHint("Role: User is not authorized to perform iam:CreateRole")).toMatch(/ask the platform owner/);
    expect(calls.runSettings).not.toHaveBeenCalled();
  });
  it("skips Execute on a deployed stack (Verify) and fails the settings step with its reasons", async () => {
    const { passed, calls, last } = await run([deploy("CREATE_COMPLETE")], saved("not-effective", ["policy p is UPDATING"]));
    expect(passed).toBe(false);
    expect(calls.executeChangeSet).not.toHaveBeenCalled();
    expect(last).toEqual({ name: "Run settings artifact", state: "failed", detail: "policy p is UPDATING" });
  });
  it("resumes a stack already deploying and skips the settings run when live settings equal the approved ones", async () => {
    const { createHash } = await import("node:crypto");
    const definition = 'permit(principal, action, resource == AgentCore::Gateway::"g");';
    const live = (hash: string) => ({ status: "available" as const, data: { status: "available", policies: [{ name: "p", status: "ACTIVE", definition_digest: hash, status_reasons: [] }],
      rate_limits: [{ name: "r", status: "ACTIVE", status_reasons: [] }] } as unknown as Wire.NativeSettingsRead });
    const artifact = { digest, cedar_policies: [{ name: "p", definition }], guardrail_rules: [], rate_limits: [{ name: "r" }] } as unknown as Wire.SettingsChangeArtifact;
    for (const [hash, runs] of [[`sha256:${createHash("sha256").update(definition).digest("hex")}`, 0], ["sha256:other", 1]] as const) {
      const reads = [deploy("CREATE_IN_PROGRESS", "EXECUTE_IN_PROGRESS"), deploy("CREATE_COMPLETE", "EXECUTE_COMPLETE")];
      const calls = { deployState: vi.fn(async () => reads.length > 1 ? reads.shift()! : reads[0]), executeChangeSet: vi.fn(), runSettings: vi.fn(async () => saved("effective")),
        nativeSettings: vi.fn(async () => live(hash)), settingsChanges: vi.fn(async () => ({ status: "available" as const, data: [artifact] })), wait: async () => undefined };
      expect(await executeAndVerify(plan, () => undefined, calls)).toBe(true);
      expect(calls.executeChangeSet).not.toHaveBeenCalled();
      expect(calls.runSettings).toHaveBeenCalledTimes(runs);
    }
  });
  it("refuses to verify when no change set is ready and no stack exists", async () => {
    const { passed, last } = await run([deploy(null)], saved("effective"));
    expect(passed).toBe(false);
    expect(last).toMatchObject({ name: "Execute change set", state: "failed" });
  });
});

describe("Create change set through a new model route", () => {
  const state = (route_pending: boolean, change_set_status: string | null = route_pending ? null : "CREATE_COMPLETE"): Wire.StackDeployState => ({ use_case_ref: "use-case:demo", stack_name: "stack",
    change_set_name: "aigp-v2", change_set_status, change_set_reason: null,
    execution_status: route_pending ? null : change_set_status === "CREATE_COMPLETE" ? "AVAILABLE" : "UNAVAILABLE", changes: [], parameters: [], route_pending,
    route_ref: route_pending ? "route:r-abc" : null, route_status: route_pending ? "UPDATE_IN_PROGRESS" : null,
    stack_status: null, stack_reason: null, progress: null, edges: [], custom_functions: [], region: null, settings_function: null, worker_function: null, observed_at: "2026-12-24T10:00:00Z" });
  const noRead = async () => { throw new Error("no deploy read expected"); };

  it("starts the route, shows its progress, then polls until the change set is created, in one click", async () => {
    const calls: boolean[] = [], progress: (ChangeProgress | null)[] = [];
    const answers = [state(true), state(true), state(false)];
    const created = await createChangeSetThrough("use-case:demo", item => progress.push(item), {
      createChangeSet: async (_ref, poll = false) => { calls.push(poll); return answers.shift()!; }, deployState: noRead, wait: async () => undefined });
    expect(calls).toEqual([false, true, true]);  // only the first call may start the routes-stack update
    expect(progress[0]).toMatchObject({ step: "Create model route", detail: "route:r-abc UPDATE_IN_PROGRESS", checks: 1 });
    expect(progress[1]).toMatchObject({ checks: 2 });
    expect(progress.at(-1)).toBeNull();
    expect(created.execution_status).toBe("AVAILABLE");
  });

  it("re-reads the deploy state every 5 s until the change set is CREATE_COMPLETE (live 24 Dec: stuck on CREATE_IN_PROGRESS)", async () => {
    const waits: number[] = [], reads = [state(false, "CREATE_IN_PROGRESS"), state(false, "CREATE_COMPLETE")];
    const created = await createChangeSetThrough("use-case:demo", () => undefined, {
      createChangeSet: async () => state(false, "CREATE_IN_PROGRESS"),
      deployState: async () => ({ status: "available" as const, data: reads.shift()! }), wait: async ms => { waits.push(ms); } });
    expect(waits).toEqual([5_000, 5_000]);
    expect(created).toMatchObject({ change_set_status: "CREATE_COMPLETE", execution_status: "AVAILABLE" });
  });

  it("stops after 20 min while the route is still pending, and after 10 min while the change set builds", async () => {
    await expect(createChangeSetThrough("use-case:demo", () => undefined, {
      createChangeSet: async () => state(true), deployState: noRead, wait: async () => undefined })).rejects.toThrow("after 20 min");
    await expect(createChangeSetThrough("use-case:demo", () => undefined, {
      createChangeSet: async () => state(false, "CREATE_PENDING"), deployState: async () => ({ status: "available" as const, data: state(false, "CREATE_IN_PROGRESS") }),
      wait: async () => undefined })).rejects.toThrow("after 10 min");
  });
});

describe("Estimated cost", () => {
  const period = (name: Wire.CostEstimatePeriod["period"], total: string | null): Wire.CostEstimatePeriod => ({ period: name, start: "2026-12-01", end: "2026-12-24",
    status: total === null ? "unknown" : "estimated", total_usd: total, components: { model: total, runtime: null }, unknown: ["runtime"],
    missing: total === null ? ["use-case:a 2026-12-10"] : [], reason: total === null ? "Unknown: 1 use-case days have no cost row." : null });
  const asOf = "2026-12-24T23:00:00Z";
  const read = (scope: string, body: Partial<Wire.CostEstimateRead>): execute.Read<Wire.CostEstimateRead> => ({ status: "available", data: {
    scope_ref: scope, spoke_ref: null, use_case_refs: [], as_of: null, label: null, periods: [], reason: null, ...body } });
  it("reads the v2 rows: one line per use case plus the AIGP platform line, total per row, Unknown components never $0", () => {
    const client = new QueryClient();
    client.setQueryData(["execute-cost-estimate", "use-case:a"], read("use-case:a", { as_of: asOf, label: "estimate, list price",
      periods: [period("yesterday", "1.5"), period("mtd", "9.5"), period("ytd", null)] }));
    client.setQueryData(["execute-cost-estimate", "hub"], read("hub", { as_of: asOf, use_case_refs: ["aigp"], periods: [period("yesterday", "3.0"), period("mtd", "4.0"), period("ytd", "4.0")] }));
    const html = renderToStaticMarkup(<QueryClientProvider client={client}><CostEstimates useCaseRefs={["use-case:a"]} /></QueryClientProvider>);
    expect(html).toContain("AIGP platform");
    expect(html).toContain("$1.50");
    expect(html).toContain("$3.00");
    expect(html).toContain("estimate, list price");
    expect(html).toContain("as of ");
    expect(html).toContain("MTD by component");
    expect(html).not.toContain("spoke:");
    expect(html).not.toContain("$0.00");
  });
});

describe("What Execute does", () => {
  const base = { use_case_ref: "use-case:demo", stack_name: "s", change_set_name: "c", change_set_reason: null, changes: [], parameters: [], route_pending: false,
    route_ref: null, route_status: null, stack_reason: null, progress: null, edges: [], custom_functions: [], region: null, settings_function: null, worker_function: null, observed_at: "2026-12-25T04:00:00Z" };
  const plan = { approval: { use_case_ref: "use-case:demo", version: 2, settings_artifact_digest: digest, stack_artifact: null } } as unknown as Wire.NativeOnboardingPlan;
  const input = { plan, steps: [], startedAt: {}, seen: new Set<string>(), change: null, changeError: null, changeStage: null, live: false, checking: false };
  it("builds the nodes from the plan: one Deploy node with the change set grouped by type, no route node without a route", () => {
    const data: Wire.StackDeployState = { ...base, change_set_status: "CREATE_COMPLETE", execution_status: "EXECUTE_IN_PROGRESS", stack_status: "CREATE_IN_PROGRESS",
      changes: ["Add Role AWS::IAM::Role", "Add Tool AWS::Lambda::Function", "Add Runtime AWS::BedrockAgentCore::Runtime"],
      progress: { resources_total: 3, resources_complete: 1, in_progress: ["Runtime"], latest_event: null, events: [] } };
    const rows = explainRows({ ...input, data, steps: [{ name: "Execute change set", state: "done", detail: "" }, { name: "Stack settles", state: "running", detail: "CREATE_IN_PROGRESS" }],
      startedAt: { "Stack settles": 1 }, seen: new Set(["Role"]) });
    expect(rows.map(row => [row.name, row.state])).toEqual([["Deploy", "running"], ["Settings run", "waiting"], ["Check it's live", "waiting"]]);
    expect(rows[0].groups?.map(group => [group.name, group.state])).toEqual([["Agent Runtime", "running"], ["IAM", "done"], ["Other resources", "waiting"]]);
    expect(rows[0].summary).toBe("Change set c: 3 to add, 0 to modify, 0 to remove.");
    expect(rows[0].started).toBe(1);
    expect(rows[0].technical).toContain("POST /v1/execute/native/deploys/use-case%3Ademo/execute");
  });
  it("shows the route node only for a plan with a route, and puts a change-set failure on the step it stopped at", () => {
    const rows = explainRows({ ...input, data: { ...base, route_ref: "route:x", change_set_status: null, execution_status: null, stack_status: null },
      changeError: "Model route route:x is still UPDATE_IN_PROGRESS after 20 min", changeStage: "Create model route" });
    expect(rows[0]).toMatchObject({ name: "Create model route profile", state: "failed", detail: expect.stringContaining("after 20 min") });
    expect(rows.map(row => [row.name, row.state])).toEqual([["Create model route profile", "failed"], ["Deploy", "waiting"], ["Settings run", "waiting"], ["Check it's live", "waiting"]]);
  });
});


describe("Estimate since label", () => {
  it("labels MTD and YTD that start at the hub's estimate start, not the month or year start", async () => {
    const { since } = await import("./ExecuteWorkspace");
    expect(since({ period: "mtd", start: "2026-12-25" })).toBe(" since 25 Dec");
    expect(since({ period: "ytd", start: "2026-12-25" })).toBe(" since 25 Dec");
    expect(since({ period: "mtd", start: "2026-12-01" })).toBe("");
    expect(since({ period: "yesterday", start: "2026-12-25" })).toBe("");
  });
});

describe("Controls in action and History reads", () => {
  // A cached failed read; retryOnMount false keeps the error on the first render.
  const failed = (status: number) => {
    const client = new QueryClient({ defaultOptions: { queries: { retryOnMount: false } } });
    client.getQueryCache().build(client, { queryKey: ["execute-cost", "use-case:a"] }).setState({ status: "error", error: new ApiError("execute:read is not permitted", status) });
    return renderToStaticMarkup(<QueryClientProvider client={client}><Cost useCaseRef="use-case:a" show="mtd" /></QueryClientProvider>);
  };
  it("shows MTD, YTD and As of from the cost rollup read", () => {
    const client = new QueryClient();
    client.setQueryData(["execute-cost", "use-case:a"], { status: "available", data: { source_ref: "cost-rollup", observed_at: "2026-12-30T03:00:00Z", items: [{
      use_case_ref: "use-case:a", label: "estimate, list price", as_of: "2026-12-30T02:00:00Z", currency: "USD", month_to_date: "3", year_to_date: "4.5",
      status: "available", reason: null, observed_at: "2026-12-30T03:00:00Z" }] } });
    const cell = (show: "ytd" | "mtd" | "as_of") => renderToStaticMarkup(<QueryClientProvider client={client}><Cost useCaseRef="use-case:a" show={show} /></QueryClientProvider>);
    expect([cell("mtd"), cell("ytd")]).toEqual(["$3.00", "$4.50"]);
    expect(cell("as_of")).toContain("2026");
  });
  it("shows a cost read the role may not make (403) as not visible, and keeps other failures as errors", () => {
    expect(failed(403)).toContain("Not visible to your role");
    expect(failed(403)).not.toContain("execute:read is not permitted");
    expect(failed(500)).toContain("execute:read is not permitted");
  });
  it("shows Gateway targets and rollbacks the role may not read (403) as not visible, in the boxes and the summary", () => {
    const client = new QueryClient({ defaultOptions: { queries: { retryOnMount: false } } });
    client.setQueryData(["native-onboarding"], { status: "available", data: [] });
    for (const key of ["execute-gateway-targets", "execute-rollbacks"])
      client.getQueryCache().build(client, { queryKey: [key] }).setState({ status: "error", error: new ApiError("execute:read is not permitted", 403) });
    const html = renderToStaticMarkup(<QueryClientProvider client={client}><ControlsInAction /></QueryClientProvider>);
    expect(html).not.toContain("execute:read is not permitted");
    expect(html.split("Not visible to your role").length - 1).toBe(6);  // two summary tiles, two badges, two boxes
    expect(html.split('data-tone="neutral">Not visible').length - 1).toBe(2);  // both not-visible badges are neutral, not green
  });
  it("lists the hub's control-set events newest first", () => {
    const client = new QueryClient();
    const event = (n: number): Wire.ControlEvent => ({ action: "control_set_saved", actor_ref: "user:controller", authorization_decision_ref: `decision:${n}`,
      event_ref: `event:hub@${n}`, evidence_refs: [], observed_at: `2026-12-2${n}T10:00:00Z`, profile_ref: `hub@${n}`, scope_ref: "hub" });
    client.setQueryData(["control-events", "hub"], [event(1), event(3), event(2)]);
    const html = renderToStaticMarkup(<QueryClientProvider client={client}><HubEvents /></QueryClientProvider>);
    expect(html).toContain("Control-set events (3), newest first");
    expect(html.indexOf("event:hub@3")).toBeLessThan(html.indexOf("event:hub@1"));
  });
});
