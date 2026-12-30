import { parityCapture } from "./parity-capture";
parityCapture();
/** Synthetic recorded evidence: these checks do not certify a native provider. */
import { expect, test, type Page } from "@playwright/test";

const digest = "sha256:" + "a".repeat(64);
const workspaces = [
  { safe: "application:alpha", canonical: "application:alpha", label: "Alpha service", environment: "environment:production", environmentLabel: "Production" },
  { safe: "application:beta", canonical: "application:beta", label: "Beta service", environment: "environment:staging", environmentLabel: "Staging" },
  // A scope ref is the application (5.6 removed allocated scopes with a separate canonical application_ref).
  { safe: "application:organisation:controlled:gamma:environment:qa", canonical: "application:organisation:controlled:gamma:environment:qa", label: "Gamma service", environment: "environment:qa", environmentLabel: "QA" },
];
async function fixture(page: Page, historical = false) {
  const nowMillis = Date.now(), now = new Date(nowMillis).toISOString(), future = new Date(nowMillis + 3_600_000).toISOString();
  const observedAt = historical ? new Date(nowMillis - 60_000).toISOString() : now;
  const expiresAt = historical ? new Date(nowMillis - 30_000).toISOString() : new Date(nowMillis + 300_000).toISOString();
  const status = historical ? "stale" : "fresh";
  const dayStart = Math.floor(nowMillis / 86_400_000) * 86_400_000 - 2 * 86_400_000;
  const metricStart = Math.floor(nowMillis / 300_000) * 300_000 - 1_200_000;
  const timestamps = [metricStart, metricStart + 600_000].map(value => new Date(value).toISOString());
  const activityDays = [2, 1].map(offset => new Date(Math.floor(nowMillis / 86_400_000) * 86_400_000 - offset * 86_400_000).toISOString().slice(0, 10));
  const calls: { method: string; path: string; application: string | null; environment: string | null }[] = [], errors: string[] = [];
  page.on("pageerror", error => errors.push(error.message));
  await page.route("**/v1/**", async route => {
    const request = route.request(), url = new URL(request.url()), path = url.pathname;
    calls.push({ method: request.method(), path, application: url.searchParams.get("application_ref"), environment: url.searchParams.get("environment") });
    let result: unknown = [];
    if (path === "/v1/session") result = { subject: "actor:chart-audit", actions: ["*"],
      scope_refs: workspaces.flatMap(workspace => [workspace.safe, workspace.environment]), action_scope_refs: null,
      console_roles: ["admin"], visible_sections: ["overview", "dashboard", "observability"] };
    else if (path === "/v1/scopes") result = workspaces.flatMap(workspace => [
      { scope_type: "application", safe_ref: workspace.safe, display_name: workspace.label, security_domain_ref: "security-domain:controlled",
        environment: workspace.environment },
      { scope_type: "environment", safe_ref: workspace.environment, display_name: workspace.environmentLabel,
        security_domain_ref: "security-domain:controlled", environment: workspace.environment },
    ]);
    else if (path === "/v1/operations/insights") {
      const workspace = workspaces.find(item => item.safe === url.searchParams.get("application_ref")
        && item.environment === url.searchParams.get("environment"));
      if (!workspace) { await route.fulfill({ status: 403, json: { detail: "Exact authorized workspace is required." } }); return; }
      const costs = [
        { amount: "0.10", currency: "USD", kind: "priced-usage", id: "priced:first" },
        { amount: "0.20", currency: "USD", kind: "priced-usage", id: "priced:second" },
        { amount: "0.40", currency: "EUR", kind: "priced-usage", id: "priced:eur" },
        { amount: "1.00", currency: "USD", kind: "reservation", id: "reservation" },
      ].map(item => ({
        observation_ref: `cost:${workspace.safe}:${item.id}`, ledger_ref: "ledger:controlled", ledger_event_ref: `event:${workspace.safe}:${item.id}`,
        amount: item.amount, currency: item.currency, kind: item.kind, application_ref: workspace.safe, environment: workspace.environment,
        resource_ref: `runtime:${workspace.safe}`, attribution_rule_ref: null, coverage: "complete", source: "ledger:controlled",
        window_start: new Date(dayStart + 36_000_000).toISOString(), window_end: new Date(dayStart + 39_600_000).toISOString(),
        observed_at: observedAt, expires_at: historical ? expiresAt : future, status, price_version: "prices:controlled", trace_ref: null, release_ref: null,
      }));
      result = {
        schema_version: "aigp.enterprise-insights.v1", observed_at: now, application_ref: workspace.safe, environment: workspace.environment,
        assets: { items: [], edges: [], type_counts: {}, source: "source:controlled", counts_scope: "returned-authorized-inventory", truncated: false },
        access: { status: "available", reason: "Controlled current grants.", identity_layers: [], grants: [], routes: [], identity: null },
        attention: { items: [], counts_by_severity: {}, source: "source:controlled" },
        finops: { items: costs, budgets: [], categories: [
          { kind: "priced-usage", currency: "USD", amount: "0.30", status: "observed", observation_count: 2, reason: "Distinct controlled events." },
          { kind: "priced-usage", currency: "EUR", amount: "0.40", status: "observed", observation_count: 1, reason: "A separate currency." },
          { kind: "reservation", currency: "USD", amount: "1.00", status: "observed", observation_count: 1, reason: "A separate accounting class." },
        ], source: "ledger:controlled", reason: "Accounting categories stay separate.", truncated: false, aggregation: "separate-accounting-categories" },
        consumer_operation_status: "available",
        consumer_operations: [{ application_ref: workspace.safe, environment: workspace.environment,
          source: "source:controlled-consumer", truncated: false,
          metrics: [17, 0].map((value, index) => ({ measurement_ref: `measurement:${workspace.safe}:${index}`,
            resource_ref: `application-api:${workspace.safe}`, application_ref: workspace.safe,
            canonical_application_ref: workspace.canonical, environment: workspace.environment, authority_scope_ref: workspace.safe,
            metric: "requests", value: String(value), unit: "Count", statistic: "Sum",
            window_start: timestamps[index], window_end: new Date(metricStart + index * 600_000 + 300_000).toISOString(),
            observed_at: observedAt, expires_at: expiresAt, source: "source:controlled-consumer",
            evidence_class: "provider-live", billing_class: "application-usage", status, coverage: "partial",
            release_ref: `release:${workspace.safe}:1` })),
          health: [{ observation_ref: `health:${workspace.safe}`, resource_ref: `application-api:${workspace.safe}`,
            application_ref: workspace.safe, canonical_application_ref: workspace.canonical, environment: workspace.environment,
            authority_scope_ref: workspace.safe, health: workspace === workspaces[1] ? "unhealthy" : "healthy",
            reason_code: workspace === workspaces[1] ? "REQUEST_FAILURES" : "MEASURED_READY", source: "source:controlled-consumer",
            observed_at: observedAt, expires_at: expiresAt, evidence_class: "provider-live",
            billing_class: "application-usage", status, release_ref: `release:${workspace.safe}:1` }],
        }],
        runtime_infrastructure: [{
          binding_ref: `binding:${workspace.safe}`, application_ref: workspace.canonical, environment: workspace.environment, scope_ref: workspace.safe,
          provider: "provider:controlled", configured_version: "1", native_revision_ref: `native:${workspace.safe}:1`,
          expected_configuration_digest: digest, observed_code_sha256: digest, observation_digest: digest,
          source: "provider:controlled", observed_at: now, expires_at: future, infrastructure_status: "ready", metric_status: "partial",
          coverage: "infrastructure-and-provider-metrics-only", ordinary_traffic_verified: false, reason_code: "CONTROLLED_PERIODS",
          metrics: [
            { metric: "invocations", statistic: "Sum", unit: "Count", values: [3, 7] },
            { metric: "errors", statistic: "Sum", unit: "Count", values: [1, 0] },
            { metric: "duration", statistic: "p95", unit: "Milliseconds", values: [125, 175] },
          ].map(metric => ({ ...metric, timestamps, period_seconds: 300, expected_periods: 3, coverage: "partial-provider-window",
            source: "metrics:controlled", window_start: new Date(metricStart).toISOString(), window_end: new Date(metricStart + 900_000).toISOString(),
            observed_at: now })),
        }],
      };
    } else if (path === "/v1/execute/native/onboarding") result = [{ approval: { use_case_ref: "use-case:alpha" } }];
    else if (path === "/v1/execute/cost-estimate") result = { scope_ref: url.searchParams.get("scope_ref"), periods: [], reason: "Unknown: no estimate yet." };
    else if (path === "/v1/execute/activity-daily") result = { scope_ref: "use-case:alpha", as_of: `${activityDays[1]}T02:00:00Z`,
      label: `Daily rollup of Runtime metrics and spans · as of ${activityDays[1]} 02:00 UTC`, days: [
        { day: activityDays[0], status: "unknown", invocations: null, errors: null, requests: null, latency_p50_ms: null, latency_p90_ms: null, latency_avg_ms: null },
        { day: activityDays[1], status: "recorded", invocations: 12, errors: 0, requests: 12, latency_p50_ms: "3298.97", latency_p90_ms: "5733.98", latency_avg_ms: null },
      ] };
    else if (path === "/v1/operations/dashboard") result = {
      observed_at: now, groups: [], fleet: [], health: [], cost_status: "unavailable", model_status: "unavailable", pending_reviews: 0,
    };
    await route.fulfill({ json: result });
  });
  return { calls, errors, activityDays, day: new Date(dayStart).toISOString().slice(0, 10),
    observedAt, expiresAt };
}

