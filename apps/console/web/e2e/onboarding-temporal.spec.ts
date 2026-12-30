import { parityCapture } from "./parity-capture";
parityCapture();
/** Controlled browser fixtures only. These do not establish AWS/provider-live evidence. */
import { expect, test, type Page } from "@playwright/test";
import AxeBuilder from "@axe-core/playwright";
// These specs exercise pages that still read one scope, so they start in the search's single use case mode.
test.beforeEach(async ({ page }) => { await page.addInitScript(() => sessionStorage.setItem("aigp.console.search", JSON.stringify({ mode: "use-case" }))); });

const app = "application:controlled", env = "environment:controlled", org = "organisation:controlled";
const digest = "sha256:" + "a".repeat(64);
const prefix = `/v1/onboarding/applications/${encodeURIComponent(app)}/environments/${encodeURIComponent(env)}`;
type Role = "allocator" | "builder" | "operator" | "observer";
type Call = { path: string; method: string; body: any; key?: string; url: URL };

async function choose(page: Page, label: string, option: string) {
  await page.getByRole("button", { name: new RegExp(`^${label}(?: |$)`) }).click();
  const escaped = option.replace(/[.*+?^${}()|[\]\\]/g, "\\$&");
  const selected = page.getByRole("option", { name: new RegExp(`^${escaped}(?:\\s|$)`) });
  await expect(selected).toBeVisible();
  const popup = page.locator('[data-open="true"]').filter({ has: selected });
  if (await popup.count()) await expect.poll(() => popup.evaluate(element => element.getAnimations({ subtree: true })
    .filter(animation => animation.pending || animation.playState === "running").length)).toBe(0);
  await selected.click();
}

