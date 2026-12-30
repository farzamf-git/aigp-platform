// Console API client: typed wrappers for the /v1 routes, plus the request admission, token and idempotency rules every call
// shares, so auth headers, session changes and error text have one owner.
import type * as Wire from "./contracts.generated";
import { insightUrl, type EnterpriseInsights } from "./enterpriseInsightsModel";
import { RequestAdmission, RequestAdmissionError } from "./requestAdmission";
export type { EnterpriseInsights } from "./enterpriseInsightsModel";
// Wire aliases the screens import by short name.
export type ScopeRef = Wire.ScopeRef;
export type ControlProfile = Wire.ControlProfileManifest;
export type ControlDraft = Wire.ControlDraft;
export type AgenticSystem = Wire.AgenticSystemManifest;
export type ReleaseCandidate = Wire.ReleaseCandidate;
export type ConsoleJob = Wire.ConsoleJob;

let tokenProvider: () => Promise<string | null> = async () => null;
let mutationIdentity = "local-development";
const fallbackPending = new Map<string, string>();
let requestEpoch = 0;
const requestAdmission = new RequestAdmission();
// Drop every queued or in-flight request admitted under the old session (sign-out, token or identity change).
export function invalidateSessionRequests() {
  requestEpoch++;
  requestAdmission.invalidate();
}
// Set the identity that keys pending idempotent mutations; a new identity invalidates older requests.
export function configureMutationIdentity(identity: string) {
  if (identity !== mutationIdentity) invalidateSessionRequests();
  mutationIdentity = identity;
}
// Forget every stored pending mutation key (on sign-out), in memory and in sessionStorage.
export function clearPendingMutations() {
  fallbackPending.clear();
  if (typeof sessionStorage !== "undefined") {
    Object.keys(sessionStorage).filter(key => key.startsWith("aigp.console.pending:")).forEach(key => sessionStorage.removeItem(key));
  }
}
// An API refusal or failure with the HTTP status and the reader-facing message built from the reply detail.
export class ApiError extends Error {
  constructor(message: string, readonly status: number) { super(message); }
}
// Set the bearer token source for every later request; older requests are invalidated.
export function configureTokenProvider(provider: () => Promise<string | null>) {
  invalidateSessionRequests();
  tokenProvider = provider;
}
function requestOrigin() {
  const epoch = requestEpoch;
  return () => epoch === requestEpoch;
}
function currentRequest(current: () => boolean, signal?: AbortSignal) {
  signal?.throwIfAborted();
  if (!current()) throw new RequestAdmissionError("Your session changed. Sign in and try again.");
}
async function requestHeaders(): Promise<Record<string, string>> {
  const bearerToken = await tokenProvider();
  if (bearerToken) {
    return {
      Authorization: `Bearer ${bearerToken}`,
      "Content-Type": "application/json"
    };
  }
  if (import.meta.env.DEV) {
    return {
      "Content-Type": "application/json",
      "X-AIGP-Subject": "operator:console",
      "X-AIGP-Actions": "*",
      "X-AIGP-Scopes": "*"
    };
  }
  return { "Content-Type": "application/json" };
}
async function admittedHeaders(init?: HeadersInit): Promise<Record<string, string>> {
  const custom = Object.fromEntries(new Headers(init).entries());
  // Resolve principal credentials at dispatch, including requests that waited.
  for (const name of ["authorization", "x-aigp-subject", "x-aigp-actions", "x-aigp-scopes"]) delete custom[name];
  const current = await requestHeaders();
  if (custom["content-type"]) {
    current["Content-Type"] = custom["content-type"];
    delete custom["content-type"];
  }
  return { ...custom, ...current };
}

// Call a /v1 route through request admission and return its JSON reply; a non-2xx reply throws ApiError.
export async function api<T>(path: string, init?: RequestInit): Promise<T> {
  return apiFromOrigin<T>(path, init, requestOrigin());
}
function apiFromOrigin<T>(path: string, init: RequestInit | undefined, current: () => boolean): Promise<T> {
  return requestAdmission.run(async signal => {
    const headers = await admittedHeaders(init?.headers);
    currentRequest(current, signal);
    const response = await fetch(path, { ...init, signal, headers });
    if (!response.ok) {
      const body = await response.json().catch(() => null);
      currentRequest(current, signal);
      const detail = body?.detail;
      // Refusals with findings (the spoke contradiction gate, catalog checks) show every finding.
      const findings = Array.isArray(detail?.findings) ? detail.findings.map((item: string | { path: string; reason: string }) => typeof item === "string" ? item : `${item.path}: ${item.reason}`).join("; ") : "";
      const reasons = Array.isArray(detail?.reasons) ? `${detail.message ?? "Refused"}: ${detail.reasons.join("; ")}` : "";
      const validation = Array.isArray(detail) ? detail.map(item => `${(item.loc ?? []).filter((part: string) => part !== "body").join(".") || "Manifest"}: ${item.msg}`).join("; ") : "";
      // A message with findings (a looser control value) names each finding: the store's reason, verbatim.
      const message = detail?.message && findings ? `${detail.message} ${findings}` : detail?.message;
      throw new ApiError(typeof detail === "string" ? detail : (reasons || message) ?? (findings || validation || (response.status === 403 ? "You do not have permission for this action or scope." : response.status === 429 ? "Too many requests. Wait briefly and try again." : `Request failed (${response.status}). Try again.`)), response.status);
    }
    const result = (await response.json()) as T;
    currentRequest(current, signal);
    return result;
  }, current, init?.signal ?? undefined);
}

