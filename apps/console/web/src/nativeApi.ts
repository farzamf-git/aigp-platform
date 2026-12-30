// Native enforcement calls (lane C1 routes in native_routes.py): live AgentCore Policy, rate limits and Gateway targets,
// the settings artifact, the audit hash chain, the pause forbid, rollback, native Check it's live and AgentCore metrics.
// A route whose lane has not landed (501) or that the server cannot answer (503) reads as "unavailable" with the
// server's reason; it never becomes sample or zero values.
import { ApiError, api, idempotentMutation } from "./api";
import type * as Wire from "./contracts.generated";
import { read, type Read } from "./executeApi";

const q = encodeURIComponent;

export const nativeSettings = (useCaseRef: string) => read<Wire.NativeSettingsRead>(`/v1/control/native/settings?use_case_ref=${q(useCaseRef)}`);
// With a limit: the newest `limit` records before sequence `before` (default the head), oldest first like the whole chain.
export const auditChain = (scopeRef: string, page?: { limit: number; before?: number }) => read<Wire.AuditChain>(
  `/v1/control/native/audit?scope_ref=${q(scopeRef)}${page ? `&limit=${page.limit}${page.before !== undefined ? `&before=${page.before}` : ""}` : ""}`);
export const verifyAuditChain = (scopeRef: string) => read<Wire.AuditChainVerification>(`/v1/control/native/audit/verify?scope_ref=${q(scopeRef)}`);
export const pauseState = (useCaseRef: string) => read<Wire.PauseForbidState>(`/v1/execute/native/pause?use_case_ref=${q(useCaseRef)}`);
export const metrics = (useCaseRef: string) => read<Wire.NativeMetricsRead>(`/v1/execute/native/metrics?use_case_ref=${q(useCaseRef)}`);
export const runSettings = (body: Wire.SettingsRunRequest) => idempotentMutation<Wire.SettingsSaveResult>("/v1/execute/native/settings-runs", body);
// After an effective run: the effective projection (A1) then the agent flags (A2), one step per call, read back.
export const publishSettings = (useCaseRef: string) => api<Wire.SettingsPublishStatus>(`/v1/execute/native/settings-publish/${q(useCaseRef)}`, { method: "POST" });
export const rollback = (body: Wire.NativeRollbackRequest) => idempotentMutation<Wire.SettingsSaveResult>("/v1/execute/native/rollback", body);
// Pause writes a Cedar forbid for the use case (Executor); only the Controller resumes it (deletes the forbid).
export const forbid = (body: Wire.PauseForbidRequest) => idempotentMutation<Wire.PauseForbidState>("/v1/execute/native/forbids", body);
export const resumeForbid = (body: Wire.PauseForbidRequest) => idempotentMutation<Wire.PauseForbidState>("/v1/execute/native/forbids/resume", body);
export const checkLive = (useCaseRef: string) =>
  idempotentMutation<Wire.NativeLiveCheckResult>(`/v1/execute/native/check-live/${q(useCaseRef)}`, undefined);
// Telemetry arrives only after traffic: while it is the one blocking row (cost UNKNOWN is a warning), re-run the check.
export const TELEMETRY_RECHECK = { everyMs: 60_000, forMs: 30 * 60_000 } as const;
export const waitingOnTelemetry = (result: Wire.NativeLiveCheckResult) => {
  const blocking = result.rows.filter(row => row.outcome !== "PASS" && !(row.kind === "cost-measured" && result.cost_pending));
  return blocking.length === 1 && blocking[0].kind === "telemetry-seen" && blocking[0].outcome === "UNKNOWN";
};