async function fixture(page: Page, role: Role, { fullReads = false, noScopes = false, noServices = false, allocatedScope = false, temporalEnvironmentGrant = true, secondWorkspace = false } = {}) {
  const now = new Date().toISOString();
  const future = new Date(Date.now() + 300_000).toISOString();
  const stale = new Date(Date.now() - 60_000).toISOString();
  const head = (ref: string, revision = 1) => ({
    schema_version: "aigp.onboarding.v1", ref, scope_ref: allocatedScope ? "onboarding-scope:controlled" : app, revision,
    created_at: now, updated_at: now, created_by_ref: "principal:controlled", updated_by_ref: "principal:controlled",
  });
  const observed = (value: any, availability = "available", expires = future) => ({
    value, observation: { availability, source_ref: "source:controlled", observed_at: now, expires_at: expires,
      reason_code: availability === "available" ? null : "SOURCE_NOT_CONNECTED", verification_ref: null },
  });
  const actions = role === "allocator" ? ["onboarding:allocate"] : role === "builder"
    ? ["onboarding:read", "onboarding:draft", "onboarding:validate", "onboarding:plan", "contracts:read"]
    : role === "operator" ? ["onboarding:read"]
    : ["onboarding:read", "temporal:read", "temporal:execution:read",
      ...(fullReads ? ["temporal:history:read", "temporal:metadata:query", "evidence:query"] : [])];
  const authorityScope = allocatedScope ? "onboarding-scope:controlled" : app;
  const grantedScopes = allocatedScope ? [authorityScope] : [app, env, ...(secondWorkspace ? ["application:second-controlled"] : [])];
  const scopes = role === "allocator" || noScopes ? [] : allocatedScope ? [
    { scope_type: "application", safe_ref: authorityScope, display_name: "Controlled allocated application",
      security_domain_ref: "security-domain:controlled", environment: env, application_ref: app, environment_ref: env },
  ] : [
    { scope_type: "application", safe_ref: app, display_name: "Controlled application", security_domain_ref: "security-domain:controlled", environment: env },
    ...(secondWorkspace ? [{ scope_type: "application", safe_ref: "application:second-controlled", display_name: "Second controlled application", security_domain_ref: "security-domain:controlled", environment: env }] : []),
    { scope_type: "environment", safe_ref: env, display_name: "Controlled environment", security_domain_ref: "security-domain:controlled", environment: env },
  ];
  const calls: Call[] = [], unknown: string[] = [], errors: string[] = [], keyWarnings: string[] = [];
  page.on("pageerror", error => errors.push(error.message));
  page.on("console", message => { if (message.type() === "error" && message.text().includes('Each child in a list')) keyWarnings.push(message.text()); });
  const execution: any = {
    execution_binding_ref: "execution:controlled", workflow_id: "workflow:controlled", run_id: "run:exact-controlled",
    workflow_type: "ControlledWorkflow", native_status: observed("running"), domain_state: observed(null, "not_connected"),
    snapshot_ref: "snapshot:controlled", snapshot_digest: digest,
    release: { release_ref: "release:controlled", sdk_release_ref: "release:aigp@0.3.0", build_id: "build:controlled" },
    verification_refs: ["verification:exact-run"],
  };
  const service: any = {
    service_binding_ref: "temporal-service:controlled", owner_ref: "owner:platform", ownership: "shared",
    provider_label: "Controlled Temporal", location_label: "Controlled location",
    connection: observed(null, "not_connected"), observed_versions: observed({ server: "controlled-version" }, "available", stale),
    namespaces: [{ namespace_binding_ref: "namespace:controlled", namespace_name: "controlled-app",
      aggregate_scope: "shared_namespace", queue_binding_refs: ["queue:controlled"], observation: observed(null).observation }],
  };
  await page.route("**/v1/**", async route => {
    const request = route.request(), url = new URL(request.url()), path = decodeURIComponent(url.pathname);
    const body = request.postData() ? request.postDataJSON() : null;
    calls.push({ path, method: request.method(), body, key: request.headers()["idempotency-key"], url });
    let result: any;
    if (path === "/v1/session") result = {
      subject: `principal:controlled:${role}`, actions, scope_refs: role === "allocator" ? [org] : grantedScopes,
      action_scope_refs: Object.fromEntries(actions.map(action => [action, role === "allocator" ? [org]
        : allocatedScope && action.startsWith("temporal:") && temporalEnvironmentGrant ? [authorityScope, env] : grantedScopes])),
      console_roles: [role === "allocator" ? "admin" : role], visible_sections: ["overview", "onboarding", "temporal"],
    };
    else if (path === "/v1/scopes") result = scopes;
    else if (path === "/v1/onboarding/allocation-policies") result = { items: [{
      policy_ref: "policy:controlled", organisation_ref: org, environment: env,
      security_domain_ref: "security-domain:controlled", permitted_owner_refs: ["owner:controlled"],
      permitted_repository_refs: ["repository:controlled"], permitted_data_classification_refs: ["classification:synthetic"],
      platform_baseline_ref: "baseline:controlled", platform_baseline_version: 1,
      platform_baseline_digest: digest, source_policy_ref: "source-policy:controlled",
    }], next_cursor: null };
    else if (path === "/v1/onboarding/applications" && request.method() === "POST") result = {
      ...head("application:new-controlled"), application_ref: "application:new-controlled",
      ...body.payload, registration_state: "allocated",
    };
    else if (path === decodeURIComponent(prefix)) result = {
      binding: { ...head("binding:controlled"), application_ref: app, environment: env, desired_generation: 2,
        platform_baseline_ref: "baseline:platform", platform_baseline_version: 1, platform_baseline_digest: digest,
        application_baseline_ref: "baseline:application", application_baseline_digest: digest, service_allocations: [] },
      admission: { ...head("admission:controlled"), state: "quarantined" }, evidence_class: "configured",
      ordinary_traffic_verified: false, conditions: [],
    };
    else if (path === `/v1/onboarding/applications/application:second-controlled/environments/${env}`) result = {
      binding: { ...head("binding:second-controlled"), application_ref: "application:second-controlled", environment: env,
        platform_baseline_ref: "baseline:second-platform", platform_baseline_version: 1, platform_baseline_digest: digest,
        application_baseline_ref: "baseline:second-application", application_baseline_digest: digest, service_allocations: [] },
      admission: { ...head("admission:second-controlled"), state: "quarantined" }, evidence_class: "configured",
      ordinary_traffic_verified: false, conditions: [],
    };
    else if (path === "/v1/assistant/proposals") result = {
      proposal_ref: "proposal:controlled", section: body.section, application_ref: body.application_ref,
      source: "guided", model_ref: null, summary: "Controlled scoped guidance only.", recommendations: ["Inspect current evidence."],
      proposed_configuration: {}, configuration_format: "json", applies_automatically: false, can_apply: false,
      required_action: null, context_digest: digest, observed_at: now, limitation: "Controlled fixture; no provider live outcome.",
    };
    else if (path === "/v1/execute/onboarding") result = [];  // Execute > Onboarding entries above the admission view
    else if (path === "/v1/execute/native/onboarding") result = [];  // native approvals allowed to deploy
    else if (path === "/v1/operations/temporal/services") result = noServices ? [] : [service];
    else if (path.endsWith("/namespaces/namespace:controlled/queues")) result = [{
      queue_binding_ref: "queue:controlled", namespace_binding_ref: "namespace:controlled", queue_name: "controlled-queue",
      task_type: "workflow", backlog_count: observed(null, "not_connected"), oldest_age_seconds: observed(null, "not_connected"),
      arrival_per_second: observed(null, "not_connected"), dispatch_per_second: observed(null, "not_connected"),
      growth_per_second: observed(null, "not_connected"), coverage: "partial", pollers: [],
    }];
    else if (path === "/v1/operations/temporal/workers") result = [{
      worker_version_ref: "worker-version:controlled", compute_binding_ref: "compute:controlled",
      intended: { build_id: "build:intended" }, observed: observed({ build_id: "build:obsolete" }, "available", stale),
      routing: observed(null, "not_connected"), task_state: observed("running"),
      usable: observed(null, "not_connected"),
    }];
    else if (path === "/v1/operations/temporal/executions") result = {
      items: [{ ...execution, workflow_id: url.searchParams.has("cursor") ? "workflow:page-two" : execution.workflow_id }],
      next_cursor: url.searchParams.has("cursor") ? null : "cursor:controlled-run-page", has_more: !url.searchParams.has("cursor"), coverage: "partial",
    };
    else if (path.endsWith("/executions/execution:controlled/history")) result = {
      items: [{ event_id: url.searchParams.has("cursor") ? 2 : 1, event_type: "WORKFLOW_EXECUTION_STARTED",
        event_time: now, safe_outcome_code: null, evidence_refs: [], redacted: true }],
      next_cursor: url.searchParams.has("cursor") ? null : "cursor:controlled-history-page",
      has_more: !url.searchParams.has("cursor"), coverage: "redacted",
    };
    else if (path.endsWith("/executions/execution:controlled/metadata")) result = { domain_state: observed("Controlled safe metadata") };
    else if (path.endsWith("/executions/execution:controlled/links")) result = [
      { kind: "traces", availability: "not_connected", url: null, reason_code: "SOURCE_NOT_CONNECTED" },
    ];
    else if (path.endsWith("/executions/execution:controlled")) result = execution;
    else {
      unknown.push(`${request.method()} ${path}`);
      return route.fulfill({ status: 404, json: { detail: "Controlled fixture endpoint is unavailable." } });
    }
    return route.fulfill({ json: result });
  });
  return { calls, unknown, errors, keyWarnings };
}

test("Scoped assistant on onboarding remains advisory and sends the current canonical context", async ({ page }) => {
  const state = await fixture(page, "builder");
  await page.goto("/onboarding");
  await page.getByRole("button", { name: "Console assistant", exact: true }).click();
  await page.getByRole("textbox", { name: "What would you like to set up?", exact: true }).fill("Explain missing configuration and evidence.");
  await page.getByRole("button", { name: "Ask assistant", exact: true }).click();
  await expect(page.getByText("Controlled scoped guidance only.", { exact: true })).toBeVisible();
  expect(state.calls.find(call => call.path === "/v1/assistant/proposals")!.body).toMatchObject({
    section: "onboarding", application_ref: app, environment: env, message: "Explain missing configuration and evidence.",
  });
  await expect(page.getByRole("button", { name: /^Review in/ })).toHaveCount(0);
  expect(state.calls.filter(call => call.method !== "GET").map(call => call.path)).toEqual(["/v1/assistant/proposals"]);
  expect(state.unknown).toEqual([]); expect(state.errors).toEqual([]);
});
