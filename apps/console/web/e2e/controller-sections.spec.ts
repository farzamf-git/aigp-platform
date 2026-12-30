// Controller sections e2e (mocked API): menu, control-set history, Universal controls tables and editor, Registry, Candidate reviews.
import { parityCapture } from "./parity-capture";
parityCapture();
import { expect, test, type Page } from "@playwright/test";
import seed from "./seed.json" with { type: "json" };
// The account is built, not written (value-owners account-literals): a placeholder, never a real account.
const account = "1".repeat(12);

// Controller journey (plan WP CON-4) on controlled fixtures: every write is recorded and its body asserted.
const application = "application:reference", digest = `sha256:${"a".repeat(64)}`;
type Call = { method: string; path: string; body: any };
// POSTs that only read: the deterministic build review and the Evidence Review agent (Candidate reviews).
const agentReads = ["/v1/build/reviews", "/v1/control/releases/evidence-review"];

const proposal = (agent_id: string, summary: string, proposed_configuration: Record<string, unknown> = {}) => ({ agent_id, summary, proposed_configuration, status: "proposed",
  answer: null, recommendations: ["Keep the hub rule; add, never weaken."], cited_docs: ["docs/platform-planes.md"], rejected_citations: [], docs_pack_digest: null, evaluation: null,
  model_ref: "model:assistive", persona: "control", prompt_version: `${agent_id}@1` });

// One pending use-case record (Candidate reviews); only the fields the page reads are filled.
const useCaseRecord = { use_case: { id: "alpha", use_case_ref: "use-case:alpha", display_name: "Alpha assistant", spoke_ref: "spoke:payments", gateway_client_id: null },
  grants: { application: ["aigp-alpha"], environment: [] }, prepared_by: "builder:controlled", prepared_by_name: "Builder" };