// Routes agreed with lane P5 but not declared by C1: a missing route (404, 405) is unavailable too, with the reason.
async function pendingRead<T>(path: string, lane: string, init?: RequestInit): Promise<Read<T>> {
  try {
    return await read<T>(path, init);
  } catch (error) {
    if (error instanceof ApiError && (error.status === 404 || error.status === 405))
      return { status: "unavailable", reason: `Not on this API yet (lane ${lane}): ${path.split("?")[0]}.` };
    throw error;
  }
}
// A POST on an agreed P5 route: 501 (lane not landed), 404 or 405 (route not on this API) is unavailable with the reason.
async function pendingPost<T>(path: string, body: unknown, lane: string): Promise<Read<T>> {
  try {
    return { status: "available", data: await idempotentMutation<T>(path, body) };
  } catch (error) {
    if (error instanceof ApiError && error.status === 501) return { status: "unavailable", reason: error.message };
    if (error instanceof ApiError && (error.status === 404 || error.status === 405))
      return { status: "unavailable", reason: `Not on this API yet (lane ${lane}): ${path}.` };
    throw error;
  }
}
// Control checks both artifacts (B4) and one approval names both digests (B5).
export type NativeCheckRequest = Wire.NativeCheckRequest;
export type NativeCheckRow = Wire.NativeCheckRow;
export type NativeCandidateCheck = Wire.NativeCandidateCheck;
export const candidateChecks = (body: NativeCheckRequest) => pendingPost<NativeCandidateCheck>("/v1/control/native/checks", body, "P5b");
// 409 (a check row FAILs, or the approver built the candidate) stays an error with the server's reason.
export const approveCandidate = (body: Wire.NativeApprovalRequest & { stack_artifact: Wire.UseCaseStackArtifactRef }) =>
  pendingPost<Wire.NativeApproval>("/v1/control/native/approvals", body, "P5b");

// A submitted candidate: the two artifacts and who submitted them; checks and approvals use its stored stack artifact.
export type NativeCandidate = Wire.NativeCandidate;
export const candidates = (useCaseRef: string) => pendingRead<NativeCandidate[]>(`/v1/control/native/candidates?use_case_ref=${q(useCaseRef)}`, "P5b");
export const submitCandidate = (body: Wire.BuildCandidateSubmit & { stack_artifact: Wire.UseCaseStackArtifactRef }) =>
  pendingPost<NativeCandidate>("/v1/build/native/candidates", body, "P5b");

// The stored settings changes of a use case, newest first.
export const settingsChanges = (useCaseRef: string) =>
  pendingRead<Wire.SettingsChangeArtifact[]>(`/v1/control/native/settings-changes?use_case_ref=${q(useCaseRef)}`, "P5a");

// Build needs (B2) and the preview: the server renders them into the two artifacts and flags each conflict (B3).
export type BuildNeeds = Wire.BuildNeeds;
// settings_artifact is null, with the reason, when the server cannot render yet (no client ID, no Gateway ARN, bad value).
export type BuildPreview = Wire.BuildPreview;
// With the template text the preview also runs Control's candidate check on the draft and the record design (A35, A30).
export const previewRequest = (useCaseRef: string, needs: BuildNeeds, stack: Wire.UseCaseStackArtifactRef | null = null,
  proposed: Wire.BuildPreviewRequest["proposed_controls"] = {}, template: string | null = null): Wire.BuildPreviewRequest =>
  ({ use_case_ref: useCaseRef, needs, stack_artifact: stack, proposed_controls: proposed, stack_template: template });
export const buildPreview = (...args: Parameters<typeof previewRequest>) =>
  pendingRead<BuildPreview>("/v1/build/native/preview", "P5b", { method: "POST", body: JSON.stringify(previewRequest(...args)) });
// The Build Review agent's why notes on the check rows (SSE): "<row>: <note>" per row that is not met.
export const REVIEW_NOTES = "/v1/build/native/review-notes";
export const notesOf = (recommendations: string[], rows: string[]): Wire.CheckNote[] =>
  recommendations.flatMap(text => {
    const row = rows.find(name => text.startsWith(`${name}:`));
    const note = row ? text.slice(row.length + 1).trim().slice(0, 1000) : "";
    return row && note ? [{ row, note }] : [];
  });

// Model routes (lane R1): the hub routes list; the settings artifact names one by ref or suggests a new one.
export const modelRoutes = () => pendingRead<Wire.ModelRoutesRead>("/v1/control/model-routes", "R1");

// Native routes name a use case by use_case_ref; Build > New use case makes use-case:<id> next to application:<id>.
export const useCaseRefOf = (applicationRef: string) => applicationRef.replace(/^application:/, "use-case:");
// Build > New use case (O5): the Console creates the use case's Gateway caller client and its Token Vault provider.
export const createGatewayClient = (body: Wire.GatewayClientRequest) =>
  api<Wire.GatewayClientCreated>("/v1/build/native/gateway-client", { method: "POST", body: JSON.stringify(body) });
