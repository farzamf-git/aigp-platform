import { parityCapture } from "./parity-capture";
parityCapture();
/** Controlled contract fixtures. No native provider certification is inferred. */
import { expect, test, type Page } from "@playwright/test";
import AxeBuilder from "@axe-core/playwright";
// These specs exercise pages that still read one scope, so they start in the search's single use case mode.
test.beforeEach(async ({ page }) => { await page.addInitScript(() => sessionStorage.setItem("aigp.console.search", JSON.stringify({ mode: "use-case" }))); });

const application = "application:reference", environment = "environment:reference";
const allocatedApplication = "application:organisation:controlled:reference:environment:reference";
const digest = "sha256:" + "a".repeat(64);
type PortfolioFixtureOptions = {
  secondInsightsFailure?: boolean;
  observedBudgetBalances?: boolean;
};
async function fixture(page: Page, observer = false, secondWorkspace = false, allocated = false, ownedInventory = false,
  canonicalAssetCoordinates = false, options: PortfolioFixtureOptions = {}) {
  const now = new Date().toISOString(), future = new Date(Date.now() + 300_000).toISOString();
  const calls: { method: string; path: string; body: any; url: URL; key?: string }[] = [];
  const errors: string[] = [];
  const authorityApplication = allocated ? allocatedApplication : application;
  const instance = { resource_ref: "resource:registered-gateway", capability: "gateway", group_id: "control_plane", label: "Shared gateway",
    application_ref: authorityApplication, environment, instance_kind: "registered-resource", status: "registered", status_source: "source:controlled",
    provider: "aws", location_ref: "region:controlled", configuration: { service_ref: "service:gateway" }, configuration_digest: digest,
    lineage_refs: ["operation:registered"], observed_at: null, expires_at: null, cost: null, delivery_setup_snapshot: null, deployment_ref: null,
    model_refs: [], runtime_refs: [], owner_ref: null, system_ref: null, use_case: null, version: null };
  page.on("pageerror", error => errors.push(error.message));
  const assets = [
    { asset_ref: "asset:agent", asset_type: "agent", label: "Governed assistant", binding_ref: "agent:one", application_ref: application, environment,
      group_id: "execution", registration_status: "registered", admission_status: "quarantined", deployment_status: "unavailable", observed_health: "unknown",
      source: "source:controlled", instance: null, owner_ref: "owner:builders", version: "release:1", lineage_refs: ["config:exact"], risk: null,
      infrastructure_status: "unavailable", provider_binding_ref: null },
    { asset_ref: "asset:gateway", asset_type: "gateway", label: "Shared gateway", binding_ref: "gateway:shared", application_ref: application, environment,
      group_id: "control_plane", registration_status: "configured", admission_status: "unavailable", deployment_status: "unavailable", observed_health: "unknown",
      source: "source:controlled", instance: allocated ? instance : null, owner_ref: "owner:platform", version: "release:2", lineage_refs: [], risk: null,
      infrastructure_status: "unavailable", provider_binding_ref: null },
  ];
  if (ownedInventory) {
    Object.assign(assets[0], { ownership: { project: "COA", layer: "application", purpose: "operational", source_ref: "inventory:controlled", tags: {} } });
    const ownership = { project: "AIGP", layer: "platform", purpose: "operational", source_ref: "inventory:controlled", tags: { "aigp:capability": "console" } };
    Object.assign(assets[1], { registration_status: "registered", infrastructure_status: "ready", deployment_status: "provisioned",
      ownership, instance: { ...instance, ownership, status_source: "aws:reviewed-platform-inventory" } });
    assets.push({ ...assets[0], asset_ref: "asset:validation", label: "Isolated validation registration", binding_ref: "service:validation",
      ownership: { project: "AIGP", layer: "application", purpose: "validation", source_ref: "inventory:controlled", tags: {} },
    } as typeof assets[number]);
  }
  const insight = {
    schema_version: "aigp.enterprise-insights.v1", observed_at: now, application_ref: application, environment,
    runtime_infrastructure: [{ binding_ref: "runtime:approved", application_ref: application, environment, scope_ref: application, provider: "aws",
      observed_at: now, expires_at: future, infrastructure_status: "ready", configured_version: "version:controlled",
      observed_code_sha256: "code:controlled", expected_configuration_digest: digest, native_revision_ref: "revision:controlled",
      observation_digest: digest, source: "provider:controlled", coverage: "infrastructure-and-provider-metrics-only",
      ordinary_traffic_verified: false, metric_status: "partial", reason_code: "INFRASTRUCTURE_READY_TRAFFIC_NOT_VERIFIED",
      metrics: [{ metric: "invocations", statistic: "Sum", unit: "Count", window_start: new Date(Date.now() - 900_000).toISOString(), window_end: now,
        observed_at: now, period_seconds: 300, expected_periods: 3, values: [3], timestamps: [new Date(Date.now() - 300_000).toISOString()],
        coverage: "partial-provider-window", source: "cloudwatch:controlled" }] }],
    assets: { items: assets, edges: [{ edge_ref: "edge:one", source_asset_ref: "asset:agent", target_asset_ref: "asset:gateway", relationship: "calls", source: "source:contract", evidence_refs: [] }],
      type_counts: { agent: 1, gateway: 1 }, source: "source:controlled", counts_scope: "returned-authorized-inventory", truncated: false },
    access: { status: observer ? "not-authorized" : "available", reason: "Current principal grants and configured routes are distinct from live request decisions.",
      identity_layers: observer ? [] : [
        { layer: "console-human", refs: ["idp:controlled"], status: "configured", source: "authority:controlled", reason: "Approved console IdP." },
        { layer: "workload", refs: [], status: "unavailable", source: "authority:controlled", reason: "No workload binding registered." },
      ], grants: observer ? [] : [{ action: "gateway:invoke", application_ref: application, environment, allowed: true, source: "authority:controlled" }],
      routes: observer ? [] : [{ route_ref: "route:one", application_ref: application, environment, source_ref: "entry:web", target_ref: "agent:one", boundary_ref: "gateway:shared", authorization_action: "gateway:invoke", configuration_digest: digest, enforcement_status: "configured", source: "config:exact", evidence_refs: [] }],
      identity: null },
    attention: { items: [{ attention_ref: "attention:one", resource_ref: "runtime:missing", application_ref: application, environment,
      severity: "warning", category: "telemetry", reason: "Runtime telemetry has not been connected.", next_path: "/observability?resource=runtime%3Amissing",
      source: "observation:missing", observed_at: null, expires_at: null }], counts_by_severity: { warning: 1 }, source: "source:controlled" },
    finops: { items: [{ observation_ref: "cost:one", resource_ref: "agent:one", application_ref: application, environment, kind: "priced-usage",
      amount: "0.000435", currency: "USD", window_start: new Date(Date.now() - 3600_000).toISOString(), window_end: now,
      source: "ledger:controlled", observed_at: now, expires_at: future, coverage: "partial", status: "fresh", price_version: "prices:controlled", trace_ref: "trace:exact", release_ref: "release:1" }],
      budgets: [{ budget_ref: "budget:one", application_ref: application, environment, observed_at: null, expires_at: null, scope: "application", period: "month", currency: "USD", limit: "25.00", reserved: null, usage: null,
        supported_actions: [], configured_action: null, status: "configured-only", source: "config:exact", reason: "Runtime enforcement adapter has not been connected." }],
      categories: [
        { kind: "reservation", currency: null, amount: null, status: "unavailable", observation_count: 0, reason: "No ledger balance observed." },
        { kind: "priced-usage", currency: "USD", amount: "0.000435", status: "observed", observation_count: 1, reason: "Priced usage is not an invoice." },
        { kind: "shared-infrastructure", currency: null, amount: null, status: "unavailable", observation_count: 0, reason: "No attributed infrastructure amount." },
        { kind: "billed", currency: null, amount: null, status: "unavailable", observation_count: 0, reason: "No reconciled bill observed." },
      ], source: "ledger:controlled", reason: "Accounting classes are separate; missing evidence is not zero." },
  };
  const head = { schema_version: "aigp.onboarding.v1", ref: "input:exact", scope_ref: application, revision: 1,
    created_at: now, created_by_ref: "actor:controlled", updated_at: now, updated_by_ref: "actor:controlled" };
  const service = { service_ref: "service:gateway", owner: "gateway", display_name: "Approved shared gateway", provider_binding_ref: "binding:gateway",
    configuration_digest: digest, policy_ref: "policy:gateway", provider: "aws", location_ref: "region:controlled" };
  if (options.observedBudgetBalances) {
    const dimensions = [["application", "day"], ["application", "month"], ["agent", "day"], ["agent", "month"]];
    Object.assign(insight.finops, { items: [], categories: [], budgets: dimensions.map(([scope, period]) => ({
      budget_ref: `budget:${scope}:${period}`, application_ref: application, environment, scope, period, currency: "USD",
      limit: "1", reserved: "0", usage: "0.160005", committed_balance: "0.160005", remaining_balance: "0.839995",
      uncertain_liability: "0.160005", priced_usage_estimate: null, ledger_ref: "ledger:controlled",
      evidence_refs: ["reservation:unknown"], counter_ref: `counter:${scope}:${period}`, counter_version: 17,
      window_start: new Date(Date.now() - 3600_000).toISOString(), window_end: future,
      source: "ledger:controlled", status: "observed", observed_at: now, expires_at: future,
      evidence_class: "local-deterministic", billing_class: "application-usage", release_ref: "release:controlled",
      supported_actions: ["reject"], configured_action: "reject", reason: "Controlled immutable owner snapshot.",
    })) });
  }
  await page.route("**/v1/**", async route => {
    const request = route.request(), url = new URL(request.url()), path = decodeURIComponent(url.pathname);
    const body = request.postData() ? request.postDataJSON() : null;
    calls.push({ method: request.method(), path, body, url, key: request.headers()["idempotency-key"] });
    let result: any = [];
    if (path === "/v1/session") result = { subject: "actor:controlled", actions: observer ? ["fleet:read", "releases:read"] : ["*"],
      scope_refs: [authorityApplication, environment, ...(secondWorkspace ? ["application:second", "environment:second"] : [])], action_scope_refs: null, console_roles: [observer ? "observer" : "admin"],
      visible_sections: ["overview", "dashboard", "observability"] };
    else if (path === "/v1/scopes") result = [{ scope_type: "application", safe_ref: authorityApplication, display_name: "Controlled application", security_domain_ref: "security-domain:controlled", environment,
      ...(allocated ? { application_ref: application, environment_ref: environment, organisation_ref: "organisation:controlled" } : {}) },
      ...(secondWorkspace ? [{ scope_type: "application", safe_ref: "application:second", display_name: "Second application", security_domain_ref: "security-domain:controlled", environment: "environment:second" },
        { scope_type: "environment", safe_ref: "environment:second", display_name: "Second environment", security_domain_ref: "security-domain:controlled", environment: "environment:second" }] : []),
      { scope_type: "environment", safe_ref: environment, display_name: "Controlled environment", security_domain_ref: "security-domain:controlled", environment }];
    // The FinOps tab's daily estimate (added after this fixture): no estimate yet, the contract shape.
    else if (path === "/v1/execute/cost-estimate") result = { scope_ref: url.searchParams.get("scope_ref"), periods: [], reason: "Unknown: no estimate yet." };
    else if (path === "/v1/operations/insights") {
      result = structuredClone(insight);
      if (allocated) {
        result.application_ref = authorityApplication;
        result.assets.items.forEach((item: any) => { item.application_ref = canonicalAssetCoordinates ? application : authorityApplication; });
        result.runtime_infrastructure.forEach((item: any) => { item.scope_ref = authorityApplication; });
      }
      if (secondWorkspace && url.searchParams.get("application_ref") === "application:second") {
        if (options.secondInsightsFailure) return route.fulfill({ status: 503, json: { detail: "Controlled second workspace evidence is unavailable." } });
        result.application_ref = "application:second"; result.environment = "environment:second";
        result.assets.items = [{ ...assets[1], asset_ref: "asset:second", label: "Second shared service", application_ref: "application:second", environment: "environment:second", instance: null }];
        result.assets.edges = []; result.assets.type_counts = { gateway: 1 };
        result.access = { status: "unavailable", reason: "No selected control binding.", grants: [], routes: [], identity_layers: [], identity: null };
        result.attention.items = [{ ...insight.attention.items[0], attention_ref: "attention:second",
          resource_ref: "runtime:second", reason: "Second runtime telemetry needs attention.",
          application_ref: "application:second", environment: "environment:second",
          next_path: "/observability?resource=runtime%3Asecond" }];
        result.attention.counts_by_severity = { warning: 1 };
        result.finops.items = []; result.finops.budgets = []; result.finops.categories = [];
        result.runtime_infrastructure = [];
      }
    }
    else if (path === "/v1/operations/resources/resource:registered-gateway") result = { instance, events: [], control_events: [], evidence: [], logs: [], spans: [], telemetry_resource_ref: null,
      log_status: "unavailable", trace_status: "unavailable",
      telemetry_source: "source:controlled", telemetry_observed_at: now, telemetry_reason: "Scoped catalogue record; controlled measured consumer span." };
    else if (path === "/v1/operations/dashboard") result = { observed_at: now, groups: [], fleet: [], health: [], cost_status: "unavailable", model_status: "unavailable", pending_reviews: 0 };
    else if (path.endsWith("/registered-services")) result = { items: [], next_cursor: null };
    else if (path.startsWith("/v1/onboarding/applications/") && path.includes("/environments/")) result = {
      binding: { ...head, ref: "binding:controlled", platform_baseline_ref: "baseline:platform", platform_baseline_version: 1, platform_baseline_digest: digest,
        application_baseline_ref: "baseline:app", application_baseline_digest: digest, service_allocations: [] },
      admission: { ...head, ref: "admission:controlled", state: "quarantined" }, ordinary_traffic_verified: false,
    };
    await route.fulfill({ json: result });
  });
  return { calls, errors };
}

