import type { EnterpriseInsights, LedgerCostObservation } from "./contracts.generated";

export type ChartExclusion = { reference: string; reason: string };
export type CostHistoryEvidence = {
  reference: string;
  source: string;
  observedAt: string;
  expiresAt: string;
  status: LedgerCostObservation["status"];
  freshness: "current" | "historical";
  evidenceClass: LedgerCostObservation["evidence_class"];
  billingClass: LedgerCostObservation["billing_class"];
};
export type CostDay = {
  day: string;
  exactAmount: string;
  plotAmount: number | null;
  observations: string[];
  sources: string[];
  coverage: string[];
  evidence: CostHistoryEvidence[];
};
export type CostSeries = {
  key: string;
  label: string;
  applicationRef: string;
  environment: string;
  points: CostDay[];
};
export type DailyCostGroup = {
  key: string;
  kind: LedgerCostObservation["kind"];
  currency: string;
  billingClass: LedgerCostObservation["billing_class"];
  evidenceClass: LedgerCostObservation["evidence_class"];
  series: CostSeries[];
};

type Decimal = { units: bigint; scale: number };
const pairKey = (...values: string[]) => JSON.stringify(values);
const stamp = (value: string) => Date.parse(value);
const utcDay = (value: number) => new Date(value).toISOString().slice(0, 10);
const name = (application: string, environment: string, labels: Record<string, string>) =>
  labels[`${application}|${environment}`] ?? labels[pairKey(application, environment)]
    ?? `${labels[application] ?? application} · ${labels[environment] ?? environment}`;

// Accounting stays decimal; floating-point conversion belongs only to the
// visualization. Exact source amounts remain available in its accessible table.
function decimal(value: string): Decimal | null {
  if (value.length > 1024 || !/^\d+(?:\.\d+)?$/.test(value)) return null;
  const [integer, fraction = ""] = value.split(".");
  return { units: BigInt(integer + fraction), scale: fraction.length };
}
function add(left: Decimal, right: Decimal): Decimal {
  const scale = Math.max(left.scale, right.scale);
  return {
    scale,
    units: left.units * 10n ** BigInt(scale - left.scale) + right.units * 10n ** BigInt(scale - right.scale),
  };
}
function decimalText(value: Decimal): string {
  const digits = value.units.toString().padStart(value.scale + 1, "0");
  if (!value.scale) return digits;
  return `${digits.slice(0, -value.scale)}.${digits.slice(-value.scale)}`;
}
function normalize(value: string): string {
  const [integer, fraction = ""] = value.split(".");
  const cleanFraction = fraction.replace(/0+$/, "");
  const cleanInteger = integer.replace(/^0+(?=\d)/, "");
  return cleanFraction ? `${cleanInteger}.${cleanFraction}` : cleanInteger;
}
function plotAmount(value: string): number | null {
  const number = Number(value);
  // A chart cannot accurately carry every Decimal value. Keep such amounts in
  // the table instead of silently rounding financial evidence to fit the plot.
  if (!Number.isFinite(number) || number > Number.MAX_SAFE_INTEGER) return null;
  let text = String(number);
  if (text.includes("e")) {
    const [mantissa, exponentText] = text.split("e");
    const [integer, fraction = ""] = mantissa.split(".");
    const digits = integer + fraction, position = integer.length + Number(exponentText);
    text = position <= 0 ? `0.${"0".repeat(-position)}${digits}`
      : position >= digits.length ? digits + "0".repeat(position - digits.length)
      : `${digits.slice(0, position)}.${digits.slice(position)}`;
  }
  return normalize(text) === normalize(value) ? number : null;
}

