import { parityCapture } from "./parity-capture";
parityCapture();
// Control and Build editors e2e (mocked API): reference fields, list widgets and the JSON view stay in step.
import { expect, test, type Page } from "@playwright/test";
import AxeBuilder from "@axe-core/playwright";
import seed from "./seed.json" with { type: "json" };
// These specs exercise pages that still read one scope, so they start in the search's single use case mode.
test.beforeEach(async ({ page }) => { await page.addInitScript(() => sessionStorage.setItem("aigp.console.search", JSON.stringify({ mode: "use-case" }))); });

type Role = "admin" | "builder" | "operator" | "observer";
const application = "application:reference", environment = "environment:reference";
const digest = "sha256:" + "a".repeat(64);

async function enterpriseFixture(page: Page, role: Role = "admin") {
  const now = new Date().toISOString();
  const profile = structuredClone(seed.control_profiles[0]);
  const { schema_version: _schema, profile_id: _id, version: _version, scope_ref: _scope, parent_profile_refs: _parents, ...controls } = profile;
  const session = {
    subject: `operator:${role}`,
    actions: role === "admin"
      ? ["control:read", "control:draft", "control:simulate", "control:activate", "governance:read", "governance:manage", "retention:manage", "enterprise:admin", "fleet:read", "releases:read", "evidence:query"]
      : role === "builder"
      ? ["control:read", "governance:read", "build:read", "build:edit", "build:test", "build:submit-ci", "build:nominate", "releases:read"]
      : role === "operator"
      ? ["execute:read", "execute:prepare", "execute:approve", "execute:promote", "fleet:read", "releases:read", "evidence:query"]
      : ["fleet:read", "releases:read", "evidence:query"],
    scope_refs: [application, environment], action_scope_refs: null,
    // 17d4a089 (owner decision 12 Dec) dropped the observer persona; the read-only fleet view is the Execute persona's.
    console_roles: [role === "observer" ? "operator" : role], visible_sections: role === "admin"
      ? ["overview", "control", "fleet", "releases"]
      : role === "builder" ? ["overview", "build", "releases"]
      : role === "operator" ? ["overview", "execute", "fleet", "releases"]
      : ["overview", "fleet", "releases"],
  };
  const candidates = Array.from({ length: 5 }, (_, index) => ({
    candidate_ref: `candidate:enterprise-${index}`, release_id: `release:enterprise-${index}`,
    system_ref: "system:reference", system_digest: digest,
    control_profile_ref: "control:reference@1", control_profile_digest: digest,
    source_revision: `commit:source-${index}`, signature_ref: "signature:enterprise",
    state: "certified", evidence_refs: [], created_at: now, governance_digest: digest,
  }));
  const governance = {
    application_ref: application, version: 0, controls, digest,
    active_control_profile_ref: "control:reference@1", active_control_profile_digest: digest,
    updated_at: now, updated_by_ref: "operator:administrator",
    enforcement: "binding-and-deployment-gates",
  };
  const state = {
    calls: [] as { method: string; path: string; body: any; key?: string }[],
    session, governance, candidates, systems: structuredClone(seed.systems),
    nominations: [] as any[], scopes: [...structuredClone(seed.scopes), structuredClone(seed.scopes[0])],
    fleet: [{
      deployment_ref: "review:enterprise-production", review_ref: "review:enterprise-production",
      candidate_ref: candidates[0].candidate_ref, release_id: candidates[0].release_id,
      system_ref: "system:reference", application_ref: application, environment, target_ref: "target:reference",
      provider: "adopter-provider", agent_refs: ["agent:digest"], source_revision: candidates[0].source_revision,
      system_digest: digest, control_profile_ref: "control:reference@1", control_profile_digest: digest,
      deployed_by_ref: "operator:production", verified_at: now, evidence_refs: ["evidence:production"],
      runtime_status: "unknown", telemetry_status: "unknown", health_status: "unknown",
      runtime_agent_refs: [], runtime_evidence_refs: [], runtime_observation_ref: null,
      runtime_owner_ref: null, runtime_location_ref: null, runtime_source: null,
      runtime_observed_at: null, runtime_expires_at: null, delivery_setup_snapshot: null, setup_snapshot: null,
      deployment_status: "current", health_observed_at: null, freshness_seconds: null,
      lineage_refs: [candidates[0].candidate_ref, "review:enterprise-production", "job:production", "journey:production"],
    }],
  };
  const setup = {
    version: 1, system_ref: "system:reference", application_ref: application,
    use_case: "Reference digest", owner_ref: "owner:reference", runtime_ref: "runtime:python@1",
    sdk_ref: "sdk:aigp@0.2.1", orchestration_ref: "orchestration:deterministic@1", identity_ref: "identity:worker@1",
    budget_profile_ref: null, required_gate_refs: ["gate:contracts@1"], evaluation_profile_refs: ["evaluation:reference@1"],
    digest, updated_at: now, updated_by_ref: "actor:builder",
  };
  let setupView = { setup, choices: {
    runtime_refs: ["runtime:python@1"], sdk_refs: ["sdk:aigp@0.2.1"], orchestration_refs: ["orchestration:deterministic@1"],
    identity_refs: ["identity:worker@1"], budget_profile_refs: [], gate_refs: ["gate:contracts@1", "gate:security@1"],
    evaluation_profile_refs: ["evaluation:reference@1", "evaluation:quality@1"],
  }, selected_system_digest: digest, inherited_controls: state.governance, mandatory_gate_refs: ["gate:contracts@1"],
    mandatory_evaluation_profile_refs: ["evaluation:reference@1"], configuration_status: "registered" };
  await page.route("**/v1/**", async route => {
    const request = route.request(), path = new URL(request.url()).pathname, method = request.method();
    const body = request.postData() ? request.postDataJSON() : null;
    state.calls.push({ method, path, body, key: request.headers()["idempotency-key"] });
    let result: any;
    if (path === "/v1/session") result = state.session;
    else if (path === "/v1/scopes") result = state.scopes;
    else if (path.startsWith("/v1/build/systems/") && path.endsWith("/setup")) {
      if (method === "PUT") {
        if (body.expected_version !== setupView.setup.version) return route.fulfill({ status: 409, json: { detail: "Delivery setup changed. Reload before applying." } });
        const { expected_version: _expected, ...values } = body;
        setupView = { ...setupView, setup: { ...setupView.setup, ...values, version: setupView.setup.version + 1 } };
      }
      result = setupView;
    }
    else if (path === "/v1/enterprise/governance") {
      if (method === "PUT") {
        if (body.expected_version !== state.governance.version)
          return route.fulfill({ status: 409, json: { detail: "Enterprise controls changed. Reload before saving." } });
        state.governance = { ...state.governance, controls: body.controls, version: state.governance.version + 1 };
      }
      result = state.governance;
    } else if (path === "/v1/control/profiles") result = [profile];
    else if (path === "/v1/control/activation") result = seed.control_activations[0];
    else if (path === "/v1/control/configurations") result = { application_ref: application, entries: [],
      governance_digest: digest, configuration_digest: null, identity: { provider_kind: "development", groups: [], client_ids: [], directory_status: "not-configured" } };
    else if (path === "/v1/build/systems") {
      if (method === "POST") state.systems = [body];
      result = method === "POST" ? body : state.systems;
    } else if (path === "/v1/build/targets" || path === "/v1/execute/targets") result = seed.targets;
    else if (path === "/v1/build/candidates" || path === "/v1/execute/candidates") result = state.candidates;
    else if (path === "/v1/build/nominations") {
      if (method === "POST") {
        result = {
          nomination_ref: "nomination:enterprise", ...body, application_ref: application, environment,
          nominated_by_ref: session.subject, nominated_at: now, governance_digest: digest, state: "nominated",
        };
        state.nominations.push(result);
      } else result = state.nominations;
    } else if (path === "/v1/execute/nominations") result = state.nominations;
    else if (path === "/v1/execute/fleet" || path === "/v1/releases/agents") result = state.fleet;
    else if (path === "/v1/operations/dashboard") result = { observed_at: now, groups: [], fleet: state.fleet, health: [], cost_status: "unavailable", model_status: "unavailable", pending_reviews: 0 };
    else if (path === "/v1/releases") result = [{
      version: "0.2.1", distributions: ["aigp-runtime", "aigp-delivery", "aigp-testing"],
      source_revision: "commit:sdk-release", signature_ref: "signature:sdk-release", registry: "registry:enterprise", evidence_refs: [],
    }];
    else if (["/v1/jobs", "/v1/execute/health", "/v1/execute/promotions", "/v1/execute/deployment-reviews", "/v1/execute/evidence"].includes(path)) result = [];
    else if (path === "/v1/enterprise/retention") result = { preview_digest: digest, keep_per_column: 2, items: [], archived_refs: [] };
    else if (path.endsWith("/validate")) result = { valid: true, findings: [] };
    else return route.fulfill({ status: 404, json: { detail: `Unknown enterprise test endpoint: ${method} ${path}` } });
    return route.fulfill({ json: result });
  });
  return Object.assign(state, { setupView: () => setupView });
}