test("Budget balance constraints retain unknown usage and do not multiply one commitment", async ({ page }) => {
  const state = await fixture(page, false, false, false, false, false, { observedBudgetBalances: true });
  await page.goto("/dashboard?dashboard=finops");
  const budgets = page.getByRole("region", { name: "Budget enforcement evidence", exact: true });
  await expect(budgets.getByText("Committed budget: 0.160005 USD", { exact: true })).toHaveCount(4);
  await expect(budgets.getByText("Remaining allowance: 0.839995 USD", { exact: true })).toHaveCount(4);
  await expect(budgets.getByText("Uncertain liability: 0.160005 USD", { exact: true })).toHaveCount(4);
  await expect(budgets.getByText("Priced usage estimate: No amount observed", { exact: true })).toHaveCount(4);
  await expect(page.getByText(/so their balances are not added/)).toBeVisible();
  await expect(page.getByText(/0\.640020/)).toHaveCount(0);
  await budgets.getByRole("button", { name: "Budget source", exact: true }).first().click();
  await expect(budgets.getByText("Counter version 17", { exact: true }).first()).toBeVisible();
  await expect(budgets.getByText("ledger:controlled", { exact: true }).first()).toBeVisible();
  await expect(budgets.getByText(/Evidence: local deterministic/i).first()).toBeVisible();
  await page.screenshot({ path: test.info().outputPath("observed-budget-constraints.png"), fullPage: true });
  const accessibility = await new AxeBuilder({ page }).analyze();
  expect(accessibility.violations.filter(item => ["serious", "critical"].includes(item.impact ?? ""))).toEqual([]);
  expect(await page.evaluate(() => document.documentElement.scrollWidth - document.documentElement.clientWidth)).toBeLessThanOrEqual(1);
  expect(state.calls.every(call => call.method === "GET")).toBe(true);
  expect(state.errors).toEqual([]);
});

