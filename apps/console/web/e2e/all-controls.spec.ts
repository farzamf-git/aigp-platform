import { parityCapture } from "./parity-capture";
parityCapture();
import { expect, test, type Page, type Route } from "@playwright/test";
import AxeBuilder from "@axe-core/playwright";
import seed from "./seed.json" with { type: "json" };

// These deterministic browser fixtures exercise states that are unsafe or
// unavailable to manufacture in a shared live environment. Hosted journeys
// separately prove real authentication, persistence, CI and infrastructure.
// These specs exercise pages that still read one scope, so they start in the search's single use case mode.
test.beforeEach(async ({ page }) => { await page.addInitScript(() => sessionStorage.setItem("aigp.console.search", JSON.stringify({ mode: "use-case" }))); });
const application = "application:reference", environment = "environment:reference";
// Build > Use case lists use-case scopes (application scopes with no environment, as Build > New use case makes them).
const useCaseScope = { scope_type: "application", safe_ref: "application:simple-rag", display_name: "Simple RAG use case", parent_ref: null,
  security_domain_ref: "security-domain:local", environment: null };
const withUseCase = () => [...structuredClone(seed.scopes), useCaseScope];
const digest = "sha256:" + "a".repeat(64);
function check(...ids: string[]) {
  for (const id of ids) test.info().annotations.push({ type: "ui-check", description: id });
}
async function openProfileBindings(page: Page) {
  const trigger = page.getByRole("button", { name: "Profile bindings and activation", exact: true });
  await expect(trigger).toBeVisible();
  if (await trigger.getAttribute("aria-expanded") !== "true") await trigger.click();
  await expect(trigger).toHaveAttribute("aria-expanded", "true");
}
async function choose(page: Page, name: string, option: string) {
  const trigger = page.getByRole("button", { name: new RegExp(`^${name}`) });
  await trigger.click();
  const item = page.getByRole("option", { name: new RegExp(option) });
  await expect(item).toBeVisible();
  // Cloudscape selects on mouse-up. Wait for its opening placement animation
  // before clicking, then prove selection dismissed the native popup. When
  // reselecting the current review, unchanged URL/history alone prove nothing.
  const popup = page.locator('[data-open="true"]').filter({ has: item });
  await item.scrollIntoViewIfNeeded();
  await expect.poll(() => popup.evaluate(element => element.getAnimations({ subtree: true })
    .filter(animation => animation.pending || animation.playState === "running").length)).toBe(0);
  await item.click();
  await expect(trigger).toHaveAttribute("aria-expanded", "false");
  await expect(item).not.toBeVisible();
}
async function fixture(page: Page, changes: Record<string, any> = {}) {
  const now = new Date().toISOString();
  const candidate = { candidate_ref: "candidate:audit", release_id: "release:audit", system_ref: "system:reference",
    system_digest: digest, control_profile_ref: "control:reference@1", control_profile_digest: digest,
    source_revision: "audit-source", signature_ref: "signature:audit", state: "certified", evidence_refs: [], created_at: now };
  const receipt = { intent: { target: { provider: "aws", scope_ref: "aws:reference", environment,
    principal_ref: "executor:audit", regions: ["us-west-2"] }, release: { ref: "release:audit", digest },
    verification: { ref: "verification:audit" }, recovery: { ref: "recovery:audit" },
    allow_removals: false, allow_replacements: false,
    requirements: [{ check_id: "identity-bound", max_age_seconds: 120, recheck_before_each_step: true }] },
    readiness: [{ check_id: "identity-bound", outcome: "passed", observed_at: now,
      target: { provider: "aws", scope_ref: "aws:reference", environment, principal_ref: "executor:audit", regions: ["us-west-2"] } }],
    previews: [{ execution_ref: "operation:audit", no_changes: false,
      effects: [{ resource_ref: "resource:audit", action: "update", replacement: false }], coverage_gaps: [] }] };
  const review = { review_ref: "review:audit", candidate_ref: candidate.candidate_ref, target_ref: "target:reference",
    application_ref: application, environment, job_ref: "job:audit", state: "ready", plan_digest: "b".repeat(64),
    expires_at: new Date(Date.now() + 300_000).toISOString(), receipt, evidence_refs: [], created_at: now, updated_at: now };
  const state: Record<string, any> = {
    scopes: structuredClone(seed.scopes), profiles: structuredClone(seed.control_profiles),
    systems: structuredClone(seed.systems), activation: structuredClone(seed.control_activations[0]),
    targets: structuredClone(seed.targets), candidates: [candidate, { ...candidate, candidate_ref: "candidate:second" }],
    reviews: [review, { ...structuredClone(review), review_ref: "review:second", state: "verified" }],
    jobs: [{ job_ref: "job:audit", kind: "ci", state: "succeeded", scope_ref: application,
      journey_ref: "journey:audit", updated_at: now, evidence_refs: ["evidence:audit"] }],
    evidence: [{ evidence_ref: "evidence:audit", category: "Audit evidence", outcome: "passed",
      producer: "audit", attributes: { result: "Verified text: <script>window.__injected=true</script> 中文 🧪" } }],
    events: [{ sequence: 1, observed_at: now, message: "Worker completed.", evidence_ref: "evidence:audit" }],
    health: [{ component_ref: "component:audit", status: "healthy", observed_at: now,
      expires_at: new Date(Date.now() + 300_000).toISOString() }],
    releases: [{ version: "0.2.1", distributions: ["aigp-runtime", "aigp-delivery", "aigp-testing"],
      source_revision: "release-source-audit", signature_ref: "signature:release-audit", registry: "registry:audit", evidence_refs: [] }],
    governance: { application_ref: application, version: 0,
      controls: Object.fromEntries(Object.entries(seed.control_profiles[0]).filter(([key]) => !["schema_version", "profile_id", "version", "scope_ref", "parent_profile_refs"].includes(key))),
      digest, active_control_profile_ref: "control:reference@1", active_control_profile_digest: digest,
      updated_at: now, updated_by_ref: "actor:administrator", enforcement: "binding-and-deployment-gates" },
    fleet: [], nominations: [
      { nomination_ref: "nomination:audit", candidate_ref: "candidate:audit", target_ref: "target:reference",
        application_ref: application, environment, nominated_by_ref: "actor:builder", nominated_at: now, governance_digest: digest, state: "nominated" },
      { nomination_ref: "nomination:second", candidate_ref: "candidate:second", target_ref: "target:reference",
        application_ref: application, environment, nominated_by_ref: "actor:builder", nominated_at: now, governance_digest: digest, state: "nominated" },
    ],
    session: { subject: "audit", actions: ["*"], scope_refs: ["*"] }, calls: [], ...changes,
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
    const req = route.request(), url = new URL(req.url()), path = url.pathname, method = req.method();
    const body = req.postData() ? req.postDataJSON() : null;
    state.calls.push({ method, path, body, idempotencyKey: req.headers()["idempotency-key"] });
    if (state.fail?.path === path && (state.fail.method ?? "GET") === method) {
      if (state.fail.network) return route.abort("failed");
      return route.fulfill({ status: state.fail.status, json: { detail: state.fail.detail } });
    }
    if (state.delay && method === "POST") await new Promise(resolve => setTimeout(resolve, state.delay));
    let result: any = null;
    if (path === "/v1/scopes") result = state.scopes;
    else if (path === "/v1/session") result = state.session;
    else if (path.startsWith("/v1/build/systems/") && path.endsWith("/setup")) {
      if (method === "PUT") {
        if (body.expected_version !== setupView.setup.version) return route.fulfill({ status: 409, json: { detail: "Delivery setup changed. Reload before applying." } });
        const { expected_version: _expected, ...values } = body;
        setupView = { ...setupView, setup: { ...setupView.setup, ...values, version: setupView.setup.version + 1 } };
      }
      result = setupView;
    }
    else if (path === "/v1/enterprise/governance") result = state.governance;
    else if (path === "/v1/control/configurations") result = { application_ref: application, entries: [],
      governance_digest: digest, configuration_digest: null, identity: { provider_kind: "development", groups: [], client_ids: [], directory_status: "not-configured" } };
    else if (path === "/v1/execute/fleet" || path === "/v1/releases/agents") result = state.fleet;
    else if (path === "/v1/build/nominations" || path === "/v1/execute/nominations") result = state.nominations;
    else if (path === "/v1/enterprise/retention") result = { preview_digest: digest, keep_per_column: 2, items: [], archived_refs: [] };
    else if (path === "/v1/control/profiles") result = state.profiles;
    else if (path === "/v1/control/activation") result = state.activation;
    else if (path === "/v1/control/drafts" && method === "POST") {
      state.draft = { draft_ref: "draft:audit", revision: 1, manifest: body, effective_digest: digest, state: "draft" };
      result = state.draft;
    } else if (path.endsWith("/effective")) result = state.draft;
    else if (path.endsWith("/simulate")) result = { draft_ref: "draft:audit", effective_digest: digest,
      outcome: state.simulationOutcome ?? "passed",
      findings: [{ capability: "ci", outcome: state.simulationOutcome ?? "passed",
        reason_code: state.simulationOutcome === "failed" ? "REQUIRED_PROFILE_MISSING" : "BOUND" }] };
    else if (path.endsWith("/activate")) {
      state.profiles.push(state.draft.manifest); result = state.activation;
    } else if (path === "/v1/build/systems") {
      if (method === "POST") { state.systems = [body]; result = body; }
      else result = state.systems;
    } else if (path.endsWith("/bind-control")) result = state.systems[0];
    else if (path.endsWith("/validate")) result = state.validation ?? { valid: true, findings: [] };
    else if (path.endsWith("/ci-runs")) result = { job: state.jobs[0], candidate: null };
    else if (path === "/v1/control/layers" && state.layers) result = state.layers;
    else if (path === "/v1/execute/candidates" || path === "/v1/build/candidates") result = state.candidates;
    else if (path === "/v1/execute/targets" || path === "/v1/build/targets") result = state.targets;
    else if (path === "/v1/execute/deployment-reviews") {
      if (method === "POST") {
        result = { ...structuredClone(review), review_ref: "review:prepared", candidate_ref: body.candidate_ref, target_ref: body.target_ref };
        state.reviews = [...state.reviews.filter((item: any) => item.review_ref !== result.review_ref), result];
      } else result = state.reviews;
    } else if (path.endsWith("/approval") || path.endsWith("/execute")) {
      const ref = decodeURIComponent(path.split("/")[4]);
      const selected = state.reviews.find((item: any) => item.review_ref === ref);
      if (!selected || selected.plan_digest !== body.expected_plan_digest) return route.fulfill({ status: 409, json: { detail: "Plan changed. Prepare a new review." } });
      selected.state = path.endsWith("/approval") ? "approved" : "verified"; result = selected;
    } else if (path === "/v1/jobs") result = state.jobs;
    else if (/^\/v1\/jobs\/[^/]+$/.test(path)) result = state.jobs.find((item: any) => item.job_ref === decodeURIComponent(path.split("/")[3]));
    else if (path.endsWith("/events")) result = state.events;
    else if (path === "/v1/execute/evidence") result = state.evidence;
    else if (path === "/v1/execute/health") result = state.health;
    else if (path === "/v1/releases") result = state.releases;
    else return route.fulfill({ status: 404, json: { detail: "Audit fixture endpoint not found" } });
    return route.fulfill({ json: result });
  });
  return state;
}