// Build bundle: presigned PUT URLs, then the browser uploads each file; the code PUT answers its S3 version.
// Build > From S3: the kit folder's files, checked against its manifest; the zip and documents already in the bundle.
export const kitImport = (body: Wire.KitImportRequest) =>
  idempotentMutation<Wire.KitImport>("/v1/build/native/kit-import", body);
export const bundleUploads = (body: Wire.BundleUploadRequest) =>
  idempotentMutation<Wire.BundleUploadUrls>("/v1/build/native/bundle-uploads", body);
export async function putFile(url: string, file: File): Promise<string | null> {
  const response = await fetch(url, { method: "PUT", body: file });
  if (!response.ok) throw new Error(`Upload of ${file.name} failed: ${response.status} ${await response.text()}`);
  return response.headers.get("x-amz-version-id");
}
// Control > Registry: the stack-owned Agent Registry record of a native use case.
export const registryRecord = (useCaseRef: string) =>
  read<Record<string, string | null>>(`/v1/control/native/registry-record/${q(useCaseRef)}`);
// Control > Catalogue: one row per native use case's stack-owned Agent Registry record the caller may see.
export type CatalogueRow = { name: string | null; record_type: string | null; use_case: string; spoke: string | null;
  status: string | null; updated_at: string | null; record: Record<string, unknown>; hub?: boolean; stage?: string; record_id?: string };
export const catalogue = () => read<CatalogueRow[]>("/v1/control/native/catalogue");
// Hub records (AIGP's own): listed, created, edited and removed directly in the stage registries.
export type HubRecords = { stages: string[]; kinds: string[]; records: CatalogueRow[]; required_metadata: string[];
  required_fields: string[]; name_prefix: string | null };
export type HubRecordRequest = { stage: string; record_id?: string; name: string; record_type: string; display_name?: string;
  description: string; metadata: Record<string, string> };
export const hubRecords = () => read<HubRecords>("/v1/control/hub-records");
export const saveHubRecord = (body: HubRecordRequest) => idempotentMutation<{ record_id: string }>("/v1/control/hub-records", body);
export const removeHubRecord = (stage: string, recordId: string) =>
  api<{ removed: boolean }>(`/v1/control/hub-records/${q(stage)}/${q(recordId)}`, { method: "DELETE" });
// Control > Policies and Guardrails: each approved policy as AgentCore Policy holds it now (status and Cedar text).
export type LivePolicy = { name: string; kind: "cedar" | "guardrail"; status: string; statement: string | null };
export const livePolicies = (useCaseRef: string) => read<LivePolicy[]>(`/v1/control/native/policies/${q(useCaseRef)}`);
// Universal controls > Policies: the policies every use case gets, rendered with the hub values ({use case} placeholders).
export type UniversalPolicy = { key: string; title: string; purpose: string; effect: "permit" | "forbid" | "engine"; hub_value: string;
  applied: boolean; definition: string | null };
export const universalPolicies = () => read<UniversalPolicy[]>("/v1/control/native/universal-policies");
// Execute > Deploy approved stack (as the executor) and Ask the agent.
export const deployState = (useCaseRef: string) => read<Wire.StackDeployState>(`/v1/execute/native/deploys/${q(useCaseRef)}`);
// poll: a new model route is being created first (route_pending); poll never starts another routes-stack update.
export const createChangeSet = (useCaseRef: string, poll = false) =>
  idempotentMutation<Wire.StackDeployState>(`/v1/execute/native/deploys/${q(useCaseRef)}/change-set${poll ? "?poll=true" : ""}`, undefined);
export const executeChangeSet = (useCaseRef: string) =>
  idempotentMutation<Wire.StackDeployState>(`/v1/execute/native/deploys/${q(useCaseRef)}/execute`, undefined);
// Item 36: Retire an older generation: the Console deletes its stack (the template's DeletionPolicy decides what stays)
// and marks its record retired; the record, audit and cost rows stay.
export const retireGeneration = (useCaseRef: string) =>
  idempotentMutation<Wire.StackDeployState>(`/v1/execute/native/deploys/${q(useCaseRef)}/retire`, undefined);
export const askAgent = (useCaseRef: string, question: string, maxTokens?: number) =>
  idempotentMutation<Record<string, unknown>>(`/v1/execute/native/ask/${q(useCaseRef)}`, { question, max_tokens: maxTokens ?? null });