// One parsed server-sent event: its event name and its JSON data.
export type ServerEvent = { event: string; data: unknown };
// POST a /v1 route asking for an SSE stream and hand each event to onEvent. A JSON reply (the route does not stream)
// is returned as-is. Streams run outside request admission on purpose: a long agent stream must not hold the single
// slot the page's reads share; the same token, headers and session check still apply, checked on every chunk.
export async function streamOrJson(path: string, body: unknown, onEvent: (event: ServerEvent) => void, signal?: AbortSignal): Promise<unknown> {
  const current = requestOrigin();
  const headers = await admittedHeaders({ Accept: "text/event-stream" });
  currentRequest(current, signal);
  const response = await fetch(path, { method: "POST", body: JSON.stringify(body), headers, signal });
  currentRequest(current, signal);
  if (!response.ok) {
    const detail = (await response.json().catch(() => null))?.detail;
    throw new ApiError(typeof detail === "string" ? detail : detail?.message ?? `Request failed (${response.status}). Try again.`, response.status);
  }
  if (!(response.headers.get("content-type") ?? "").includes("text/event-stream") || !response.body) return response.json();
  const reader = response.body.pipeThrough(new TextDecoderStream()).getReader();
  let buffer = "";
  for (;;) {
    const { value, done } = await reader.read();
    currentRequest(current, signal);
    buffer += value ?? "";
    const blocks = buffer.split(/\r?\n\r?\n/);
    buffer = done ? "" : blocks.pop() ?? "";
    for (const block of blocks) {
      const lines = block.split(/\r?\n/);
      const event = lines.find(line => line.startsWith("event:"))?.slice(6).trim() || "message";
      const data = lines.filter(line => line.startsWith("data:")).map(line => line.slice(5).trimStart()).join("\n");
      if (data) onEvent({ event, data: JSON.parse(data) });
    }
    if (done) return undefined;
  }
}

// Send a mutation with an Idempotency-Key that survives reload, so a retry after an unconfirmed send replays the same key.
export async function idempotentMutation<T>(path: string, body: unknown, snapshot?: unknown, method: "POST" | "PUT" | "PATCH" = "POST"): Promise<T> {
  const current = requestOrigin();
  const serializedBody = JSON.stringify(body);
  const capturedBody: unknown = serializedBody === undefined ? undefined : JSON.parse(serializedBody);
  // Retain only a UUID under a hashed request/identity fingerprint. Never store
  // tokens or input payloads. Unconfirmed delivery survives reload and renewal.
  const fingerprint = new TextEncoder().encode(JSON.stringify(method === "POST"
    ? [mutationIdentity, path, capturedBody, snapshot]
    : [mutationIdentity, method, path, capturedBody, snapshot]));
  const digest = await crypto.subtle.digest("SHA-256", fingerprint);
  currentRequest(current);
  const storageRef = "aigp.console.pending:" + Array.from(new Uint8Array(digest), byte => byte.toString(16).padStart(2, "0")).join("");
  const pending = typeof sessionStorage === "undefined" ? fallbackPending.get(storageRef) : sessionStorage.getItem(storageRef);
  const key = pending || crypto.randomUUID();
  const forget = () => {
    fallbackPending.delete(storageRef);
    if (typeof sessionStorage !== "undefined") sessionStorage.removeItem(storageRef);
  };
  if (typeof sessionStorage === "undefined") fallbackPending.set(storageRef, key);
  else sessionStorage.setItem(storageRef, key);
  try {
    const result = await apiFromOrigin<T>(path, { method, headers: { "Idempotency-Key": key }, body: serializedBody }, current);
    forget();
    return result;
  } catch (error) {
    // A conflict may represent a concurrent durable write: replay its key.
    // Other client rejections are definitive and have not dispatched work.
    if (error instanceof ApiError && error.status >= 400 && error.status < 500 && error.status !== 409) forget();
    throw error;
  }
}

// Route wrappers: each calls the /v1 route in its body and returns the typed reply. Mutations that create durable work use
// idempotentMutation; reads and simple writes use api.
export const scopes = () => api<ScopeRef[]>("/v1/scopes");
export const systems = () => api<AgenticSystem[]>("/v1/build/systems");
export const candidates = (applicationRef?: string) => api<ReleaseCandidate[]>(`/v1/build/candidates${applicationRef ? `?application_ref=${encodeURIComponent(applicationRef)}` : ""}`);

