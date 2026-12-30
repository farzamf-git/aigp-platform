import { parityCapture } from "./parity-capture";
parityCapture();
import { expect, test, type Page } from "@playwright/test";
import AxeBuilder from "@axe-core/playwright";
import seed from "./seed.json" with { type: "json" };

// Controlled application/environment projections; no provider activity is asserted.
async function portfolioFixture(page: Page, role: "observer" | "builder" | "mixed" | "allocated" | "mixed-reader" | "administrator" = "observer") {
  const sample = "application:sample", other = "application:other";
  const prod = "environment:prod", dev = "environment:dev";
  // An application scope is its own canonical application; its environment is its parent scope.
  const scope = (safe_ref: string, environment_ref: string, display_name: string, security_domain_ref = "domain:one") => ({
    safe_ref, display_name, security_domain_ref, scope_type: "application", environment: environment_ref, parent_ref: environment_ref,
  });
  const scopes = [
    ...[prod, dev].map(safe_ref => ({
      safe_ref, display_name: safe_ref === prod ? "Production" : "Development", environment: safe_ref,
      scope_type: "environment", parent_ref: null, security_domain_ref: "domain:one",
    })),
    scope("workspace:sample-prod", prod, "Sample service"),
    scope("workspace:sample-dev", dev, "Sample dev service"),
    scope("workspace:other-prod", prod, "Other service"),
  ];
  const now = new Date().toISOString(), future = new Date(Date.now() + 300_000).toISOString();
  const deployment = (application_ref: string, environment: string, id: string, running = false) => ({
    deployment_ref: `deployment:${id}`, review_ref: `review:${id}`, candidate_ref: `candidate:${id}`,
    application_ref, environment, system_ref: `system:${id}`, release_id: `release:${id}`,
    target_ref: `target:${id}`, provider: "aws", agent_refs: [], source_revision: `source:${id}`,
    system_digest: "sha256:" + "a".repeat(64), control_profile_ref: "control:sample@1",
    control_profile_digest: "sha256:" + "b".repeat(64), deployed_by_ref: "actor:operator",
    verified_at: now, evidence_refs: [`evidence:${id}`], deployment_status: "current",
    runtime_status: running ? "running" : "unknown", telemetry_status: running ? "fresh" : "unknown",
    health_status: running ? "healthy" : "unknown", health_observed_at: running ? now : null,
    freshness_seconds: null, lineage_refs: [`lineage:${id}`], runtime_agent_refs: [],
    runtime_evidence_refs: running ? [`evidence:runtime-${id}`] : [], runtime_location_ref: running ? "location:controlled" : null,
    runtime_observation_ref: running ? `observation:${id}` : null, runtime_observed_at: running ? now : null,
    runtime_expires_at: running ? future : null, runtime_owner_ref: running ? "team:operations" : null,
    runtime_source: running ? "inventory:controlled" : null, setup_snapshot: null,
    delivery_setup_snapshot: {
      application_ref, system_ref: `system:${id}`, use_case: id.startsWith("sample") ? "Sample workload" : "Other workload",
      owner_ref: "team:sample", sdk_ref: "sdk:0.3.0", runtime_ref: "runtime:python", orchestration_ref: "orchestration:temporal",
      identity_ref: "identity:sample", budget_profile_ref: "budget:sample", evaluation_profile_refs: [],
      required_gate_refs: [], version: "1", updated_at: now, updated_by_ref: "actor:builder",
      digest: "sha256:" + "c".repeat(64),
    },
  });
  const fleet = [
    deployment("workspace:sample-prod", prod, "sample-prod", true), deployment("workspace:sample-dev", dev, "sample-dev"),
    deployment("workspace:other-prod", prod, "other-prod"),
    deployment("application:outside", prod, "foreign-payload", true),
  ];
  const operationalScopes = [sample, other, prod, dev, "workspace:sample-prod", "workspace:sample-dev", "workspace:other-prod"];
  const state = {
    calls: [] as { method: string; path: string; search: string; body: unknown }[],
    actions: role === "administrator" ? ["*"] : role === "builder" ? ["build:read"] : role === "mixed" ? ["fleet:read", "execute:read"]
      : role === "mixed-reader" ? ["build:read", "fleet:read"] : ["fleet:read"],
    grants: role === "administrator" ? { "*": operationalScopes } : role === "builder" ? { "build:read": operationalScopes }
      : role === "mixed" ? { "fleet:read": ["workspace:sample-prod"], "execute:read": [prod] }
      : role === "allocated" ? { "fleet:read": ["workspace:sample-prod", prod] }
      : role === "mixed-reader" ? { "build:read": [sample, "workspace:sample-prod", "workspace:sample-dev"], "fleet:read": [other, prod, "workspace:other-prod"] }
      : { "fleet:read": operationalScopes },
    fleet, scopes, inventoryPayload: undefined as unknown, workspaceFleet: {} as Record<string, unknown>,
  };
  await page.addInitScript(() => sessionStorage.setItem("aigp.console.scope", "workspace:sample-prod"));
  await page.route("**/v1/**", async route => {
    const request = route.request(), url = new URL(request.url()), path = url.pathname;
    state.calls.push({ method: request.method(), path, search: url.search, body: request.postData() ? request.postDataJSON() : null });
    let data: unknown;
    if (path === "/v1/session") data = {
      subject: "actor:portfolio-reader", actions: state.actions, action_scope_refs: state.grants,
      scope_refs: operationalScopes, console_roles: role === "administrator" ? ["administrator"] : role === "builder" ? ["builder"] : ["observer"],
      visible_sections: role === "builder" ? ["overview", "build", "releases"] : ["overview", "fleet"],
    };
    else if (path === "/v1/scopes") data = state.scopes;
    else if (path === "/v1/execute/fleet") data = state.inventoryPayload === undefined ? state.fleet : state.inventoryPayload;
    else if (path === "/v1/build/systems") data = seed.systems;
    else if (path === "/v1/enterprise/governance") data = {
      application_ref: url.searchParams.get("application_ref"), version: 1, controls: seed.control_profiles[0],
      digest: "sha256:" + "b".repeat(64), active_control_profile_ref: null, active_control_profile_digest: null,
      updated_at: now, updated_by_ref: "actor:controlled", enforcement: "binding-and-deployment-gates",
    };
    else if (path === "/v1/control/profiles") data = [];
    else if (path === "/v1/control/configurations") data = {
      application_ref: url.searchParams.get("application_ref"), entries: [], governance_digest: "sha256:" + "b".repeat(64),
      configuration_digest: null, identity: { provider_kind: "development", groups: [], client_ids: [], directory_status: "not-configured" },
    };
    else if (path === "/v1/operations/dashboard" || path === "/v1/operations/insights") {
      const descriptor = state.scopes.find(item => item.scope_type === "application"
        && item.safe_ref === url.searchParams.get("application_ref")
        && item.parent_ref === url.searchParams.get("environment"));
      if (!descriptor) return route.fulfill({ status: 403, json: { detail: "No exact workspace is assigned." } });
      data = path.endsWith("/dashboard")
        ? { observed_at: now, groups: [], fleet: state.inventoryPayload === undefined
          ? state.workspaceFleet[descriptor.safe_ref] ?? state.fleet.filter(row => row.application_ref === descriptor.safe_ref && row.environment === descriptor.parent_ref)
          : state.inventoryPayload, health: [], cost_status: "unavailable", model_status: "unavailable", pending_reviews: 0 }
        : { schema_version: "aigp.enterprise-insights.v1", observed_at: now, application_ref: descriptor.safe_ref,
          environment: descriptor.parent_ref, runtime_infrastructure: [],
          assets: { items: [], edges: [], type_counts: {}, source: "inventory:controlled", counts_scope: "returned-authorized-inventory", truncated: false },
          access: { status: "not-authorized", reason: "This fixture does not include configured controls.",
            identity_layers: [], grants: [], routes: [], identity: null },
          attention: { items: [], counts_by_severity: {}, source: "inventory:controlled" },
          finops: { items: [], budgets: [], categories: [], source: "ledger:controlled",
            reason: "No financial observations are supplied by this fixture." } };
    }
    else data = [];
    await route.fulfill({ json: data });
  });
  return state;
}