test("shell navigation, links, breadcrumbs, scope selection, persistence and recovery", async ({ page }) => {
  test.setTimeout(60_000);
  await fixture(page); await page.goto("/");
  await expect(page.getByRole("region", { name: "Console assistant", exact: true })).toBeVisible();
  for (const [label, heading] of [["Universal controls", "Universal controls"], ["Build", "Build"], ["Console assistant", "Console assistant"]]) {
    const nav = page.getByRole("navigation", { name: "Console navigation" }).filter({ has: page.getByRole("link", { name: "Console assistant", exact: true }) });
    await nav.getByRole("link", { name: label, exact: true }).click();
    await expect(page.getByRole("heading", { name: heading, level: 1, exact: true })).toBeVisible();
  }
  await choose(page, "Authorized scope", "Reference application");
  await expect.poll(() => page.evaluate(() => sessionStorage.getItem("aigp.console.scope"))).toBe(application);
  await page.reload(); await expect(page.getByRole("button", { name: /Authorized scope Reference application/ })).toBeVisible();
  await page.goto("/build"); await page.getByRole("navigation", { name: "Breadcrumbs" }).getByRole("link", { name: "AIGP" }).click();
  await expect(page.getByRole("region", { name: "Console assistant", exact: true })).toBeVisible();
  await page.getByRole("link", { name: "AIGP", exact: true }).click();
  await expect(page.getByRole("region", { name: "Console assistant", exact: true })).toBeVisible();
  const navHome = page.getByRole("navigation", { name: "Console navigation" }).filter({ has: page.getByRole("link", { name: "Console assistant", exact: true }) });
  await navHome.getByRole("link", { name: "Console assistant", exact: true }).click();
  await expect(page.getByRole("region", { name: "Console assistant", exact: true })).toBeVisible();
  await page.goto("/not-a-page");
  await page.getByRole("link", { name: "Open the overview" }).click();
  await expect(page.getByRole("region", { name: "Console assistant", exact: true })).toBeVisible();
  check("shell-01", "shell-02", "shell-03", "shell-04", "shell-05", "shell-06", "shell-07", "shell-08", "shell-11", "shell-12", "shell-15");
});