// Builder › Onboard a build (plan WP BLD-3): submit the signed kit to the EXE-1 hook-up flow, read its status,
// and make the first governed call. The Console runs no effects itself.
// #830 Build steps 4 and 7: read-only views of the approved hook-up; the strategy draft mutates nothing.
// Build > New use case: a use-case record draft the Controller approves (2.K; allocation is gone).
export const draftUseCase = (body: Wire.PrepareUseCase) =>
  api<Wire.UseCaseRecord>("/v1/admin/use-cases", { method: "POST", body: JSON.stringify(body) });
// Control > Candidate reviews: every use-case record version, and the Controller's approval of a pending one.
export const useCaseRecords = () => api<Wire.UseCaseRecord[]>("/v1/admin/use-cases");
export const approveUseCase = (record: Wire.UseCaseRecord) =>
  api<Wire.UseCaseRecord>(`/v1/admin/use-cases/${encodeURIComponent(record.use_case.id)}/versions/${record.version}/approve`, { method: "POST" });
// GET the layered controls (hub, spoke, use case) of a use case: Build's "Controls that apply".
export const controlLayers = (useCaseRef: string) =>
  api<Wire.LayeredControlRead>(`/v1/control/layers?scope_ref=${encodeURIComponent(useCaseRef)}`);

export type JobEvent = Wire.ConsoleEvent;
export const jobs = () => api<ConsoleJob[]>("/v1/jobs");
export const job = (jobRef: string) => api<Awaited<ReturnType<typeof jobs>>[number]>(`/v1/jobs/${encodeURIComponent(jobRef)}`);
export const jobEvents = (jobRef: string) => api<JobEvent[]>(`/v1/jobs/${encodeURIComponent(jobRef)}/events`);
export const journeyEvidence = (ref: string) => api<Wire.EvidenceProjection[]>(`/v1/execute/evidence?journey_ref=${encodeURIComponent(ref)}`);
export const session = () => api<Wire.ConsoleSession>("/v1/session");
export const publishedReleases = () => api<Wire.PublishedSDKRelease[]>("/v1/releases");

export type FleetDeployment = Wire.FleetDeployment;
export const fleet = () => api<FleetDeployment[]>("/v1/execute/fleet");
export const agentReleases = () => api<FleetDeployment[]>("/v1/releases/agents");

export type OperationsDashboard = Wire.OperationsDashboard;
export type ResourceInstance = Wire.ResourceInstance;
export type ResourceDetail = Wire.ResourceDetail;
export type HumanReviewItem = Wire.HumanReviewItem;
export type AssistantProposal = Wire.AssistantProposal;
export type AssistantRequest = Wire.AssistantRequest;
export const operationsDashboard = (applicationRef: string, environment?: string, signal?: AbortSignal) =>
  api<OperationsDashboard>(`/v1/operations/dashboard?application_ref=${encodeURIComponent(applicationRef)}${environment ? `&environment=${encodeURIComponent(environment)}` : ""}`, { signal });
// One resource's detail; an allocated resource needs both its application and environment, or the call is refused before sending.
export const operationResource = (ref: string, applicationRef?: string, environment?: string, signal?: AbortSignal) => {
  if (Boolean(applicationRef) !== Boolean(environment))
    throw new Error("Allocated resources require both their selected application and environment.");
  const parameters = applicationRef && environment ? `?${new URLSearchParams({ application_ref: applicationRef, environment })}` : "";
  return api<ResourceDetail>(`/v1/operations/resources/${encodeURIComponent(ref)}${parameters}`, { signal });
};
// Enterprise evidence for one application and environment; an unknown schema version is an error, not an empty view.
export const enterpriseInsights = async (applicationRef: string, environment: string, signal?: AbortSignal): Promise<EnterpriseInsights> => {
  const result = await api<EnterpriseInsights>(insightUrl(applicationRef, environment), { signal });
  if (result.schema_version !== "aigp.enterprise-insights.v1") throw new Error("The enterprise evidence response is unavailable. Refresh or ask the platform owner to update the adapter.");
  return result;
};
export const humanReviews = (applicationRef: string, environment?: string) =>
  api<HumanReviewItem[]>(`/v1/operations/hitl?application_ref=${encodeURIComponent(applicationRef)}${environment ? `&environment=${encodeURIComponent(environment)}` : ""}`);
export const decideHumanReview = (ref: string, body: Wire.HumanDecisionRequest) =>
  idempotentMutation<Wire.HumanDecisionResult>(`/v1/operations/hitl/${encodeURIComponent(ref)}/decisions`, body);
export const pauseState = (routingScope: string) =>
  api<Wire.PauseState>(`/v1/execute/pause?routing_scope=${encodeURIComponent(routingScope)}`);
export const assistantProposal = (body: AssistantRequest) =>
  api<AssistantProposal>("/v1/assistant/proposals", { method: "POST", body: JSON.stringify(body) });
