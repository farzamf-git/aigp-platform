// Platform view API client (Execute persona; the routes keep the /v1/observer name): platform rows, links, findings,
// conversations, platform logs, triage and telemetry views, plus the summary text the screens show.
import { api } from "./api";
import type * as Wire from "./contracts.generated";

export type PlatformView = Wire.PlatformView;
export type PlatformRow = Wire.PlatformRow;
export type Finding = Wire.Finding;
export type NativeLink = Wire.NativeLink;

// The platform view route with the optional line-of-business and use-case filters.
export function platformUrl(filters: { lob?: string; useCase?: string }) {
  const query = new URLSearchParams();
  if (filters.lob) query.set("lob", filters.lob);
  if (filters.useCase) query.set("use_case", filters.useCase);
  const text = query.toString();
  return `/v1/observer/platform${text ? `?${text}` : ""}`;
}
// Platform rows for the filters.
export const platformView = (filters: { lob?: string; useCase?: string }) => api<PlatformView>(platformUrl(filters));
// Findings raised from the platform view.
export const findings = () => api<Finding[]>("/v1/observer/findings");
// One Runtime session's conversation over the last 24 hours.
export const conversation = (sessionId: string) =>
  api<Wire.ConversationView>(`/v1/observe/conversations/${encodeURIComponent(sessionId)}?hours=24`);
// Platform logs and traces across use cases: one page of the window's traces (newest first), allowlisted fields only.
export function platformLogsUrl(filters: { hours: number; useCase?: string; cursor?: string; limit?: number; blockedOnly?: boolean }) {
  const end = new Date(), start = new Date(end.getTime() - filters.hours * 3_600_000);
  const query = new URLSearchParams({ start: start.toISOString(), end: end.toISOString() });
  if (filters.useCase) query.set("use_case", filters.useCase);
  if (filters.cursor) query.set("cursor", filters.cursor);
  if (filters.limit) query.set("limit", String(filters.limit));
  if (filters.blockedOnly) query.set("blocked_only", "true");
  return `/v1/observe/platform/logs?${query}`;
}
// One page of platform logs for the filters.
export const platformLogs = (filters: { hours: number; useCase?: string; cursor?: string; limit?: number; blockedOnly?: boolean }) =>
  api<Wire.PlatformLogPage>(platformLogsUrl(filters));
// Triage helper agent: advisory proposal for a finding or trace.
export const triage = (body: Wire.HelperAgentRequest) =>
  api<Wire.Proposal>("/v1/observer/triage", { method: "POST", body: JSON.stringify(body) });
// Shape of an AgentCore Runtime session id the screens accept before calling the conversation route.
export const SESSION_ID = /^[A-Za-z0-9-]{1,128}$/;

// A row's error rate as a percentage, or "unknown" when not observed.
export function errorRateText(row: PlatformRow) {
  return row.error_rate === null || row.error_rate === undefined ? "unknown" : `${(Number(row.error_rate) * 100).toFixed(2)}% errors`;
}

// Platform summary (Health, Cost, Traces, Quality). Only observed values count; a use case without one is counted as unknown.
const decimals = (value: string) => value.split(".")[1]?.length ?? 0;
export function costTotalText(rows: PlatformRow[]) {
  const totals = new Map<string, { sum: number; places: number }>();
  let unknown = 0;
  for (const row of rows) {
    const observed = row.cost.filter(cell => cell.status === "observed" && cell.amount !== null && cell.amount !== undefined);
    if (!observed.length) unknown += 1;
    for (const cell of observed) {
      const key = `${cell.currency ?? ""} ${cell.kind}`.trim(), total = totals.get(key) ?? { sum: 0, places: 0 };
      totals.set(key, { sum: total.sum + Number(cell.amount), places: Math.max(total.places, decimals(cell.amount!)) });
    }
  }
  const text = [...totals].map(([key, total]) => `${total.sum.toFixed(total.places)} ${key}`).join(" · ");
  if (!text) return "unknown";
  return unknown ? `${text} · ${unknown} use case${unknown === 1 ? "" : "s"} unknown` : text;
}
// Alarm count, use cases that need attention, and unknown health.
export function healthText(rows: PlatformRow[]) {
  const alarms = rows.reduce((sum, row) => sum + row.alarms, 0);
  const attention = rows.filter(row => row.health === "warning" || row.health === "critical").length;
  const unknown = rows.filter(row => row.health === "unknown").length;
  return `${alarms} alarm${alarms === 1 ? "" : "s"} · ${attention} need attention${unknown ? ` · ${unknown} unknown` : ""}`;
}
// How many use cases have an observed error rate, and the highest one.
export function qualityText(rows: PlatformRow[]) {
  const observed = rows.filter(row => row.quality_status === "observed" && row.error_rate !== null && row.error_rate !== undefined);
  if (!observed.length) return "unknown";
  const worst = Math.max(...observed.map(row => Number(row.error_rate)));
  return `${observed.length} of ${rows.length} observed · highest ${(worst * 100).toFixed(2)}% errors`;
}
// Number of recent traces across the rows.
export const traceCountText = (rows: PlatformRow[]) => {
  const count = rows.reduce((sum, row) => sum + row.trace_refs.length, 0);
  return `${count} recent trace${count === 1 ? "" : "s"}`;
};
