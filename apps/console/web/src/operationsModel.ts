// Dashboards model: the dashboard tabs and their search params, capability groups, and the fleet and resource facts
// the screens show. Pure functions only; unknown values stay "Not recorded" or unknown, never a default.
import type { FleetDeployment } from "./api";
import type { ResourceInstance } from "./contracts.generated";
import { platformCatalog, type AigpEntry } from "./platformCatalog";

// The dashboard sections (one pill each), and the choices shown for them in order: from "is anything wrong?" to the detail.
export type DashboardTab = "overview" | "health" | "usecases" | "finops" | "blocked" | "controls" | "models" | "fleet" | "activities";
export const DASHBOARD_CHOICES: { id: DashboardTab; label: string; description: string }[] = [
  { id: "overview", label: "Overview", description: "Each card is one section. Open a card for its detailed dashboards." },
  { id: "health", label: "Health", description: "Health readings, unhealthy or stale items and waiting decisions." },
  { id: "usecases", label: "Usage", description: "Your use cases and their requests, runs and latency per day." },
  { id: "finops", label: "Cost", description: "What each use case costs, for which dates, and from which bill." },
  { id: "blocked", label: "Blocked requests", description: "Requests the Gateway refused, by kind and use case." },
  { id: "controls", label: "Controls", description: "One chart per control: what each control did." },
  { id: "models", label: "Models and routes", description: "Which models each use case uses, who can do what, and the routes." },
  { id: "fleet", label: "Inventory", description: "Assets, instances, fleet architecture, configuration and lineage, infrastructure." },
  { id: "activities", label: "Activities", description: "Recent work, waiting handoffs, and where to act on them." },
];
// Old bookmarks of the tabs that merged: Assets into Inventory, Access & routes into Models and routes.
const MERGED: Record<string, DashboardTab> = { assets: "fleet", access: "models" };
// The dashboard tab from ?dashboard=, or undefined when absent or unknown.
export function dashboardTab(search: string): DashboardTab | undefined {
  const raw = new URLSearchParams(search).get("dashboard") ?? "", value = MERGED[raw] ?? raw;
  return DASHBOARD_CHOICES.find(choice => choice.id === value)?.id;
}
// The search string with ?dashboard= set, or removed for an unknown tab.
export function dashboardSearch(search: string, tab: string) {
  const query = new URLSearchParams(search);
  if (DASHBOARD_CHOICES.some(choice => choice.id === tab)) query.set("dashboard", tab);
  else query.delete("dashboard");
  return query.toString();
}
// The search string with ?resource= set, or removed when empty.
export function resourceSearch(search: string, resourceRef: string) {
  const query = new URLSearchParams(search);
  if (resourceRef) query.set("resource", resourceRef); else query.delete("resource");
  return query.toString();
}

// Presentation groups retain all canonical capabilities. They do not imply that
// an adopter has installed or connected an instance of any listed capability.
export const OPERATION_GROUPS = [
  { id: "core", label: "Core & composition", domains: ["platform"] },
  { id: "shared", label: "Shared foundations", domains: ["shared"] },
  { id: "governance", label: "Governance", domains: ["governance"] },
  { id: "control_plane", label: "Control services", domains: ["control_plane"] },
  { id: "runtimes", label: "Runtimes & execution", domains: ["execution"] },
  { id: "delivery", label: "Delivery & releases", domains: ["delivery"] },
] as const;
// The catalogue capabilities of one presentation group; an unknown group has none.
export function groupCapabilities(groupId: string): AigpEntry[] {
  const group = OPERATION_GROUPS.find(item => item.id === groupId);
  return group ? platformCatalog.filter(entry => (group.domains as readonly string[]).includes(entry.domain)) : [];
}