test("Build lists your builds and has one submit, Submit both artifacts", async ({ page }) => {
  await fixture(page, { scopes: withUseCase(), systems: seed.systems.map(item => ({ ...structuredClone(item), application_ref: useCaseScope.safe_ref })) });
  await page.goto("/build");
  await expect(page.getByRole("heading", { name: "Build", level: 1, exact: true })).toBeVisible();
  // A37: no kit release candidates on Build; Your builds are the use case's native candidates.
  await expect(page.getByText("candidate:second", { exact: true })).toHaveCount(0);
  await page.getByRole("tab", { name: "New build", exact: true }).click();
  await choose(page, "Use case", "Simple RAG use case");
  // Item 22: the guided steps (Expand all keeps every step open); step 3's Layered values tab.
  await page.getByRole("tab", { name: "Layered values", exact: true }).click();
  // The layered control read is not on this fixture: a typed unavailable state, nothing shown as met.
  await expect(page.getByText("Controls that apply are unavailable", { exact: true })).toBeVisible();
  // One submit: Submit both artifacts (the legacy Submit for checks is gone); it waits for UAT and the preview.
  await expect(page.getByRole("button", { name: "Submit for checks", exact: true })).toHaveCount(0);
  const submit = page.getByRole("button", { name: "Submit both artifacts", exact: true });
  await page.getByRole("checkbox", { name: /^UAT passed/ }).check();
  await expect(submit).toBeDisabled();
});

