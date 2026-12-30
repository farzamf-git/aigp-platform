import { describe, expect, it } from "vitest";
import type { EnterpriseInsights, LedgerCostObservation, MeasuredRuntimeMetric, RuntimeInfrastructureEvidence } from "./contracts.generated";
import { consumerHealthView, dailyCostCharts } from "./dashboardChartsModel";

const now = Date.parse("2026-10-22T12:00:00Z"), app = "application:one", env = "environment:prod";
function cost(overrides: Partial<LedgerCostObservation> = {}): LedgerCostObservation {
  return {
    amount: "0.10", application_ref: app, environment: env, currency: "USD", kind: "priced-usage",
    observation_ref: "cost:one", resource_ref: "resource:one", source: "ledger:owner",
    ledger_ref: "ledger:one", ledger_event_ref: "event:one", attribution_rule_ref: null, coverage: "complete",
    window_start: "2026-10-20T10:00:00Z", window_end: "2026-10-20T11:00:00Z", observed_at: "2026-10-20T11:01:00Z",
    expires_at: "2026-10-23T12:00:00Z", status: "fresh", price_version: null, release_ref: null, trace_ref: null,
    billing_class: null, evidence_class: null,
    ...overrides,
  };
}
function metric(overrides: Partial<MeasuredRuntimeMetric> = {}): MeasuredRuntimeMetric {
  return {
    metric: "invocations", statistic: "Sum", unit: "Count", window_start: "2026-10-22T10:00:00Z",
    window_end: "2026-10-22T10:15:00Z", observed_at: "2026-10-22T10:16:00Z", period_seconds: 300,
    timestamps: ["2026-10-22T10:00:00Z", "2026-10-22T10:10:00Z"], values: [3, 7],
    expected_periods: 3, coverage: "partial-provider-window", source: "metrics:qualified-provider", ...overrides,
  };
}
function runtime(overrides: Partial<RuntimeInfrastructureEvidence> = {}): RuntimeInfrastructureEvidence {
  return {
    application_ref: app, environment: env, scope_ref: app, binding_ref: "binding:runtime",
    provider: "provider:one", configured_version: "1", native_revision_ref: "native:qualified:1",
    expected_configuration_digest: "digest:one", observed_code_sha256: "sha:one", observation_digest: "digest:observation",
    source: "source:approved", coverage: "infrastructure-and-provider-metrics-only", ordinary_traffic_verified: false,
    observed_at: "2026-10-22T10:16:00Z", expires_at: "2026-10-23T12:00:00Z",
    infrastructure_status: "ready", metric_status: "partial", metrics: [metric()], reason_code: "measured",
    ...overrides,
  };
}
function insights(costs: LedgerCostObservation[] = [], metrics: RuntimeInfrastructureEvidence[] = [], application = app): EnterpriseInsights {
  return {
    schema_version: "aigp.enterprise-insights.v1", observed_at: "2026-10-22T10:16:00Z",
    application_ref: application, environment: env, finops: { items: costs }, runtime_infrastructure: metrics,
  } as EnterpriseInsights;
}