test("Assets inspect exact states, filter registered relationships and export only filtered rows", async ({ page }) => {
  const state = await fixture(page);
  await page.goto("/dashboard?dashboard=assets");
  await expect(page.getByRole("button", { name: "Governed assistant", exact: true })).toBeVisible();
  await page.screenshot({ path: test.info().outputPath("enterprise-assets.png"), fullPage: true });
  await page.getByRole("button", { name: "Governed assistant", exact: true }).click();
  await expect(page.getByRole("heading", { name: "Governed assistant", exact: true })).toBeVisible();
  await expect(page.getByText("No attributed risk assessment recorded", { exact: true })).toBeVisible();
  await page.getByRole("button", { name: "Close asset details", exact: true }).click();
  await page.getByRole("tab", { name: "Relationships", exact: true }).click();
  await expect(page.getByRole("list", { name: "Authorized asset relationships" })).toContainText("Shared gateway");
  await page.getByRole("textbox", { name: "Find an asset", exact: true }).fill("Governed assistant");
  await expect(page.getByText("No registered relationships join the filtered assets.", { exact: true })).toBeVisible();
  const downloadPromise = page.waitForEvent("download");
  await page.getByRole("button", { name: "Export filtered inventory", exact: true }).click();
  const download = await downloadPromise, stream = await download.createReadStream();
  const parts = []; for await (const part of stream!) parts.push(part);
  const exported = JSON.parse(Buffer.concat(parts).toString("utf8"));
  expect(exported.assets.map((item: any) => item.asset_ref)).toEqual(["asset:agent"]);
  expect(exported.edges).toEqual([]);
  for (const call of state.calls.filter(item => item.path === "/v1/operations/insights")) {
    expect(call.url.searchParams.get("application_ref")).toBe(application); expect(call.url.searchParams.get("environment")).toBe(environment);
  }
  const accessibility = await new AxeBuilder({ page }).include("main").analyze();
  expect(accessibility.violations.filter(item => ["critical", "serious"].includes(item.impact ?? ""))).toEqual([]);
  expect(await page.evaluate(() => document.documentElement.scrollWidth - document.documentElement.clientWidth)).toBeLessThanOrEqual(1);
  expect(state.errors).toEqual([]);
});