export function dailyCostCharts(insights: EnterpriseInsights[], now: number, labels: Record<string, string> = {}) {
  const excluded: ChartExclusion[] = [];
  const candidates = insights.flatMap(insight => insight.finops.items.map(item => ({ insight, item })));
  const identities = new Map<string, number>();
  for (const { item } of candidates) {
    if (!item.ledger_ref || !item.ledger_event_ref) continue;
    const identity = pairKey(item.ledger_ref, item.ledger_event_ref, item.kind);
    identities.set(identity, (identities.get(identity) ?? 0) + 1);
  }
  const grouped = new Map<string, { kind: LedgerCostObservation["kind"]; currency: string;
    billingClass: LedgerCostObservation["billing_class"]; evidenceClass: LedgerCostObservation["evidence_class"]; series: Map<string, {
    applicationRef: string; environment: string; days: Map<string, {
      amount: Decimal; observations: string[]; sources: Set<string>; coverage: Set<string>; evidence: CostHistoryEvidence[];
    }>;
  }> }>();
  for (const { insight, item } of candidates) {
    let reason = "";
    const start = stamp(item.window_start), end = stamp(item.window_end), observed = stamp(item.observed_at), expiry = stamp(item.expires_at);
    const amount = decimal(item.amount);
    if (item.application_ref !== insight.application_ref || item.environment !== insight.environment)
      reason = "Cost coordinates differ from the selected workspace.";
    else if (![start, end, observed, expiry].every(Number.isFinite) || start >= end || end > observed || observed > now || expiry <= observed || !["fresh", "stale"].includes(item.status))
      reason = "The cost observation has invalid dates, freshness status or a future observation.";
    else if (!amount || !/^[A-Z]{3}$/.test(item.currency))
      reason = "The cost amount or currency cannot be represented as finite decimal evidence.";
    else if (item.kind === "unclassified")
      reason = "Unclassified amounts do not establish additive daily cost.";
    else if (!item.ledger_ref || !item.ledger_event_ref)
      reason = "A daily total requires an owner ledger and distinct event identity.";
    else if (identities.get(pairKey(item.ledger_ref, item.ledger_event_ref, item.kind)) !== 1)
      reason = "Repeated ledger event identity across the selected observations; excluded to prevent double counting.";
    else if (item.kind === "shared-infrastructure" && !item.attribution_rule_ref)
      reason = "Shared infrastructure needs an approved attribution rule.";
    else if (utcDay(start) !== utcDay(end - 1))
      reason = "This observation spans UTC days; its amount is not apportioned into invented daily costs.";
    if (reason) { excluded.push({ reference: item.observation_ref, reason }); continue; }
    const key = pairKey(item.kind, item.currency, item.billing_class ?? "", item.evidence_class ?? "");
    const workspace = pairKey(item.application_ref, item.environment), day = utcDay(start);
    const group = grouped.get(key) ?? { kind: item.kind, currency: item.currency,
      billingClass: item.billing_class, evidenceClass: item.evidence_class, series: new Map() };
    const series = group.series.get(workspace) ?? { applicationRef: item.application_ref, environment: item.environment, days: new Map() };
    const previous = series.days.get(day);
    series.days.set(day, {
      amount: previous ? add(previous.amount, amount!) : amount!,
      observations: [...previous?.observations ?? [], item.observation_ref],
      sources: new Set([...previous?.sources ?? [], item.source]),
      coverage: new Set([...previous?.coverage ?? [], item.coverage]),
      evidence: [...previous?.evidence ?? [], { reference: item.observation_ref, source: item.source, observedAt: item.observed_at,
        expiresAt: item.expires_at, status: item.status,
        freshness: expiry <= now || item.status === "stale" ? "historical" : "current",
        evidenceClass: item.evidence_class, billingClass: item.billing_class }],
    });
    group.series.set(workspace, series); grouped.set(key, group);
  }
  const groups: DailyCostGroup[] = [...grouped.entries()].map(([key, group]) => ({
    key, kind: group.kind, currency: group.currency, billingClass: group.billingClass, evidenceClass: group.evidenceClass,
    series: [...group.series.entries()].map(([workspace, series]) => ({
      key: workspace, applicationRef: series.applicationRef, environment: series.environment,
      label: name(series.applicationRef, series.environment, labels),
      points: [...series.days.entries()].sort(([a], [b]) => a.localeCompare(b)).map(([day, row]) => {
        const exactAmount = decimalText(row.amount);
        return { day, exactAmount, plotAmount: plotAmount(exactAmount), observations: row.observations,
          sources: [...row.sources].sort(), coverage: [...row.coverage].sort(), evidence: row.evidence };
      }),
    })).sort((a, b) => a.label.localeCompare(b.label)),
  })).sort((a, b) => a.kind.localeCompare(b.kind) || a.currency.localeCompare(b.currency));
  return { groups, excluded };
}

export function consumerHealthView(insights: EnterpriseInsights[], now: number, labels: Record<string, string> = {}) {
  const latest = new Map<string, ConsumerHealthRow>(), conflicts = new Set<string>();
  for (const insight of insights) for (const evidence of insight.consumer_operations ?? []) {
    if (evidence.application_ref !== insight.application_ref || evidence.environment !== insight.environment) continue;
    for (const row of evidence.health) {
      const observed = stamp(row.observed_at), expiry = stamp(row.expires_at);
      if (row.application_ref !== insight.application_ref || row.environment !== insight.environment
          || row.authority_scope_ref !== insight.application_ref || !row.canonical_application_ref
          || ![observed, expiry].every(Number.isFinite) || observed > now || expiry <= observed || expiry - observed > 3_600_000
          || !["healthy", "degraded", "unhealthy"].includes(row.health)) continue;
      const key = pairKey(row.application_ref, row.environment, row.resource_ref, row.source, row.release_ref ?? "", row.billing_class, row.evidence_class);
      const old = latest.get(key);
      if (old && stamp(old.observedAt) > observed) continue;
      if (old && stamp(old.observedAt) === observed && old.reportedHealth !== row.health) { conflicts.add(key); continue; }
      if (old && stamp(old.observedAt) < observed) conflicts.delete(key);
      latest.set(key, { key, label: name(row.application_ref, row.environment, labels), resourceRef: row.resource_ref,
        reportedHealth: row.health, reference: row.observation_ref, reasonCode: row.reason_code, source: row.source, observedAt: row.observed_at,
        expiresAt: row.expires_at, releaseRef: row.release_ref, evidenceClass: row.evidence_class, billingClass: row.billing_class,
        status: expiry <= now || row.status !== "fresh" ? "stale"
          : row.evidence_class !== "provider-live" ? "controlled"
          : row.billing_class !== "application-usage" ? "separate-traffic" : "current", truncated: evidence.truncated });
    }
  }
  const rows = [...latest.values()].map(row => conflicts.has(row.key) ? { ...row, status: "conflicting" as const } : row);
  const current = rows.filter(row => row.status === "current");
  return { rows: rows.sort((a, b) => a.label.localeCompare(b.label) || a.key.localeCompare(b.key)), current,
    healthy: current.filter(row => row.reportedHealth === "healthy").length,
    attention: current.filter(row => row.reportedHealth !== "healthy").length };
}
export type ConsumerHealthRow = { key: string; label: string; resourceRef: string; reportedHealth: "healthy" | "degraded" | "unhealthy";
  reference: string; reasonCode: string; source: string; observedAt: string; expiresAt: string; releaseRef: string | null;
  evidenceClass: "provider-live" | "local-deterministic" | "source-reviewed";
  billingClass: "application-usage" | "validation-canary" | "platform-overhead"; truncated: boolean;
  status: "current" | "stale" | "controlled" | "separate-traffic" | "conflicting" };