test("Use cases preserve application/environment ownership, gradual detail and explicit workspace selection", async ({ page }, testInfo) => {
  const state = await portfolioFixture(page);
  await page.goto("/dashboard?marker=preserved");
  await expect(page.getByRole("navigation", { name: "Dashboards" }).getByRole("link", { name: "Overview", exact: true })).toHaveAttribute("aria-current", "page");
  await expect(page.getByRole("complementary", { name: "Use-case details" })).toHaveCount(0);
  await page.getByRole("navigation", { name: "Dashboards" }).getByRole("link", { name: "Usage", exact: true }).click();
  await page.getByText("Expand all").first().click();
  const catalog = page.getByRole("region", { name: "Assigned use cases" });
  await expect(catalog.getByRole("heading", { name: "Sample service", exact: true })).toBeVisible();
  await expect(catalog.getByRole("heading", { name: "Other service", exact: true })).toBeVisible();
  await expect(catalog.getByText("1 observed running", { exact: true })).toBeVisible();
  await expect(page.getByText(/foreign-payload/)).toHaveCount(0);
  await expect(page.getByRole("complementary", { name: "Use-case details" })).toHaveCount(0);
  await page.getByRole("button", { name: "Inspect Sample dev service in Development", exact: true }).click();
  const inspector = page.getByRole("complementary", { name: "Use-case details" });
  await expect(inspector).toContainText("workspace:sample-dev");
  await expect(inspector).toContainText("release:sample-dev");
  await expect(inspector).toContainText("No runtime observation");
  await expect(inspector).toContainText("team:sample");
  await expect(inspector).toContainText("No runtime owner observed");
  await expect(inspector).toContainText("actor:operator");
  await expect(inspector).toContainText("sdk:0.3.0");
  expect(state.calls.some(call => call.path === "/v1/execute/fleet")).toBe(false);
  const reads = state.calls.filter(call => call.path === "/v1/operations/dashboard");
  expect(reads.length).toBeGreaterThan(0);
  expect(reads.every(call => {
    const query = new URLSearchParams(call.search);
    // An application scope's environment is its parent scope (see the fixture).
    return state.scopes.some(scope => scope.scope_type === "application" && scope.safe_ref === query.get("application_ref")
      && scope.parent_ref === query.get("environment"));
  })).toBe(true);
  expect(await page.evaluate(() => sessionStorage.getItem("aigp.console.scope"))).toBe("workspace:sample-prod");
  await inspector.getByRole("button", { name: "Deployment lineage deployment:sample-dev", exact: true }).click();
  await expect(inspector).toContainText("source:sample-dev");
  await inspector.getByRole("button", { name: "Close use-case details", exact: true }).focus();
  await expect(inspector.getByRole("button", { name: "Close use-case details", exact: true })).toBeFocused();
  await page.screenshot({ path: testInfo.outputPath("use-case-details.png"), fullPage: true });
  expect(await page.evaluate(() => document.documentElement.scrollWidth - document.documentElement.clientWidth)).toBeLessThanOrEqual(1);
  const scan = await new AxeBuilder({ page }).include("main").withTags(["wcag2a", "wcag2aa"]).analyze();
  expect(scan.violations.filter(item => ["critical", "serious"].includes(item.impact ?? ""))).toEqual([]);
  await inspector.getByRole("button", { name: "Select workspace", exact: true }).click();
  await expect.poll(() => page.evaluate(() => sessionStorage.getItem("aigp.console.scope"))).toBe("workspace:sample-dev");
  await expect(page.getByRole("complementary", { name: "Use-case details" })).toHaveCount(0);
  await expect(page.getByRole("navigation", { name: "Dashboards" }).getByRole("link", { name: "Usage", exact: true })).toHaveAttribute("aria-current", "page");
  expect(new URL(page.url()).searchParams.get("marker")).toBe("preserved");
  await page.getByRole("button", { name: "Inspect Sample dev service in Development", exact: true }).click();
  await inspector.getByRole("button", { name: "Select workspace", exact: true }).click();
  await expect(inspector).toHaveCount(0);
  expect(await page.evaluate(() => sessionStorage.getItem("aigp.console.scope"))).toBe("workspace:sample-dev");
  expect(state.calls.filter(call => call.path === "/v1/execute/fleet").every(call => call.method === "GET" && call.body === null)).toBe(true);
  expect(state.calls.some(call => call.method !== "GET")).toBe(false);
});