test("Build shows the hub and spoke controls that apply and flags a field nothing sets", async ({ page }) => {
  const now = new Date().toISOString();
  const head = (level: string, scope_ref: string) => ({ schema_version: "aigp.console.control-set.v1", level, scope_ref, version: 3, digest,
    signature_ref: "signature:set", signing_key_ref: "key:release", author_ref: "actor:controller", created_at: now, audit_ref: "audit:set", reason: "tighten" });
  const state = await fixture(page, { scopes: withUseCase(), layers: { schema_version: "aigp.console.control-layers.v1", use_case_ref: application, spoke_ref: "spoke:internal-tools",
    hub: head("hub", "hub"), spoke: head("spoke", "spoke:internal-tools"), use_case: null, observed_at: now, fields: [
      { field: "model.max_tokens", hub: 2048, spoke: 1536, use_case: null, in_effect: 1536, in_effect_level: "spoke" },
      { field: "memory.retention_days", hub: null, spoke: null, use_case: null, in_effect: null, in_effect_level: "hub" },
    ] } });
  await page.goto("/build");
  await page.getByRole("tab", { name: "New build", exact: true }).click();
  await choose(page, "Use case", "Simple RAG use case");
  await page.getByRole("tab", { name: "Layered values", exact: true }).click();
  await expect(page.getByRole("tab", { name: "model", exact: true })).toBeVisible();
  await page.getByRole("tab", { name: "memory (1 to fix)", exact: true }).click();
  await expect(page.getByText("unknown: not set at any level, fix before submit", { exact: true })).toBeVisible();
  expect(state.calls.some((item: any) => item.path === "/v1/control/layers")).toBe(true);
});

