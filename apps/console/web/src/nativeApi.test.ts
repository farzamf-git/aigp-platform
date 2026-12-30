// Unit tests for the native enforcement client: a lane not landed (501) or a route not on the API yet reads as
// unavailable with its reason; the Cedar diff, the pause pending state, build needs and the SSE parser.
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { configureMutationIdentity, configureTokenProvider, invalidateSessionRequests, streamOrJson } from "./api";
import type * as Wire from "./contracts.generated";
import * as native from "./nativeApi";
import { buildNeeds } from "./buildNeedsModel";

beforeEach(() => { configureMutationIdentity("issuer:fixture/client:fixture/actor:1"); configureTokenProvider(async () => "opaque-test-token"); });
afterEach(() => { invalidateSessionRequests(); vi.unstubAllGlobals(); });

const json = (body: unknown, status = 200) => new Response(JSON.stringify(body), { status, headers: { "content-type": "application/json" } });
const at = "2026-12-22T10:00:00Z";
const live = (policies: Wire.NativePolicyRead[]): Wire.NativeSettingsRead => ({ schema_version: "aigp.console.native-settings.v1", use_case_ref: "use-case:demo",
  gateway_ref: "gateway:demo", status: "available", reason: null, engine_mode: "ENFORCE", policies, rate_limits: [], gateway_targets: [], observed_at: at });
const policy = (name: string, digest: string, extra: Partial<Wire.NativePolicyRead> = {}): Wire.NativePolicyRead =>
  ({ policy_id: name, name, status: "ACTIVE", status_reasons: [], enforcement_mode: "ACTIVE", definition_digest: digest, ...extra });
const spec = (name: string, definition: string): Wire.CedarPolicySpec => ({ name, definition, enforcement_mode: "ACTIVE" });
const artifact = (cedar: Wire.CedarPolicySpec[]): Wire.SettingsChangeArtifact => ({ schema_version: "aigp.console.settings-change.v1", use_case_ref: "use-case:demo",
  digest: `sha256:${"b".repeat(64)}`, gateway_target: { name: "demo", target_ref: "target:demo" }, rate_limits: [], cedar_policies: cedar, guardrail_rules: [], agent_flags: {}, model_route: null, request_limits: null });

describe("native reads", () => {
  it("shows a declared route whose lane has not landed (501) as unavailable with the server's reason", async () => {
    vi.stubGlobal("fetch", vi.fn().mockResolvedValue(json({ detail: "Not built yet: lane P5a of the aigp build plan" }, 501)));
    await expect(native.nativeSettings("use-case:demo")).resolves.toEqual({ status: "unavailable", reason: "Not built yet: lane P5a of the aigp build plan" });
  });
  it("shows an agreed route that is not on the API yet (404) as unavailable, naming its lane", async () => {
    vi.stubGlobal("fetch", vi.fn().mockResolvedValue(json({ detail: "Not Found" }, 404)));
    const read = await native.settingsChanges("use-case:demo");
    expect(read).toMatchObject({ status: "unavailable" });
    expect(read.status === "unavailable" && read.reason).toContain("lane P5a");
  });
  it("keeps other failures as errors", async () => {
    vi.stubGlobal("fetch", vi.fn().mockResolvedValue(json({ detail: "Forbidden" }, 403)));
    await expect(native.auditChain("hub")).rejects.toThrow("Forbidden");
  });
});