describe("recorded financial chart semantics", () => {
  it("adds decimal ledger events exactly while preserving missing days and separating currency/classes", () => {
    const data = insights([
      cost(), cost({ observation_ref: "cost:two", ledger_event_ref: "event:two", amount: "0.20" }),
      cost({ observation_ref: "cost:three", ledger_event_ref: "event:three", amount: "0.40",
        window_start: "2026-10-22T10:00:00Z", window_end: "2026-10-22T11:00:00Z", observed_at: "2026-10-22T11:01:00Z" }),
      cost({ observation_ref: "cost:eur", ledger_event_ref: "event:eur", currency: "EUR" }),
      cost({ observation_ref: "cost:reservation", kind: "reservation" }),
    ]);
    const result = dailyCostCharts([data], now, { [`${app}|${env}`]: "One · Production" });
    expect(result.groups).toHaveLength(3);
    const group = result.groups.find(row => row.currency === "USD" && row.kind === "priced-usage")!;
    expect(group.series[0].label).toBe("One · Production");
    expect(group.series[0].points.map(row => [row.day, row.exactAmount, row.plotAmount])).toEqual([
      ["2026-10-20", "0.30", 0.3], ["2026-10-22", "0.40", 0.4],
    ]);
    expect(result.excluded).toEqual([]);
  });
  it("rejects duplicated ledger identity globally across independently authorized workspace payloads", () => {
    const other = "application:other";
    const result = dailyCostCharts([insights([cost()]), insights([cost({ application_ref: other })], [], other)], now);
    expect(result.groups).toEqual([]);
    expect(result.excluded).toHaveLength(2);
    expect(result.excluded.every(row => row.reason.includes("Repeated ledger event"))).toBe(true);
    expect(dailyCostCharts([insights([cost()]), insights([cost()])], now).groups).toEqual([]);
  });
  it("does not assign cross-day intervals to a day, count unkeyed/unclassified evidence, or invent shared attribution", () => {
    const result = dailyCostCharts([insights([
      cost({ observation_ref: "cost:cross", window_start: "2026-10-19T23:00:00Z", window_end: "2026-10-20T01:00:00Z", ledger_event_ref: "event:cross" }),
      cost({ observation_ref: "cost:unkeyed", ledger_ref: null, ledger_event_ref: null }),
      cost({ observation_ref: "cost:unclassified", kind: "unclassified" }),
      cost({ observation_ref: "cost:shared", kind: "shared-infrastructure" }),
    ])], now);
    expect(result.groups).toEqual([]);
    expect(result.excluded.map(row => row.reason).join(" ")).toMatch(/UTC days.*owner ledger.*Unclassified.*attribution rule/);
  });
  it("accepts an interval ending at midnight as the preceding exclusive UTC day and preserves actual zero", () => {
    const result = dailyCostCharts([insights([cost({ amount: "0.0000", window_start: "2026-10-20T23:00:00Z",
      window_end: "2026-10-21T00:00:00Z", observed_at: "2026-10-21T00:01:00Z" })])], now);
    expect(result.groups[0].series[0].points[0]).toMatchObject({ day: "2026-10-20", exactAmount: "0.0000", plotAmount: 0 });
  });
  it("excludes foreign, invalid-dated, future and malformed observations", () => {
    const result = dailyCostCharts([insights([
      cost({ observation_ref: "cost:foreign", application_ref: "application:foreign", ledger_event_ref: "event:foreign" }),
      cost({ observation_ref: "cost:invalid-time", expires_at: "2026-10-20T11:00:00Z", ledger_event_ref: "event:invalid-time" }),
      cost({ observation_ref: "cost:future", observed_at: "2026-10-23T10:00:00Z", ledger_event_ref: "event:future" }),
      cost({ observation_ref: "cost:nan", amount: "NaN", ledger_event_ref: "event:nan" }),
    ])], now);
    expect(result.groups).toEqual([]);
    expect(result.excluded).toHaveLength(4);
  });
  it("retains immutable expired costs with original dates and explicit historical freshness", () => {
    const historical = cost({ expires_at: "2026-10-20T11:06:00Z", status: "stale",
      evidence_class: "provider-live", billing_class: "application-usage" });
    const result = dailyCostCharts([insights([historical, cost({ observation_ref: "cost:current",
      ledger_event_ref: "event:current", amount: "0.20", evidence_class: "provider-live", billing_class: "application-usage" })])], now);
    const point = result.groups[0].series[0].points[0];
    expect(point).toMatchObject({ day: "2026-10-20", exactAmount: "0.30", plotAmount: 0.3 });
    expect(point.evidence).toEqual([
      { reference: historical.observation_ref, source: historical.source, observedAt: historical.observed_at, expiresAt: historical.expires_at,
        status: "stale", freshness: "historical", evidenceClass: "provider-live", billingClass: "application-usage" },
      expect.objectContaining({ reference: "cost:current", freshness: "current" }),
    ]);
    expect(result.excluded).toEqual([]);
    // Source freshness cannot be renewed by a date-only chart calculation.
    expect(historical.expires_at).toBe("2026-10-20T11:06:00Z");
    expect(dailyCostCharts([insights([cost({ status: "fresh", expires_at: "2026-10-20T11:06:00Z" })])], now)
      .groups[0].series[0].points[0].evidence[0].freshness).toBe("historical");
  });
  it("separates billing and evidence classes and still rejects repeated stale ledger events", () => {
    const ordinary = cost({ billing_class: "application-usage", evidence_class: "provider-live", status: "stale" });
    const canary = cost({ ledger_event_ref: "event:canary", observation_ref: "cost:canary", billing_class: "validation-canary", evidence_class: "provider-live", status: "stale" });
    const controlled = cost({ ledger_event_ref: "event:local", observation_ref: "cost:local", billing_class: "application-usage", evidence_class: "local-deterministic" });
    const result = dailyCostCharts([insights([ordinary, canary, controlled])], now);
    expect(result.groups).toHaveLength(3);
    expect(result.groups.map(row => [row.billingClass, row.evidenceClass])).toEqual(expect.arrayContaining([
      ["application-usage", "provider-live"], ["validation-canary", "provider-live"], ["application-usage", "local-deterministic"],
    ]));
    expect(dailyCostCharts([insights([ordinary, { ...ordinary, observation_ref: "cost:repeat" }])], now).groups).toEqual([]);
    expect(dailyCostCharts([insights([cost({ status: "unsupported" as LedgerCostObservation["status"] })])], now).groups).toEqual([]);
  });
  it("keeps high-precision and large decimal amounts exact in tables instead of rounding them into chart values", () => {
    const value = "999999999999999999.1234567890123456789";
    const result = dailyCostCharts([insights([cost({ amount: value })])], now);
    expect(result.groups[0].series[0].points[0]).toMatchObject({ exactAmount: value, plotAmount: null });
    expect(dailyCostCharts([insights([cost({ amount: "0.0000001" })])], now).groups[0].series[0].points[0].plotAmount).toBe(1e-7);
  });
  it("keeps selected workspace amounts separate even when their UTC days and labels match", () => {
    const other = "application:other";
    const result = dailyCostCharts([insights([cost()]), insights([cost({ application_ref: other, ledger_event_ref: "event:other" })], [], other)], now);
    expect(result.groups[0].series).toHaveLength(2);
    expect(new Set(result.groups[0].series.map(row => row.key)).size).toBe(2);
  });
});