// Keep independent Overview journeys separate so full-page navigation costs
// cannot consume another journey's deadline. Assertion deadlines and retries
// remain unchanged.
// 5.6 removed the pending deployment reviews from Activities, so this journey has no review link to open.
test("overview leaves details unloaded", async ({ page }) => {
  const state = await fixture(page);
  await test.step("Overview leaves timeline and evidence unloaded", async () => {
    await page.goto("/");
    await expect(page.getByRole("button", { name: "View timeline", exact: true })).toHaveCount(0);
    await page.goto("/dashboard?dashboard=activities");
    await expect(page.getByRole("button", { name: "View timeline" })).toBeVisible();
    expect(state.calls.filter((item: any) => item.path.endsWith("/events") || item.path === "/v1/execute/evidence")).toHaveLength(0);
  });
});

// The start page is only the Console assistant (owner item 5), so it has no section shortcuts to check.

test("overview timeline and evidence load on demand and display literal output", async ({ page }) => {
  const state = await fixture(page);
  await test.step("Timeline and verification evidence load on demand", async () => {
    await page.goto("/"); await page.goto("/dashboard?dashboard=activities");
    await expect(page.getByRole("button", { name: "View timeline" })).toBeVisible();
    expect(state.calls.filter((item: any) => item.path.endsWith("/events") || item.path === "/v1/execute/evidence")).toHaveLength(0);
    await page.getByRole("button", { name: "View timeline" }).click();
    await expect(page.getByText("Worker completed.", { exact: false })).toBeVisible();
    await page.getByRole("button", { name: "Verification evidence" }).click();
    await expect(page.getByText("Audit evidence", { exact: true })).toBeVisible();
  });
  await test.step("Evidence displays script-like text literally without executing it", async () => {
    await expect(page.locator("pre")).toContainText("<script>window.__injected=true</script>");
    expect(await page.evaluate(() => (window as any).__injected)).toBeUndefined();
  });
  check("overview-05", "overview-06", "cross-cutting-09");
});