test("Release tabs distinguish platform packages from verified agent releases", async ({ page }) => {
  await enterpriseFixture(page, "observer");
  await page.goto("/releases");
  await expect(page.getByRole("heading", { name: "AIGP 0.2.1", exact: true })).toBeVisible();
  await page.getByRole("tab", { name: "Deployed agents", exact: true }).click();
  await expect(page.getByText("release:enterprise-0", { exact: true })).toBeVisible();
  // Source revisions sit behind Show hash (owner rule, W5c): open them before reading the value.
  await page.getByRole("button", { name: "Show hash for Source revision", exact: true }).first().click();
  await expect(page.getByText("commit:source-0", { exact: true }).first()).toBeVisible();
  await expect(page.getByText("release:enterprise-4", { exact: true })).toHaveCount(0);
});

test("Fleet shows verified lineage while absent telemetry remains unknown", async ({ page }) => {
  await enterpriseFixture(page, "observer");
  await page.goto("/fleet");
  await expect(page).toHaveURL(/dashboard\?dashboard=fleet/);
  await page.getByRole("button", { name: "Registered deployment inventory", exact: true }).click();
  await expect(page.getByText("operator:production", { exact: true })).toBeVisible();
  // Source revisions sit behind Show hash (owner rule, W5c): open them before reading the value.
  await page.getByRole("button", { name: "Show hash for Source revision", exact: true }).first().click();
  await expect(page.getByText("commit:source-0", { exact: true }).first()).toBeVisible();
  await expect(page.getByText(/unknown/i).first()).toBeVisible();
  await expect(page.getByText("healthy", { exact: true })).toHaveCount(0);
  const results = await new AxeBuilder({ page }).analyze();
  expect(results.violations.filter(item => ["serious", "critical"].includes(item.impact ?? ""))).toEqual([]);
  test.info().annotations.push({ type: "enterprise-a11y", description: `fleet:${results.violations.length}` });
});