function consumer(application = app, changes: Record<string, unknown> = {}) {
  const metric = { measurement_ref: `measurement:${application}:first`, resource_ref: "resource:api",
    application_ref: application, canonical_application_ref: application, authority_scope_ref: application, environment: env,
    metric: "requests", value: "7", unit: "Count", statistic: "Sum", source: "source:consumer",
    window_start: "2026-10-22T11:50:00Z", window_end: "2026-10-22T11:55:00Z", observed_at: "2026-10-22T11:56:00Z",
    expires_at: "2026-10-22T12:01:00Z", status: "fresh", coverage: "complete", evidence_class: "provider-live",
    billing_class: "application-usage", release_ref: "release:one", ...changes };
  const data = insights([], [runtime()], application);
  return { ...data, consumer_operation_status: "available", consumer_operations: [{ application_ref: application, environment: env,
    source: "source:consumer", truncated: false, metrics: [metric], health: [] }] } as EnterpriseInsights;
}

describe("approved consumer health semantics", () => {
  it("does not make stale health current", () => {
    const old = consumer(app, { status: "stale", expires_at: "2026-10-22T11:57:00Z" });
    const observation = old.consumer_operations[0].metrics[0];
    const health = { ...observation, observation_ref: "health:stale", health: "healthy", reason_code: "OLD_READY" };
    const staleHealth = { ...old, consumer_operations: [{ ...old.consumer_operations[0], health: [health] }] } as EnterpriseInsights;
    expect(consumerHealthView([staleHealth], now).current).toEqual([]);
    expect(consumerHealthView([staleHealth], now).healthy).toBe(0);
    expect(consumerHealthView([staleHealth], now).rows[0].status).toBe("stale");
  });
  it("uses newest explicit health, keeps stale/control/canary apart, and rejects same-time conflicts", () => {
    const data = consumer();
    const base = data.consumer_operations[0].metrics[0];
    const health = { ...base, observation_ref: "health:one", health: "healthy", reason_code: "READY" };
    const withHealth = (rows: unknown[]) => ({ ...data, consumer_operations: [{ ...data.consumer_operations[0], health: rows }] }) as EnterpriseInsights;
    expect(consumerHealthView([withHealth([health])], now).healthy).toBe(1);
    for (const change of [{ expires_at: "2026-10-22T11:59:00Z" }, { evidence_class: "local-deterministic" }, { billing_class: "validation-canary" }]) {
      expect(consumerHealthView([withHealth([{ ...health, ...change }])], now).current).toEqual([]);
    }
    const newer = { ...health, observation_ref: "health:later", health: "unhealthy", observed_at: "2026-10-22T11:57:00Z", expires_at: "2026-10-22T12:02:00Z" };
    expect(consumerHealthView([withHealth([health, newer])], now).attention).toBe(1);
    expect(consumerHealthView([withHealth([health, { ...health, health: "unhealthy" }])], now).rows[0].status).toBe("conflicting");
    expect(consumerHealthView([insights([], [runtime()])], now).current).toEqual([]);
  });
});