test("details stay with their job, load on demand, refresh final events, and stop completed polling", async ({ page }) => {
  await page.clock.install();
  const state = await fixture(page);
  state.jobs[0].state = "running";
  await page.goto("/");
  await page.goto("/dashboard?dashboard=activities");
  await page.getByRole("button", { name: "View timeline" }).click();
  await expect(page.getByText("Worker completed.", { exact: false })).toBeVisible();
  expect(state.calls.filter((item: any) => item.path === "/v1/execute/evidence")).toHaveLength(0);
  await page.getByRole("button", { name: "Verification evidence" }).click();
  await expect(page.getByText("Audit evidence", { exact: true })).toBeVisible();
  state.jobs[0].state = "succeeded";
  state.events[0].message = "Final event persisted.";
  await page.clock.fastForward(3000);
  await expect(page.locator(".event-timeline")).toContainText("Final event persisted.");
  const detailCalls = () => state.calls.filter((item: any) => item.path.startsWith("/v1/jobs/") || item.path === "/v1/execute/evidence").length;
  const completed = detailCalls();
  await page.clock.fastForward(9000);
  expect(detailCalls()).toBe(completed);
  state.jobs.unshift({ ...state.jobs[0], job_ref: "job:later", kind: "later-job", journey_ref: "journey:later" });
  await page.clock.fastForward(3000);
  await expect(page.getByRole("table").getByText("later-job", { exact: true })).toBeVisible();
  const originalRow = page.getByRole("row").filter({ has: page.getByText("ci", { exact: true }) });
  await expect(originalRow.locator(".event-timeline")).toContainText("Final event persisted.");
  expect(detailCalls()).toBe(completed);
  await originalRow.getByRole("button", { name: "View timeline" }).click();
  await expect(page.locator(".event-timeline")).toHaveCount(0);
  await page.clock.fastForward(6000);
  expect(detailCalls()).toBe(completed);
  check("overview-05", "overview-06");
});

test("release outputs, server/network errors, retry and empty state", async ({ page }) => {
  const state = await fixture(page); await page.goto("/releases");
  for (const name of ["Source revision", "Signed"]) await page.getByRole("button", { name: `Show hash for ${name}`, exact: true }).click();
  for (const output of ["AIGP 0.2.1", "release-source-audit", "signature:release-audit", "registry:audit"]) await expect(page.getByText(output, { exact: true })).toBeVisible();
  await expect(page.locator("pre")).toContainText("uv add aigp-runtime==0.2.1");
  await expect(page.locator("pre")).toContainText("aigp-delivery==0.2.1 aigp-testing==0.2.1");
  for (const network of [false, true]) {
    state.fail = { path: "/v1/releases", status: 500, detail: "Service temporarily unavailable", network };
    await page.reload(); await expect(page.getByRole("button", { name: "Retry loading", exact: true })).toBeVisible();
    state.fail = null; await page.getByRole("button", { name: "Retry loading", exact: true }).click();
    await expect(page.getByText("AIGP 0.2.1", { exact: true })).toBeVisible();
  }
  state.releases = []; await page.reload();
  await expect(page.getByText("No SDK releases are published for this adopter.", { exact: true })).toBeVisible();
  check("releases-01", "releases-02", "releases-03", "releases-04", "releases-05", "releases-06", "releases-07", "cross-cutting-05", "cross-cutting-06", "cross-cutting-08");
});

test("every plane is keyboard accessible with no serious accessibility violations", async ({ page }) => {
  test.setTimeout(120_000);
  await fixture(page);
  // Axe reads computed colours, so a fade or transition in flight reports a mid-animation contrast.
  await page.emulateMedia({ reducedMotion: "reduce" });
  for (const route of ["/", "/control", "/build", "/releases"]) {
    await page.goto(route); await expect(page.getByRole("heading", { level: 1 })).toBeVisible();
    // Wait for finite fades and transitions; a loading spinner loops forever and never settles.
    await expect.poll(() => page.evaluate(() => document.getAnimations()
      .filter(animation => (animation.pending || animation.playState === "running")
        && animation.effect?.getTiming().iterations !== Infinity).length)).toBe(0);
    const results = await new AxeBuilder({ page }).withTags(["wcag2a", "wcag2aa", "wcag21a", "wcag21aa"]).analyze();
    test.info().annotations.push({ type: "a11y-findings", description: JSON.stringify({ route, violations: results.violations.map(item => ({ id: item.id, impact: item.impact, targets: item.nodes.map(node => node.target) })) }) });
    expect(results.violations.filter(item => ["critical", "serious"].includes(item.impact ?? "")),
      JSON.stringify(results.violations.map(item => ({ id: item.id, impact: item.impact, targets: item.nodes.map(node => node.target) })))).toEqual([]);
    await page.locator("#console-header").getByRole("link", { name: "AIGP", exact: true }).focus();
    await page.keyboard.press("Tab");
    expect(await page.evaluate(() => document.activeElement?.tagName)).not.toBe("BODY");
  }
  // Releases has no scope picker (it is not scoped): open the scope picker by keyboard on the start page.
  await page.goto("/"); await expect(page.getByRole("heading", { level: 1 })).toBeVisible();
  await page.getByRole("button", { name: /^Authorized scope/ }).focus();
  await page.keyboard.press("Space"); await page.keyboard.press("ArrowDown"); await page.keyboard.press("Enter");
  check("cross-cutting-10", "cross-cutting-12");
});