describe("candidate checks and approval", () => {
  const request = { use_case_ref: "use-case:demo", settings_artifact_digest: `sha256:${"a".repeat(64)}`, stack_artifact: null };
  const stack: Wire.UseCaseStackArtifactRef = { schema_version: "aigp.console.use-case-stack-artifact.v1", use_case_ref: "use-case:demo",
    stack_name: "aigp-demo-uc-demo", template_ref: "template:demo", template_digest: `sha256:${"b".repeat(64)}` };
  beforeEach(() => {
    const pending = new Map<string, string>();
    vi.stubGlobal("sessionStorage", { getItem: (key: string) => pending.get(key) ?? null, setItem: (key: string, value: string) => pending.set(key, value), removeItem: (key: string) => pending.delete(key) });
  });
  it.each([501, 404, 405])("shows the checks route answering %i as unavailable", async status => {
    vi.stubGlobal("fetch", vi.fn().mockResolvedValue(json({ detail: "Not built yet: lane P5b of the aigp build plan" }, status)));
    await expect(native.candidateChecks(request)).resolves.toMatchObject({ status: "unavailable" });
  });
  it("posts one approval naming both digests with its reason", async () => {
    const fetch = vi.fn().mockResolvedValue(json({ version: 2 }, 201));
    vi.stubGlobal("fetch", fetch);
    await expect(native.approveCandidate({ ...request, stack_artifact: stack, reason: "Checks pass" })).resolves.toEqual({ status: "available", data: { version: 2 } });
    expect(fetch.mock.calls[0][0]).toBe("/v1/control/native/approvals");
    expect(JSON.parse(fetch.mock.calls[0][1].body)).toEqual({ ...request, stack_artifact: stack, reason: "Checks pass" });
  });
  it.each([501, 404, 405])("shows the candidates read and the Build submit answering %i as unavailable", async status => {
    vi.stubGlobal("fetch", vi.fn().mockResolvedValue(json({ detail: "Not built yet: lane P5b of the aigp build plan" }, status)));
    await expect(native.candidates("use-case:demo")).resolves.toMatchObject({ status: "unavailable" });
    await expect(native.submitCandidate({ settings_artifact: artifact([]), stack_artifact: stack, stack_template: null, deploy_steps: [], stack_parameters: [], bundle: null, proposed_controls: {}, agent_notes: [], kit: null, runtime_target: null })).resolves.toMatchObject({ status: "unavailable" });
  });
  it("submits both artifacts from the preview to the Build candidates route", async () => {
    const fetch = vi.fn().mockResolvedValue(json({ submitted_by_ref: "user:builder" }, 201));
    vi.stubGlobal("fetch", fetch);
    const steps = [{ description: "deploy", command: "aws cloudformation deploy --stack-name {{stack_name}}", phase: "deploy" as const }];
    await native.submitCandidate({ settings_artifact: artifact([]), stack_artifact: stack, stack_template: "Resources: {}", deploy_steps: steps, stack_parameters: [], bundle: null, proposed_controls: {}, agent_notes: [], kit: null, runtime_target: null });
    expect(fetch.mock.calls[0][0]).toBe("/v1/build/native/candidates");
    expect(JSON.parse(fetch.mock.calls[0][1].body)).toEqual({ settings_artifact: artifact([]), stack_artifact: stack, stack_template: "Resources: {}", deploy_steps: steps, stack_parameters: [], bundle: null, proposed_controls: {}, agent_notes: [], kit: null, runtime_target: null });
  });
  it("reads a CloudFormation parameters file as stack parameters and refuses another shape", () => {
    expect(native.stackParameters(JSON.stringify([{ ParameterKey: "GatewayId", ParameterValue: "{{gateway_id}}" }])))
      .toEqual([{ key: "GatewayId", value: "{{gateway_id}}" }]);
    expect(() => native.stackParameters(JSON.stringify({ GatewayId: "x" }))).toThrow("list of");
  });
  it("reads a kit's deploy-steps file and refuses another format", () => {
    const steps = [{ description: "deploy", command: "run {{stack_name}}" }, { description: "ask", command: "ask", phase: "verify" }];
    expect(native.deploySteps(JSON.stringify({ schema_version: "aigp.deploy-steps.v1", steps }))).toEqual([{ ...steps[0], phase: "deploy" }, steps[1]]);
    expect(() => native.deploySteps(JSON.stringify({ steps }))).toThrow("aigp.deploy-steps.v1");
  });
  it("keeps a refused approval (409: a failed row or the builder approving) as an error", async () => {
    vi.stubGlobal("fetch", vi.fn().mockResolvedValue(json({ detail: "The approver built this candidate." }, 409)));
    await expect(native.approveCandidate({ ...request, stack_artifact: stack, reason: "x" })).rejects.toThrow("The approver built this candidate.");
  });
});

describe("Cedar diff and findings", () => {
  it("marks each policy added, changed, unchanged or removed against live", async () => {
    const same = await native.definitionDigest("permit(principal, action, resource);");
    const rows = await native.cedarDiff(artifact([spec("aigp-uc-same", "permit(principal, action, resource);"), spec("aigp-uc-new", "forbid(principal, action, resource);"),
      spec("aigp-uc-edit", "permit(principal, action, resource) when { true };")]),
    live([policy("aigp-uc-same", same), policy("aigp-uc-edit", `sha256:${"c".repeat(64)}`), policy("aigp-uc-gone", `sha256:${"d".repeat(64)}`)]));
    expect(Object.fromEntries(rows.map(row => [row.name, row.change]))).toEqual({ "aigp-uc-same": "unchanged", "aigp-uc-new": "added", "aigp-uc-edit": "changed", "aigp-uc-gone": "removed" });
  });
  it("is pending after a pause request until the forbid reads back ACTIVE", () => {
    const running: Wire.PauseForbidState = { schema_version: "aigp.console.pause-forbid.v1", use_case_ref: "use-case:demo", state: "running",
      action: "pause", tool_name: null, audit_digest: null, forbid_policy_name: null, policy_status: null, status_reasons: [], reason: null, observed_at: at };
    expect(native.pauseView(running, true)).toBe("pending");
    expect(native.pauseView(running, false)).toBe("running");
    expect(native.pauseView({ ...running, state: "paused", forbid_policy_name: "aigp-pause-demo", policy_status: "ACTIVE" }, true)).toBe("paused");
    expect(native.pauseView(undefined, false)).toBe("unknown");
  });
});