// True unless the runtime is observed running, healthy, with fresh telemetry and an unexpired observation.
export function deploymentNeedsAttention(item: FleetDeployment, now = Date.now()) {
  return item.runtime_status !== "running" || !item.runtime_observation_ref || !["healthy", "passed"].includes(item.health_status)
    || item.telemetry_status !== "fresh" || !item.runtime_expires_at
    || !Number.isFinite(Date.parse(item.runtime_expires_at)) || Date.parse(item.runtime_expires_at) <= now;
}
// The observation status text: none, expired, or the observed runtime status.
export function deploymentObservation(item: FleetDeployment, now = Date.now()) {
  const expiry = item.runtime_expires_at ? Date.parse(item.runtime_expires_at) : NaN;
  if (!item.runtime_observation_ref) return "No runtime observation";
  if (!Number.isFinite(expiry) || expiry <= now || item.telemetry_status === "stale") return "Observation expired";
  return item.runtime_status === "running" ? "Observed running" : item.runtime_status === "stopped" ? "Observed stopped" : "Runtime status unknown";
}
// The value, or "Not recorded" when empty.
export function displayUnknown(value: string | null | undefined) {
  return value?.trim() ? value : "Not recorded";
}
// The one display of a cost: dollars and cents ("$0.21"), "< $0.01" for a small non-zero amount, else "Unknown".
export function dollars(value?: string | number | null) {
  const amount = value === null || value === undefined || value === "" ? NaN : Number(value);
  if (!Number.isFinite(amount)) return "Unknown";
  const sign = amount < 0 ? "-" : "";
  return amount !== 0 && Math.abs(amount) < 0.005 ? `${sign}< $0.01` : `${sign}$${Math.abs(amount).toFixed(2)}`;
}
// The one display of an API timestamp: the reader's local time with its zone ("25 Dec 2026, 18:58:16 SGT"; "time"
// alone: "18:58:16 SGT"), else "Not recorded". ``timeZone`` pins the zone (tests); default: the browser's.
export function recordedTime(value?: string | null, { time = false, timeZone }: { time?: boolean; timeZone?: string } = {}) {
  if (!value || !Number.isFinite(Date.parse(value))) return "Not recorded";
  return new Intl.DateTimeFormat(undefined, {
    ...(time ? {} : { day: "numeric", month: "short", year: "numeric" }),
    hour: "2-digit", minute: "2-digit", second: "2-digit", hourCycle: "h23", timeZoneName: "short", timeZone,
  }).format(new Date(value));
}
// How long a human review has waited; an unreadable time stays unknown.
export function waitingText(createdAt: string, now = Date.now()) {
  const minutes = Math.floor((now - Date.parse(createdAt)) / 60_000);
  if (!Number.isFinite(minutes) || minutes < 0) return "Unknown";
  return minutes < 60 ? `${minutes} min` : minutes < 2880 ? `${Math.floor(minutes / 60)} h` : `${Math.floor(minutes / 1440)} d`;
}
// Label and value rows for a resource instance's facts table.
export function resourceFactRows(instance: ResourceInstance, now = Date.now()): [string, string][] {
  const binding = instance.instance_kind === "configured-binding";
  const rows: [string, string][] = [
    ["Capability", instance.capability], ["Version", displayUnknown(instance.version)],
    ["Application", instance.application_ref], ["Environment", instance.environment ?? "Application-wide baseline"],
    ["Record type", instance.instance_kind.replaceAll("-", " ")], ["Status source", instance.status_source],
  ];
  if (instance.ownership) rows.push(
    ["Project", instance.ownership.project],
    ["Asset layer", instance.ownership.layer],
    ["Purpose", instance.ownership.purpose],
    ["Ownership source", instance.ownership.source_ref],
    ...Object.entries(instance.ownership.tags).map(([key, value]): [string, string] => [`Tag · ${key}`, value]),
  );
  if (instance.inventory) {
    const observed = Date.parse(instance.inventory.observed_at), expiry = Date.parse(instance.inventory.expires_at);
    rows.push(
      ["Inventory source", instance.inventory.source_ref],
      ["Inventory observed", recordedTime(instance.inventory.observed_at)],
      ["Inventory valid until", recordedTime(instance.inventory.expires_at)],
      ["Resource type", instance.inventory.resource_type],
      ["Inventory snapshot", !Number.isFinite(observed) || !Number.isFinite(expiry) || observed > now || expiry <= now
        ? "Snapshot expired or unavailable" : instance.inventory.infrastructure_status.replaceAll("-", " ")],
    );
  }
  if (binding) {
    if (instance.system_ref) rows.push(["System", instance.system_ref]);
    if (instance.owner_ref) rows.push(["Owner", instance.owner_ref]);
    if (instance.provider) rows.push(["Configured provider", instance.provider]);
    if (instance.model_refs.length) rows.push(["Inference bindings", instance.model_refs.join(", ")]);
    if (instance.runtime_refs.length) rows.push(["Runtime requirements", instance.runtime_refs.join(", ")]);
    // Bindings record control intent. Runtime heartbeats, deployment cost,
    // location and SDK versions belong to deployed/observed instances.
    return rows;
  }
  const setup = instance.delivery_setup_snapshot;
  rows.push(
    ["Use case", displayUnknown(instance.use_case)], ["Owner", displayUnknown(instance.owner_ref)],
    ["Provider", displayUnknown(instance.provider)], ["Location", displayUnknown(instance.location_ref)],
    [instance.inventory ? "Runtime observed" : "Observed", recordedTime(instance.observed_at)],
    [instance.inventory ? "Runtime valid until" : "Valid until", instance.expires_at ? recordedTime(instance.expires_at) : "No validity window recorded"],
  );
  if (instance.instance_kind === "deployment" || setup || instance.runtime_refs.length) rows.push(
    ["SDK release", setup?.sdk_ref ?? "No certified delivery setup recorded"],
    ["Runtime", setup?.runtime_ref ?? (instance.runtime_refs.join(", ") || "No runtime binding recorded")],
    ["Orchestration", setup?.orchestration_ref ?? "No orchestration selection recorded"],
  );
  const cost = instance.cost;
  rows.push(["Current cost", !cost ? "No billing observation recorded"
    : !Number.isFinite(Date.parse(cost.expires_at)) || Date.parse(cost.expires_at) <= now
      ? "Observation expired · refresh billing evidence"
      : `${cost.amount.toFixed(2)} ${cost.currency}`]);
  return rows;
}
// The deployments built from one source revision.
export function sourceLinkedDeployments(source: string, rows: FleetDeployment[]) {
  return rows.filter(row => row.source_revision === source);
}