// A CloudFormation parameters file ([{ParameterKey, ParameterValue}]), as the candidate's stack parameters.
export function stackParameters(text: string): Wire.StackParameter[] {
  const rows: unknown = JSON.parse(text);
  if (!Array.isArray(rows)) throw new Error("The parameters file is a list of {ParameterKey, ParameterValue}.");
  return rows.map((row: { ParameterKey?: unknown; ParameterValue?: unknown }) => {
    if (typeof row.ParameterKey !== "string" || typeof row.ParameterValue !== "string") throw new Error("Each parameter has a ParameterKey and a ParameterValue.");
    return { key: row.ParameterKey, value: row.ParameterValue };
  });
}
// Execute > Onboarding: the newest approved plan of every use case the caller may read.
export const onboardingPlans = () => read<Wire.NativeOnboardingPlan[]>("/v1/execute/native/onboarding");
// A deploy-steps file (aigp.deploy-steps.v1, shipped by the use case's kit): the steps Onboarding prints.
export function deploySteps(text: string): Wire.DeployStep[] {
  const value: unknown = JSON.parse(text);
  const steps = (value as { schema_version?: string; steps?: unknown }).steps;
  if ((value as { schema_version?: string }).schema_version !== "aigp.deploy-steps.v1" || !Array.isArray(steps))
    throw new Error("The deploy-steps file is not aigp.deploy-steps.v1 (schema_version and a steps list).");
  return steps.map((step: { description?: unknown; command?: unknown; phase?: unknown }) => {
    if (typeof step.description !== "string" || typeof step.command !== "string") throw new Error("Each deploy step has a description and a command.");
    if (step.phase !== undefined && step.phase !== "deploy" && step.phase !== "verify") throw new Error("A deploy step's phase is deploy or verify.");
    return { description: step.description, command: step.command, phase: step.phase ?? "deploy" };
  });
}

// SHA-256 of a Cedar definition as the live read names it (sha256:<hex>).
export async function definitionDigest(text: string) {
  const bytes = new Uint8Array(await crypto.subtle.digest("SHA-256", new TextEncoder().encode(text)));
  return `sha256:${Array.from(bytes, byte => byte.toString(16).padStart(2, "0")).join("")}`;
}

export type CedarDiffRow = { name: string; change: "added" | "changed" | "unchanged" | "removed"; definition: string | null; live_status: Wire.PolicyStatus | null };
// Diff the artifact's Cedar (policies and guardrail rules) against live by policy name and definition digest.
// The live read is per use case, so a live policy the artifact no longer names is "removed".
export async function cedarDiff(artifact: Wire.SettingsChangeArtifact, live: Wire.NativeSettingsRead): Promise<CedarDiffRow[]> {
  const wanted = [...artifact.cedar_policies, ...artifact.guardrail_rules];
  const byName = new Map(live.policies.map(policy => [policy.name, policy]));
  const rows: CedarDiffRow[] = await Promise.all(wanted.map(async spec => {
    const current = byName.get(spec.name);
    const change = !current ? "added" : current.definition_digest === await definitionDigest(spec.definition) ? "unchanged" : "changed";
    return { name: spec.name, change, definition: spec.definition, live_status: current?.status ?? null };
  }));
  const names = new Set(wanted.map(spec => spec.name));
  for (const policy of live.policies) if (!names.has(policy.name))
    rows.push({ name: policy.name, change: "removed", definition: null, live_status: policy.status });
  return rows;
}

// Paused only when the forbid is live and ACTIVE; a requested pause that has not read back yet is "pending".
export function pauseView(state: Wire.PauseForbidState | undefined, requested: boolean): "paused" | "pending" | "running" | "unknown" {
  if (!state || state.state === "unknown") return requested ? "pending" : "unknown";
  if (state.state === "paused") return "paused";
  if (state.state === "pending") return "pending";  // written, not ACTIVE yet
  return requested ? "pending" : "running";
}

// Candidate reviews: the evidence Build saved at Submit for one settings artifact digest (404: none saved).
export const buildEvidence = (useCaseRef: string, digest: string) =>
  pendingRead<Wire.NativeBuildEvidence>(`/v1/control/native/evidence/${q(useCaseRef)}?digest=${q(digest)}`, "A35");