describe("build needs", () => {
  it("parses lists and the required whole numbers, and refuses anything missing or not whole", () => {
    expect(buildNeeds({ tools: "search, search ,lookup", models: "m1", maxTokens: "1536", rpm: "60", tpm: "9000", target: "target:demo" }))
      .toEqual({ needs: { tools: ["search", "lookup"], models: ["m1"], max_tokens: 1536, rpm: 60, tpm: 9000, target_ref: "target:demo", model_target: null, model_route: null, guardrail_input: null, agent_flags: {} } });
    expect(buildNeeds({ tools: "a", models: "", maxTokens: "1.5", rpm: "1", tpm: "1", target: "t" }).error).toContain("max_tokens");
    expect(buildNeeds({ tools: "a", models: "", maxTokens: "1", rpm: "", tpm: "1", target: "t" }).error).toContain("RPM");
    expect(buildNeeds({ tools: "", models: "", maxTokens: "1", rpm: "1", tpm: "1", target: "t" }).error).toContain("tool");
    expect(buildNeeds({ tools: "a", models: "", maxTokens: "1", rpm: "1", tpm: "1", target: "" }).error).toContain("target");
  });
});

describe("agent stream", () => {
  it("hands each SSE event to the caller, across chunk boundaries", async () => {
    const chunks = ['event: step\ndata: {"tool":"read_records","records_read":["a"]}\n\nevent: tok', 'en\ndata: {"text":"hi"}\n\n'];
    const body = new ReadableStream({ start(controller) { chunks.forEach(chunk => controller.enqueue(new TextEncoder().encode(chunk))); controller.close(); } });
    const fetch = vi.fn().mockResolvedValue(new Response(body, { headers: { "content-type": "text/event-stream" } }));
    vi.stubGlobal("fetch", fetch);
    const events: unknown[] = [];
    await expect(streamOrJson("/v1/control/policy-drafting", { q: 1 }, event => events.push(event))).resolves.toBeUndefined();
    expect(events).toEqual([{ event: "step", data: { tool: "read_records", records_read: ["a"] } }, { event: "token", data: { text: "hi" } }]);
    expect(new Headers(fetch.mock.calls[0][1].headers).get("accept")).toBe("text/event-stream");
  });
  it("returns the one-shot JSON reply when the route does not stream", async () => {
    vi.stubGlobal("fetch", vi.fn().mockResolvedValue(json({ status: "proposed" })));
    await expect(streamOrJson("/v1/observer/triage", {}, () => undefined)).resolves.toEqual({ status: "proposed" });
  });
});

describe("telemetry re-check", () => {
  const result = (outcomes: Partial<Record<Wire.NativeLiveCheckKind, Wire.LiveCheckOutcome>>, cost_pending = false) => ({ cost_pending,
    rows: Object.entries(outcomes).map(([kind, outcome]) => ({ kind, outcome, detail: "d", observed_at: at })) }) as Wire.NativeLiveCheckResult;
  it("re-checks only while telemetry is the one blocking row (cost UNKNOWN is a warning)", () => {
    expect(native.waitingOnTelemetry(result({ "telemetry-seen": "UNKNOWN", "target-ready": "PASS" }))).toBe(true);
    expect(native.waitingOnTelemetry(result({ "telemetry-seen": "UNKNOWN", "cost-measured": "UNKNOWN" }, true))).toBe(true);
    expect(native.waitingOnTelemetry(result({ "telemetry-seen": "UNKNOWN", "target-ready": "FAIL" }))).toBe(false);
    expect(native.waitingOnTelemetry(result({ "telemetry-seen": "PASS" }))).toBe(false);
  });
});

describe("useCaseRefOf", () => {
  it("names the use case of an application ref (the cost estimate route takes use-case:<id>)", () => {
    expect(native.useCaseRefOf("application:simple-rag")).toBe("use-case:simple-rag");
  });
});