async function fixture(page: Page, { movedHead = false, history = true } = {}) {
  const profile = (version: number) => ({ ...structuredClone(seed.control_profiles[0]), version });
  const now = new Date().toISOString();
  const release = (ref: string, stage: string, evidence: string, updated: string) => ({
    release_ref: ref, candidate_ref: `candidate:${ref}`, application_ref: application, control_scope_ref: application, bundle_version: 1,
    bundle_digest: digest, kit_digest: digest, conformance_report_digest: digest, signature_ref: `signature:${ref}`, stage, evidence,
    submitted_by_ref: "builder:controlled", evidence_approved_by_ref: null, approved_by_ref: null, registry_records: {}, reason: null, version: 0, updated_at: updated, evidence_items: [],
  });
  const state = {
    mutations: [] as Call[], head: 1,
    profiles: [profile(1), profile(2)],
    activation: { version: 1, profile_ref: "control:reference@2", digest, activated_by_ref: "controller:controlled", authorization_decision_ref: "auth:controlled", activated_at: now, previous_profile_ref: "control:reference@1", evidence_refs: [] },
    events: [
      { event_ref: "event:1", scope_ref: application, profile_ref: "control:reference@1", action: "activated", actor_ref: "controller:first", authorization_decision_ref: "auth:1", observed_at: "2026-11-01T00:00:00Z", evidence_refs: [] },
      { event_ref: "event:2", scope_ref: application, profile_ref: "control:reference@2", action: "activated", actor_ref: "controller:second", authorization_decision_ref: "auth:2", observed_at: "2026-11-02T00:00:00Z", evidence_refs: [] },
    ],
    releases: [release("release:alpha", "candidate", "pending", "2026-11-03T00:00:00Z"), { ...release("release:beta", "approved", "approved", "2026-11-02T00:00:00Z"),
      control_scope_ref: "spoke:payments", registry_records: { prod: { agent: { name: "intake-agent", record_id: "rec-1", record_version: "3" }, tool: { name: "sql-read", record_id: "rec-2", record_version: "1" } } } }],
  };
  const head = () => ({ scope_ref: application, version: state.head, bundle_ref: `bundle:hub@${state.head}`, bundle_digest: digest,
    signing_key_arn: `arn:aws:kms:us-west-2:${account}:alias/control-signing`, budgets: [], gateway_budget: null, model_request: null,
    catalog: { key: "catalog/hub.json", sha256: digest, version_id: "v1" }, policies: null, configuration: { key: "configuration/hub.json", sha256: digest, version_id: "v1" },
    envelope: { key: "envelope/hub.json", sha256: digest, version_id: "v1" }, profile_ref: "control:reference@2", published_at: now, activation_version: 1 });
  // The layered control store (GET /v1/control/layers): hub v12, spoke v4, no use-case set yet.
  const controlSet = (level: string, scope_ref: string, version: number) => ({ schema_version: "aigp.console.control-set.v1", level, scope_ref, version, digest,
    signature_ref: `signature:${scope_ref}@${version}`, signing_key_ref: "key:release", author_ref: "controller:controlled", created_at: now, audit_ref: `audit:${scope_ref}@${version}`, reason: "seed" });
  const fields = [
    { field: "rate.rpm", hub: 600, spoke: 300, use_case: null, in_effect: 300, in_effect_level: "spoke", tightenable: true },
    { field: "budget.monthly_use_case_usd", hub: 500, spoke: 800, use_case: null, in_effect: 500, in_effect_level: "hub", tightenable: true },
  ];
  const layers = (control: string | null) => ({ schema_version: "aigp.console.control-layers.v1", use_case_ref: application, spoke_ref: "spoke:payments",
    hub: controlSet("hub", "hub", 12), spoke: controlSet("spoke", "spoke:payments", 4), use_case: null, observed_at: now,
    fields: control ? fields.filter(item => ({ rate: "rate-limits", budget: "finops" })[item.field.split(".")[0]] === control) : fields });
  const spokeRecord = (spoke_id: string, display_name: string, group_name: string, owner_ref: string, saga_ref: string, hub_scope_ref = application) => ({ version: 1, spoke_id, display_name,
    group_name, scope_ref: `spoke:${spoke_id}`, hub_scope_ref, owner_ref, saga_ref, created_by_ref: "controller:controlled", created_at: now });
  const spokes = { payments: spokeRecord("payments", "Payments", "spoke-payments", "owner:payments", "aigp-saga:spoke:1"),
    retail: spokeRecord("retail", "Retail Banking", "aigp-spoke-retail", "owner:raj", "aigp-saga:spoke:2") };
  const identityEntry = { capability: "identity", label: "Identity", schema_name: "BaseOidcAuthConfig", source_path: "aigp/shared/identity/config.py", version: 1, status: "configured",
    apply_status: "recorded-for-certification", required: true, inherited: false, profile_refs: ["identity:console@1"], digest,
    configuration: { issuer: "https://cognito-idp.us-west-2.amazonaws.com/us-west-2_example", audience: "console" },
    configuration_schema: { properties: { issuer: { type: "string" }, audience: { type: "string" } } },
    fields: [{ name: "issuer", label: "Issuer", type: "string", required: true, description: "", enum_values: [], default_value: null },
      { name: "audience", label: "Audience", type: "string", required: true, description: "", enum_values: [], default_value: null }] };
  await page.route("**/v1/**", async route => {
    const request = route.request(), path = new URL(request.url()).pathname, method = request.method();
    const body = request.postData() ? request.postDataJSON() : null;
    if (method !== "GET") state.mutations.push({ method, path, body });
    let result: unknown;
    if (path === "/v1/session") result = { subject: "controller:controlled", actions: ["*"], scope_refs: [application, "environment:reference"],
      action_scope_refs: null, console_roles: ["administrator"], visible_sections: ["overview", "control"] };
    else if (path === "/v1/scopes") result = seed.scopes;
    else if (path === "/v1/value-owners") result = [{ id: "hub", plane: "Control", module: null, what: "The hub catalog." }];
    else if (path === "/v1/control/profiles") result = state.profiles;
    else if (path === "/v1/control/activation") result = state.activation;
    else if (path === "/v1/control/events") result = state.events;
    // History: the audit hash chain per scope (oldest first on the wire) and its verification; 501 is a lane not landed.
    else if (path.startsWith("/v1/control/native/audit")) {
      if (!history) return route.fulfill({ status: 501, json: { detail: "The audit chain lane has not landed on this Console yet." } });
      const scope = new URL(request.url()).searchParams.get("scope_ref")!;
      const record = (sequence: number, action: string, actor_ref: string, recorded_at: string, previous_digest: string | null) => ({ sequence, action, actor_ref, recorded_at,
        subject_ref: `${scope}@${sequence}`, payload_digest: digest, record_digest: `sha256:${String(sequence).repeat(64)}`, previous_digest });
      const records = scope === "hub" ? [record(1, "control-set-saved", "controller:first", "2026-11-01T00:00:00Z", null),
        record(2, "control-set-saved", "controller:second", "2026-11-03T00:00:00Z", `sha256:${"1".repeat(64)}`)] : [];
      result = path.endsWith("/verify") ? { schema_version: "aigp.console.audit-verification.v1", scope_ref: scope, algorithm: "sha256-chain", mode: "demo", outcome: "PASS",
        records_checked: records.length, head_digest: records.at(-1)?.record_digest ?? null, first_broken_sequence: null, reason: null, verified_at: now }
        : { schema_version: "aigp.console.audit-chain.v1", scope_ref: scope, records };
    }
    // Control > Catalogue: two records, one per spoke's use case.
    else if (path === "/v1/control/native/catalogue") result = [
      { name: "pay.agent", record_type: "AGENT", use_case: "use-case:pay", spoke: "spoke:payments", status: "APPROVED", signature: "verified", updated_at: now,
        record: { name: "pay.agent", recordId: "rec-1", customMetadata: { use_case: "use-case:pay", owner: "owner:payments" } } },
      { name: "shop.agent", record_type: "AGENT", use_case: "use-case:shop", spoke: "spoke:retail", status: "APPROVED", signature: "unknown", updated_at: now,
        record: { name: "shop.agent", recordId: "rec-2" } }];
    else if (path === "/v1/control/hub-records" && method === "GET") result = { stages: ["dev"], kinds: ["AGENT", "CUSTOM"], required_metadata: ["owner"], required_fields: ["Description"], name_prefix: "aigp.",
      records: [{ name: "aigp.registry-search", record_type: "CUSTOM", use_case: "hub", spoke: null, status: "APPROVED", updated_at: now, hub: true, stage: "dev", record_id: "rec-h",
        record: { name: "aigp.registry-search", customMetadata: { use_case: "hub", owner: "aigp" } } }] };
    else if (path === "/v1/control/hub-records" && method === "POST") result = { record_id: "rec-new", stage: body.stage, name: body.name };
    // The other native routes (live Policy, settings, candidates, pause, metrics) are lanes this fixture does not cover: 501, read as unavailable.
    else if (method === "GET" && /^\/v1\/(control|execute)\/native\//.test(path)) return route.fulfill({ status: 501, json: { detail: "Native lane not in this fixture." } });
    else if (path === "/v1/control/bundles/head") result = head();
    // The head's signed bundle (BundleContent); only the fields the tabs read are filled, the rest read as null.
    else if (path === "/v1/control/bundles/content") result = { head: head(), bundle: { version: state.head }, catalog: null };
    else if (path === "/v1/control/layers") result = layers(new URL(request.url()).searchParams.get("control"));
    else if (path === "/v1/control/control-sets" && method === "POST") {
      const looser = Object.entries(body.controls).find(([field, value]) => body.level !== "hub" && field === "rate.rpm" && Number(value) > 600);
      if (looser) return route.fulfill({ status: 422, json: { detail: `rate.rpm: ${looser[1]} is looser than the hub 600 (lower ceiling)` } });
      result = { ...controlSet(body.level, body.scope_ref, body.expected_version + 1), applied: [] }; // ControlSetSaved: no use case under it in this fixture
    }
    else if (path === "/v1/control/releases") result = state.releases;
    else if (path === "/v1/control/configurations") result = { application_ref: application, configuration_digest: digest, governance_digest: digest, entries: [identityEntry], identity: {} };
    else if (path === "/v1/control/configurations/identity") result = { application_ref: application, configuration_digest: digest, governance_digest: digest, entries: [{ ...identityEntry, configuration: body.configuration }], identity: {} };
    else if (path === "/v1/control/policy-drafting") result = proposal("policy_drafting", "Test the payment rule as LOG_ONLY first.", { mode: "log_only", disburse_window: "1h" });
    else if (path === "/v1/control/drafts") result = { draft_ref: "draft:controlled", effective_digest: digest, manifest: body };
    else if (path.endsWith("/activate")) {
      if (movedHead || body.expected_head_version !== state.head)
        return route.fulfill({ status: 409, json: { detail: "The control bundle head moved since you edited. Reload and enforce again." } });
      state.head += 1; result = { ...state.activation, version: 2, profile_ref: "control:reference@3" };
    } else if (path.endsWith("/rollback")) { state.head += 1; result = { ...state.activation, version: 2, profile_ref: "control:reference@1" }; }
    else if (path.endsWith("/evidence/approve")) { state.releases[0] = { ...state.releases[0], evidence: "approved", version: 1 }; result = state.releases[0]; }
    else if (path.endsWith("/approve")) { state.releases[0] = { ...state.releases[0], stage: "approved", version: 2 }; result = state.releases[0]; }
    else if (path === "/v1/spokes/payments") result = spokes.payments;
    else if (path === "/v1/spokes/payments/effective") result = { hub_ref: "bundle:hub@1", spoke_ref: "bundle:spoke@1", models: [{ model_id: "model:claude" }], tools: [], mcp_servers: [],
      ci_cd: { ci_required_gates: ["unit"], cd_stages: ["dev", "prod"], flow_steps: [] }, bundle: { evaluation_refs: ["evaluation:core@1"], security_standard_refs: [], denied_iam_actions: [],
        budgets: [{ level: "spoke", scope_ref: "spoke:payments", limit_usd: "2000", breach_action: "throttle", requests_per_minute: null, tokens_per_minute: null }],
        stages: ["dev", "prod"] } };
    else if (path === "/v1/spokes/retail") result = spokes.retail;
    else if (path === "/v1/spokes/retail/effective") return route.fulfill({ status: 409, json: { detail: "The spoke has no published bundle yet." } });
    // GET lists every SpokeRecord; POST creates one (New spoke).
    else if (path === "/v1/spokes") result = method === "GET" ? Object.values(spokes)
      : spokeRecord(body.spoke_id, body.display_name, `aigp-spoke-${body.spoke_id}`, body.owner_ref, "aigp-saga:spoke:3", body.hub_scope_ref);
    // The deterministic build review read as Control (Candidate reviews sections 2 and 3); the agent explains it.
    else if (path === "/v1/build/reviews") result = { review_digest: digest, passed: false, review: { candidate_ref: body.candidate_ref, hub_bundle_digest: digest, spoke_bundle_digest: body.spoke_scope_ref ? digest : null,
      iam_analysis: "report", results: [{ rule_id: "hub:gate:tests", source: "hub", status: "met", reason: "", blocking: true },
        { rule_id: "iam:validate_policy", source: "iam", status: "unknown", reason: "No IAM analysis report is attached.", blocking: true },
        { rule_id: "spoke:catalog:mcp:ledger", source: "spoke", status: "missing", reason: "ledger is not allowed for the use case.", blocking: true }] },
      proposal: body.agent ? proposal("build_review", "Tests pass; the IAM report is missing and the ledger server is not allowed.") : null };
    else if (path === "/v1/control/releases/evidence-review") result = proposal("evidence_review", "Every evidence item is recorded.");
    else if (path === "/v1/control/drafts/contradiction-check") result = proposal("contradiction_check", "tool:not-in-hub is not in the hub catalog, so the spoke would widen the hub.", { picks: ["model:claude"] });
    else if (path === "/v1/spokes/payments/bundle") {
      if (body.catalog.picks.includes("tool:not-in-hub"))
        return route.fulfill({ status: 422, json: { detail: { code: "spoke_bundle_refused", findings: [{ path: "catalog.picks[1]", reason: "tool:not-in-hub is not in the hub catalog" }] } } });
      result = { ...head(), scope_ref: "spoke:payments", version: 2 };
    } else if (method === "GET") result = [];
    else return route.fulfill({ status: 404, json: { detail: `Controlled route missing: ${method} ${path}` } });
    return route.fulfill({ json: result });
  });
  return state;
}

test("the Controller menu lists the six Controller sections, History last", async ({ page }) => {
  await fixture(page); await page.goto("/controller/overview");
  await expect(page.getByRole("heading", { name: "History", exact: true })).toBeVisible();
  const navigation = page.getByRole("navigation", { name: "AIGP workspaces", exact: true });
  const links = await navigation.getByRole("listitem").getByRole("link").allTextContents();
  const control = ["Universal controls", "Spokes", "Spoke controls", "Catalogue", "Candidate reviews", "History"];
  expect(links.filter(link => control.includes(link))).toEqual(control);
});

test("History lists the hub control-set events newest first and verifies only the use-case chain", async ({ page }) => {
  await fixture(page); await page.goto("/controller/overview");
  await expect(page.getByRole("heading", { name: "History", exact: true })).toBeVisible();
  // The hub has no native audit chain: its panel lists control-set events (fixture sends them oldest first) and claims no verification.
  const hub = page.getByRole("group").filter({ has: page.getByRole("heading", { name: "Hub", exact: true }) });
  await expect(hub.getByRole("heading", { name: "Control-set events (2), newest first" })).toBeVisible();
  const rows = hub.getByRole("table", { name: "Hub control-set events" }).getByRole("row");
  await expect(rows.nth(1)).toContainText("controller:second");
  await expect(rows.nth(1)).toContainText("event:2");
  await expect(rows.nth(2)).toContainText("controller:first");
  await expect(hub.getByText("Chain verified", { exact: false })).toHaveCount(0);
  const useCase = page.getByRole("group").filter({ has: page.getByRole("heading", { name: /^Use case/ }) });
  await expect(useCase.getByText("Chain verified", { exact: false })).toBeVisible();
});

test("History shows the unavailable state when the route is missing", async ({ page }) => {
  await fixture(page, { history: false }); await page.goto("/controller/overview");
  await expect(page.getByText("The audit chain lane has not landed on this Console yet.", { exact: false }).first()).toBeVisible();
  await expect(page.getByText("Audit chain unavailable", { exact: true }).first()).toBeVisible();
});

test("Universal controls: every box lists its layers inline and a row's Edit saves a hub control set", async ({ page }) => {
  const state = await fixture(page); await page.goto("/controller/universal");
  // Every box is listed, the Platform ones included, and each opens to its layer table.
  for (const id of ["gateway", "registry", "routing"]) await expect(page.locator(`#control-box-${id} > summary`)).toBeVisible();
  await expect(page.getByText(/^Hub control set v\d+ · signed$/)).toBeVisible();
  await page.locator("#control-box-rate-limits").evaluate(box => { (box as HTMLDetailsElement).open = true; });
  const row = page.getByRole("row").filter({ hasText: "rate.rpm" });
  await expect(row).toContainText("600"); await expect(row).toContainText("300"); await expect(row).toContainText("spoke");
  await page.getByRole("button", { name: "Edit rate.rpm", exact: true }).click();
  await page.getByRole("textbox", { name: "rate.rpm hub value", exact: true }).fill("500");
  await expect(page.getByRole("dialog")).toContainText("1 change(s) · saves hub control set v13");
  await page.getByRole("textbox").last().fill("Lower the hub ceiling");
  await page.getByRole("button", { name: "Save", exact: true }).click();
  await expect(page.getByRole("dialog")).toHaveCount(0); // item 16: a successful save closes the editor
  await expect(page.getByText("Saved as hub control set v13")).toBeVisible(); // and the page shows what was saved
  expect(state.mutations).toEqual([{ method: "POST", path: "/v1/control/control-sets", body: { level: "hub", scope_ref: "hub", expected_version: 12,
    reason: "Lower the hub ceiling", controls: { "rate.rpm": 500, "budget.monthly_use_case_usd": 500 } } }]);
  // The Define form (Add a ...) closes the same way and leaves the saved alert on the page.
  await page.getByRole("button", { name: "Dismiss saved result", exact: true }).click();
  await page.getByRole("button", { name: "Add a rate limit", exact: true }).click();
  const define = page.getByRole("dialog");
  await define.getByRole("textbox").nth(0).fill("rpd"); await define.getByRole("textbox").nth(1).fill("1000"); await define.getByRole("textbox").nth(2).fill("Daily cap");
  await define.getByRole("button", { name: "Save", exact: true }).click();
  await expect(page.getByRole("dialog")).toHaveCount(0);
  await expect(page.getByText("Saved as hub control set v13")).toBeVisible();
  expect(state.mutations.at(-1)?.body).toMatchObject({ level: "hub", controls: { "rate.rpd": 1000 } });
});

test("Spoke controls: a refused (looser) value shows the store's reason and a tighter one saves the spoke set", async ({ page }) => {
  const state = await fixture(page); await page.goto("/controller/spokes");
  await expect(page.locator("#control-box-finops > summary")).toContainText("Has a refused value");
  await page.locator("#control-box-rate-limits").evaluate(box => { (box as HTMLDetailsElement).open = true; });
  await page.getByRole("button", { name: "Tighten rate.rpm", exact: true }).click();
  const value = page.getByRole("textbox", { name: "rate.rpm spoke value", exact: true });
  // Tighten opens this row's field only; the spoke's other values stay in the saved version.
  await expect(page.getByRole("dialog").getByRole("textbox", { name: "budget.monthly_use_case_usd spoke value", exact: true })).toHaveCount(0);
  // Item 15: no agent runs on open; drafting is offered first, the contradiction check only after a change.
  const check = page.getByRole("button", { name: "Check my changes for contradictions", exact: true });
  await expect(page.getByRole("button", { name: "Ask the drafting agent", exact: true })).toBeVisible();
  await expect(check).toHaveCount(0);
  await value.fill("900");
  await check.click();
  await expect(page.getByRole("dialog")).toContainText("tool:not-in-hub is not in the hub catalog");
  await page.getByRole("dialog").getByRole("textbox").last().fill("Raise");
  await page.getByRole("button", { name: "Save", exact: true }).click();
  await expect(page.getByText("rate.rpm: 900 is looser than the hub 600 (lower ceiling)")).toBeVisible();
  await value.fill("200");
  await page.getByRole("button", { name: "Save", exact: true }).click();
  await expect(page.getByRole("dialog")).toHaveCount(0);
  await expect(page.getByText("Saved as spoke control set v5")).toBeVisible();
  expect(state.mutations.filter(item => item.path === "/v1/control/drafts/contradiction-check")).toHaveLength(1);
  expect(state.mutations.filter(item => item.path === "/v1/control/control-sets").map(item => item.body)).toEqual([
    { level: "spoke", scope_ref: "spoke:payments", expected_version: 4, reason: "Raise", controls: { "rate.rpm": 900, "budget.monthly_use_case_usd": 800 } },
    { level: "spoke", scope_ref: "spoke:payments", expected_version: 4, reason: "Raise", controls: { "rate.rpm": 200, "budget.monthly_use_case_usd": 800 } },
  ]);
});

test("Catalogue lists every record, adds a hub record, filters by spoke and opens the whole record", async ({ page }) => {
  const state = await fixture(page); await page.goto("/controller/registry");
  const table = page.getByRole("table", { name: "Catalogue records" });
  await expect(table.getByRole("row")).toHaveCount(4);
  await page.getByRole("button", { name: "Add a record", exact: true }).click();
  await page.getByRole("textbox", { name: "Record name" }).fill("aigp.new-tool");
  await page.getByRole("textbox", { name: "Description" }).fill("A hub tool");
  await page.getByRole("textbox", { name: "Metadata owner" }).fill("aigp");
  await page.getByRole("button", { name: "Create record", exact: true }).click();
  await expect(page.getByRole("button", { name: "Create record", exact: true })).toBeHidden();
  expect(state.mutations.find(item => item.path === "/v1/control/hub-records")?.body).toEqual({ stage: "dev", name: "aigp.new-tool", record_type: "CUSTOM",
    display_name: "", description: "A hub tool", metadata: { owner: "aigp" } });
  await page.getByRole("button", { name: "View pay.agent", exact: true }).click();
  await expect(page.getByRole("dialog", { name: "Record pay.agent" })).toContainText("owner:payments");
  await page.getByRole("button", { name: "Close", exact: true }).click();
  await page.getByRole("tab", { name: "Spoke" }).click();
  // The top bar's "One spoke" segment is also named Spoke: pick the Catalogue's spoke select (a listbox trigger).
  await page.locator('button[aria-haspopup="listbox"]').filter({ hasText: /spoke/i }).last().click();
  await page.getByRole("option", { name: /Retail Banking/ }).click();
  await expect(page.getByRole("table", { name: "Catalogue records" }).getByRole("row")).toHaveCount(2);
  await expect(page.getByRole("button", { name: "View shop.agent", exact: true })).toBeVisible();
});

test("Candidate reviews: one row per use case, and Open checks shows its record changes with one Approve", async ({ page }) => {
  const state = await fixture(page);
  await page.route("**/v1/admin/use-cases", route => route.fulfill({ json: [{ ...useCaseRecord, status: "pending", version: 1 }] }));
  await page.goto("/controller/reviews");
  const rows = page.getByRole("table", { name: "Use cases waiting for approval" }).getByRole("row");
  await expect(rows).toHaveCount(2);
  await expect(rows.nth(1)).toContainText("Record v1");
  await page.getByRole("button", { name: "Open checks of use-case:alpha", exact: true }).click();
  await expect(page.getByRole("group", { name: "Record changes of use-case:alpha" })).toBeVisible();
  await expect(page.getByText("Alpha assistant", { exact: true })).toBeVisible();
  // No kit release decision is offered and nothing is written by opening the checks.
  await expect(page.getByRole("button", { name: "Accept", exact: true })).toHaveCount(0);
  expect(state.mutations.filter(item => !agentReads.includes(item.path))).toEqual([]);
});

test("Candidate reviews: a candidate whose settings digest is approved shows as Approved, with no Approve button", async ({ page }) => {
  await fixture(page);
  const stack = { schema_version: "aigp.console.use-case-stack-artifact.v1", use_case_ref: "use-case:alpha", stack_name: "aigp-alpha", template_ref: "template:alpha", template_digest: digest };
  await page.route("**/v1/admin/use-cases", route => route.fulfill({ json: [{ ...useCaseRecord, status: "approved", version: 1 }] }));
  await page.route("**/v1/control/native/candidates?*", route => route.fulfill({ json: [{ schema_version: "aigp.console.native-candidate.v1", bundle: null, deploy_steps: [], kit: null,
    model_route: null, proposed_controls: {}, rendered_from: null, runtime_target: null, stack_parameters: [], stack_template: null, stack_artifact: stack,
    settings_artifact: { schema_version: "aigp.console.settings-change.v1", use_case_ref: "use-case:alpha", digest, agent_flags: {}, cedar_policies: [], gateway_target: null,
      guardrail_rules: [], model_route: null, rate_limits: [], request_limits: null },
    submitted_at: "2026-12-21T08:00:00Z", submitted_by_name: "Builder", submitted_by_ref: "builder:controlled" }] }));
  await page.route("**/v1/execute/native/onboarding", route => route.fulfill({ json: [{ schema_version: "aigp.console.native-onboarding.v1", onboarded_at: null, commands: [],
    approval: { schema_version: "aigp.console.native-approval.v1", use_case_ref: "use-case:alpha", version: 1, settings_artifact_digest: digest, approved_by_ref: "user:controller",
      approved_by_name: "Controller", approved_at: "2026-12-21T09:00:00Z", audit_ref: "audit:alpha:1", stack_artifact: stack } }] }));
  await page.goto("/controller/reviews");
  const rows = page.getByRole("table", { name: "Use cases waiting for approval" }).getByRole("row");
  await expect(rows.nth(1)).toContainText("Approved v1 by Controller");
  await page.getByRole("button", { name: "Open checks of use-case:alpha", exact: true }).click();
  await expect(page.getByRole("button", { name: "Approve", exact: true })).toHaveCount(0);
});
