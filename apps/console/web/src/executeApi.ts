// Execute API client and rules: Onboarding (Allowed to deploy, Check it's live, Onboarded), roll back, live reads for
// Controls in action, and automatic pauses. A route that is not on this server yet reads as "unavailable" with its
// reason; it never becomes sample or zero values.
import { api, ApiError, idempotentMutation } from "./api";
import type * as Wire from "./contracts.generated";
import type { Persona } from "./navigation/registry";

export type Read<T> = { status: "available"; data: T } | { status: "unavailable"; reason: string };

// 503 is a read the server cannot answer now and 501 a declared route whose lane has not landed; both carry their
// reason. Every other failure stays an error.
export async function read<T>(path: string, init?: RequestInit): Promise<Read<T>> {
  try {
    return { status: "available", data: await api<T>(path, init) };
  } catch (error) {
    if (error instanceof ApiError && (error.status === 503 || error.status === 501)) return { status: "unavailable", reason: error.message };
    throw error;
  }
}

const query = (values: Record<string, string>) => {
  const search = new URLSearchParams(Object.entries(values).filter(([, value]) => value));
  return search.toString() ? `?${search}` : "";
};

export const onboardingEntries = () => read<Wire.OnboardingEntry[]>("/v1/execute/onboarding");
export const rollBack = (body: Wire.UseCaseRollbackRequest) => idempotentMutation<Wire.RollbackRecord>("/v1/execute/rollback", body);
export const cost = (useCaseRef = "") => read<Wire.UseCaseCostRead>(`/v1/execute/cost${query({ use_case_ref: useCaseRef })}`);
// The daily usage-cost estimate (metered usage × list price) of a use case, spoke or the hub.
export const costEstimate = (scopeRef: string) => read<Wire.CostEstimateRead>(`/v1/execute/cost-estimate${query({ scope_ref: scopeRef })}`);
// A use case's daily Runtime activity (invocations, errors, latency, requests) from the 02:00 UTC rollup.
export const activityDaily = (useCaseRef: string) => read<Wire.ActivityDailyRead>(`/v1/execute/activity-daily${query({ scope_ref: useCaseRef })}`);
export const deliveryDaily = (useCaseRef: string) => read<Wire.DeliveryDailyRead>(`/v1/execute/delivery-daily${query({ scope_ref: useCaseRef })}`);
export const gatewayTargets = () => read<Wire.GatewayTargetRead>("/v1/execute/gateway-targets");
export const rollbacks = () => read<Wire.RollbackRecord[]>("/v1/execute/rollbacks");
export const rateUsage = (useCaseRef: string) => read<Wire.RateUsage>(`/v1/execute/rate-usage${query({ use_case_ref: useCaseRef })}`);
export const controlLayers = (scopeRef: string) => read<Wire.LayeredControlRead>(`/v1/control/layers${query({ scope_ref: scopeRef, control: MONTHLY_BUDGET_FIELD })}`);
export const automaticPauses = () => read<Wire.AutomaticPause[]>("/v1/execute/automatic-pauses");
export const resumePause = (useCaseRef: string) =>
  idempotentMutation<Wire.AutomaticPause>(`/v1/execute/automatic-pauses/${encodeURIComponent(useCaseRef)}/resume`, undefined);

// Roll back an onboarded v<N> (or a rollback candidate: a later health gate failed) to v<N-1>; nothing earlier than v1.
export function rollbackRequest(entry: Wire.OnboardingEntry, reason: string): Wire.UseCaseRollbackRequest | null {
  const version = entry.allowed.version;
  if (!(entry.state === "onboarded" || entry.rollback_candidate) || version < 2 || !reason.trim()) return null;
  return { use_case_ref: entry.use_case_ref, from_version: version, to_version: version - 1, reason: reason.trim() };
}

// The hub field 3.I enforces (automatic_pause.BUDGET_FIELD); the one name the Dashboard reads.
export const MONTHLY_BUDGET_FIELD = "budget.monthly_use_case_usd";
// The monthly budget in effect from the layered control read; unknown when the field is absent or not a number.
export function monthlyBudget(layers: Pick<Wire.LayeredControlRead, "fields"> | undefined): string | null {
  const value = layers?.fields.find(field => field.field === MONTHLY_BUDGET_FIELD)?.in_effect;
  return (typeof value === "number" || typeof value === "string") && value !== "" && Number.isFinite(Number(value)) ? String(value) : null;
}

// Only the Control persona resumes an automatic pause (the super user holds every persona).
export const canResume = (personas: readonly Persona[]) => personas.includes("controller");