async function choose(page: Page, field: string, option: string | RegExp) {
  await page.getByRole("button", { name: new RegExp(field) }).click();
  await page.getByRole("option", { name: option, exact: typeof option === "string" }).click();
}

test("All use cases chart exact dated costs with separate accounting classes, currencies and scoped payloads", async ({ page }) => {
  const state = await fixture(page);
  await page.goto("/dashboard?dashboard=finops");
  await expect(page.getByText("All authorized use cases", { exact: true })).toBeVisible();
  await expect.poll(() => new Set(state.calls.filter(call => call.path === "/v1/operations/insights").map(call => call.application)).size).toBe(3);
  await choose(page, "Chart cost class and currency", "Priced usage · USD");
  await page.getByRole("button", { name: "Exact daily amounts and source observations", exact: true }).click();
  const table = page.getByRole("table", { name: "Exact daily cost observations", exact: true });
  await expect(table.getByRole("row")).toHaveCount(4);
  await expect(table.getByRole("cell", { name: "0.30 USD", exact: true })).toHaveCount(3);
  await expect(table).toContainText("Alpha service");
  await expect(table).toContainText("Beta service");
  await expect(table).toContainText("Gamma service");
  await expect(table).toContainText("ledger:controlled");
  await expect(table.getByRole("cell", { name: state.day, exact: true })).toHaveCount(3);
  await choose(page, "Chart cost class and currency", "Priced usage · EUR");
  await expect(table.getByRole("cell", { name: "0.40 EUR", exact: true })).toHaveCount(3);
  await choose(page, "Chart cost class and currency", "Reservations · USD");
  await expect(table.getByRole("cell", { name: "1.00 USD", exact: true })).toHaveCount(3);
  for (const call of state.calls.filter(item => item.path === "/v1/operations/insights")) {
    expect(workspaces.some(workspace => workspace.safe === call.application && workspace.environment === call.environment)).toBe(true);
  }
  expect(state.calls.every(call => call.method === "GET")).toBe(true);
  expect(state.errors).toEqual([]);
  expect(await page.evaluate(() => document.documentElement.scrollWidth - document.documentElement.clientWidth)).toBeLessThanOrEqual(1);
});