test("all panes fit tablet and desktop widths and scaled text with long content", async ({ page }) => {
  test.setTimeout(120_000);
  await fixture(page);
  for (const width of [768, 1440]) {
    await page.setViewportSize({ width, height: 950 });
    for (const route of ["/", "/control", "/build", "/releases"]) {
      await page.goto(route); await expect(page.getByRole("heading", { level: 1 })).toBeVisible();
      const overflow = await page.evaluate(() => document.documentElement.scrollWidth - document.documentElement.clientWidth);
      const offenders = overflow > 1 ? await page.evaluate(() => [...document.querySelectorAll<HTMLElement>("*")]
        .filter(node => { const bounds = node.getBoundingClientRect(); return bounds.width > 0 && bounds.right > document.documentElement.clientWidth + 1 && getComputedStyle(node).position !== "fixed"; })
        .map(node => ({ tag: node.tagName, className: node.className, width: Math.round(node.getBoundingClientRect().width), right: Math.round(node.getBoundingClientRect().right), text: node.textContent?.slice(0, 70) }))
        .slice(-20)) : [];
      expect(overflow, `${route}: ${JSON.stringify(offenders)}`).toBeLessThanOrEqual(1);
    }
  }
  for (const route of ["/", "/control", "/build", "/releases"]) {
    await page.goto(route); await expect(page.getByRole("heading", { level: 1 })).toBeVisible();
    const scale = await page.getByRole("heading", { level: 1 }).evaluate(heading => {
      const before = parseFloat(getComputedStyle(heading).fontSize);
      // Cloudscape uses explicit font sizes, so changing the body size alone
      // does not resize its text. Read all typography first, then double it.
      const sizes = [...document.querySelectorAll<HTMLElement>("*")].map(node => {
        const style = getComputedStyle(node);
        return { node, font: parseFloat(style.fontSize), line: parseFloat(style.lineHeight) };
      });
      for (const { node, font, line } of sizes) {
        node.style.setProperty("font-size", `${font * 2}px`, "important");
        if (Number.isFinite(line)) node.style.setProperty("line-height", `${line * 2}px`, "important");
      }
      return { before, after: parseFloat(getComputedStyle(heading).fontSize) };
    });
    expect(scale.after).toBe(scale.before * 2);
    expect(await page.evaluate(() => document.documentElement.scrollWidth - document.documentElement.clientWidth), `${route}, doubled text`).toBeLessThanOrEqual(1);
  }
  check("cross-cutting-14", "cross-cutting-15");
});


test("loading and empty outputs remain understandable", async ({ page }) => {
  await fixture(page, { jobs: [], candidates: [], reviews: [], nominations: [], health: [], evidence: [] });
  let release!: () => void;
  const waiting = new Promise<void>(resolve => { release = resolve; });
  await page.route("**/v1/scopes", async route => { await waiting; await route.fallback(); });
  await page.goto("/");
  await page.getByRole("button", { name: /^Authorized scope/ }).click();
  await expect(page.getByText("Loading use cases", { exact: true })).toBeVisible();
  release(); await page.keyboard.press("Escape");
  await page.goto("/dashboard?dashboard=activities");
  await expect(page.getByText("No work has been requested in this scope.", { exact: true })).toBeVisible();
  check("cross-cutting-07", "cross-cutting-08");
});
