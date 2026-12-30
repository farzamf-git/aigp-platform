// Welcome and assistant e2e (mocked API): role-gated destinations, the assistant proposal flow and grouped navigation.
import { parityCapture } from "./parity-capture";
parityCapture();
import { expect, test, type Page } from "@playwright/test";
import seed from "./seed.json" with { type: "json" };

// Strict controlled projections; these tests never invoke a model or AWS.
async function fixture(page: Page, role: "builder" | "observer" | "admin" | "operator" | "identity-admin" | "superuser" = "builder") {
  const calls: { path: string; method: string; body: any }[] = [];
  let fail = false;
  const actions = role === "builder" ? ["build:read", "build:edit", "build:test", "build:submit-ci", "build:nominate", "governance:read", "releases:read"]
    : role === "admin" ? ["control:read", "control:draft", "control:activate", "fleet:read", "releases:read"]
    : role === "operator" ? ["execute:read", "execute:prepare", "execute:approve", "temporal:read", "onboarding:read", "fleet:read", "releases:read"]
    : role === "identity-admin" ? ["identity:read", "settings:read"]
    : role === "superuser" ? ["*"]
    : ["fleet:read", "releases:read"];
  await page.route("**/v1/**", async route => {
    const request = route.request(), url = new URL(request.url()), path = url.pathname;
    const body = request.postData() ? request.postDataJSON() : null;
    calls.push({ path, method: request.method(), body });
    let value: unknown;
    if (path === "/v1/session") value = { subject: `actor:${role}`, actions, scope_refs: ["application:reference", "environment:reference"], action_scope_refs: null,
      console_roles: [role], visible_sections: ["overview", "releases", ...(role === "builder" ? ["build"] : role === "admin" ? ["control", "fleet"] : role === "operator" ? ["execute", "fleet"] : ["fleet"])],
      hardening_profile: "demo" };
    else if (path === "/v1/scopes") value = seed.scopes;
    else if (path === "/v1/spokes") value = [{ spoke_id: "payments", scope_ref: "spoke:payments", display_name: "Payments" }];
    else if (path === "/v1/admin/use-cases") value = [{ use_case: { spoke_ref: "spoke:payments", application_ref: "application:reference" } }];
    else if (path === "/v1/assistant/proposals") {
      if (fail) return route.fulfill({ status: 503, json: { detail: "Assistant unavailable. Ask again." } });
      value = { proposal_ref: "assistant-proposal:controlled", section: body.section, application_ref: body.application_ref,
        source: "guided", model_ref: null, summary: "Review registered choices before applying.", recommendations: ["Retain mandatory gates."],
        proposed_configuration: {}, configuration_format: "json", applies_automatically: false,
        can_apply: role !== "observer" && ["control", "build"].includes(body.section), required_action: role === "observer" ? "build:edit" : null,
        context_digest: "sha256:" + "a".repeat(64), observed_at: new Date().toISOString(), limitation: "Controlled registered-contract guidance." };
    } else if (path === "/v1/operations/dashboard") value = { observed_at: new Date().toISOString(), groups: [], fleet: [], health: [],
      cost_status: "unavailable", model_status: "unavailable", pending_reviews: 0 };
    else if (["/v1/jobs", "/v1/releases", "/v1/execute/fleet", "/v1/build/candidates"].includes(path)) value = [];
    else return route.fulfill({ status: 404, json: { detail: "Unknown controlled route" } });
    return route.fulfill({ json: value });
  });
  return { calls, setFailure: (value: boolean) => { fail = value; } };
}

test("The start page is only the Console assistant chat with the session's tasks; direct routes respect roles", async ({ page }) => {
  const { calls } = await fixture(page);
  await page.goto("/");
  const cabinet = page.getByRole("region", { name: "Console assistant", exact: true });
  await expect(cabinet).toBeVisible();
  // Owner items 5 and 13: no heading, intro, scope label or fixed prompts; tasks follow the builder's permissions.
  await expect(page.getByRole("heading", { name: "Assistant", exact: true })).toHaveCount(0);
  await expect(page.getByRole("navigation", { name: "AIGP destinations" })).toHaveCount(0);
  await expect(cabinet.getByText("Work through the next decision")).toHaveCount(0);
  await expect(cabinet.getByText("Ask about this workspace")).toHaveCount(0);
  await expect(cabinet.getByLabel("Suggested tasks").getByRole("button")).toHaveText(["Start a new build", "Submit my build for checks", "Show the status of my builds"]);
  await cabinet.getByRole("button", { name: "Start a new build", exact: true }).click();
  await expect(cabinet.getByRole("textbox", { name: "What would you like to set up?", exact: true })).toHaveValue("Start a new build");
  expect(calls.some(call => call.path === "/v1/jobs" || call.method !== "GET")).toBe(false);
  await page.goto("/control");
  await expect(page.getByRole("heading", { name: "Access restricted", exact: true })).toBeVisible();
  expect(calls.some(call => call.path.startsWith("/v1/control/"))).toBe(false);
});

test("Use-case search has three modes and shows the whole platform by default", async ({ page }) => {
  await fixture(page);
  await page.goto("/");
  const bar = page.getByLabel("Use case search", { exact: true });
  await expect(bar.getByText("Whole platform", { exact: true }).last()).toBeVisible();
  await expect(page.getByLabel("Use case context", { exact: true })).toContainText("Whole platform");
  await expect(page.getByRole("button", { name: /^Authorized scope/ })).toHaveCount(0);
  const mode = (name: string) => bar.getByText(name, { exact: true }).click();
  await mode("Single use case");
  await expect(page.getByRole("button", { name: /^Authorized scope/ })).toBeVisible();
  await expect(page.getByLabel("Use case context", { exact: true })).toContainText("application:reference");
  await mode("One spoke");
  await expect(page.getByRole("button", { name: /^Select spoke/ })).toBeVisible();
  await expect(page.getByLabel("Use case context", { exact: true })).toContainText("spoke:payments · 1 use case");
});

test("Assistant sends only explicit scope and question, reveals proposal, and performs no apply", async ({ page }) => {
  const { calls } = await fixture(page);
  await page.goto("/");
  // The start page is the Assistant: no separate drawer on it.
  await expect(page.getByRole("button", { name: "Console assistant", exact: true })).toHaveCount(0);
  const cabinet = page.getByRole("region", { name: "Console assistant", exact: true });
  await expect(cabinet).toBeVisible();
  await expect(cabinet.getByRole("button", { name: "Ask assistant", exact: true })).toBeDisabled();
  const input = cabinet.getByRole("textbox", { name: "What would you like to set up?", exact: true });
  await input.fill("Keep mandatory checks and help me choose a runtime.");
  await cabinet.getByRole("button", { name: "Ask assistant", exact: true }).click();
  await expect(cabinet.getByText("Review registered choices before applying.", { exact: true })).toBeVisible();
  await expect(cabinet.getByText("Guided response", { exact: true })).toBeVisible();
  await cabinet.getByRole("button", { name: "Review proposed configuration", exact: true }).click();
  await expect(cabinet).toContainText("This response has not changed any resource.");
  expect(calls.filter(call => call.method !== "GET")).toEqual([{
    path: "/v1/assistant/proposals", method: "POST", body: {
      section: "welcome", application_ref: "application:reference", environment: "environment:reference",
      control_mode: "application",
      system_ref: null,
      control_capability: null,
      message: "Keep mandatory checks and help me choose a runtime.",
    },
  }]);
});

test("Assistant recovery and dashboard context preserve read-only observer authority", async ({ page }) => {
  const { calls, setFailure } = await fixture(page, "observer");
  await page.goto("/dashboard?dashboard=finops");
  await page.getByRole("button", { name: "Console assistant", exact: true }).click();
  await page.getByRole("textbox", { name: "What would you like to set up?", exact: true }).fill("Why is current cost unknown?");
  setFailure(true);
  await page.getByRole("button", { name: "Ask assistant", exact: true }).click();
  await expect(page.getByText("Assistant unavailable. Ask again.", { exact: true })).toBeVisible();
  setFailure(false);
  await page.getByRole("textbox", { name: "What would you like to set up?", exact: true }).fill("Explain the cost observation adapter.");
  await page.getByRole("button", { name: "Ask assistant", exact: true }).click();
  await expect(page.getByText("Review registered choices before applying.", { exact: true })).toBeVisible();
  await expect(page.getByRole("button", { name: "Review in Build", exact: true })).toHaveCount(0);
  expect(calls.filter(call => call.path === "/v1/assistant/proposals").every(call => call.body.section === "finops")).toBe(true);
  expect(calls.some(call => call.method !== "GET" && call.path !== "/v1/assistant/proposals")).toBe(false);
});


test("Grouped navigation exposes only assigned workspaces and Welcome has no operational feeds", async ({ page }) => {
  const { calls } = await fixture(page);
  await page.goto("/");
  const navigation = page.getByRole("navigation", { name: "AIGP workspaces", exact: true });
  await expect(navigation.getByRole("heading", { name: "Start", exact: true })).toBeVisible();
  await expect(navigation.getByRole("heading", { name: "Build", exact: true })).toBeVisible();
  await expect(navigation.getByRole("heading", { name: "Control", exact: true })).toHaveCount(0);
  await expect(navigation).toContainText("Scope: ");
  await expect(navigation.getByRole("link", { name: "Build", exact: true })).toBeVisible();
  await expect(navigation.getByRole("link", { name: "Control", exact: true })).toHaveCount(0);
  await expect(navigation.getByRole("link", { name: "Execute", exact: true })).toHaveCount(0);
  await expect(navigation.getByRole("link", { name: "Console assistant", exact: true })).toHaveAttribute("aria-current", "page");
  await expect(navigation.getByRole("link", { name: "Dashboard", exact: true })).toHaveCount(0);
  await page.goto("/dashboard");
  // Overview opens first; a reader without fleet or execute read gets no observation summary or reads.
  await expect(page.getByRole("navigation", { name: "Dashboards" }).getByRole("link", { name: "Overview", exact: true })).toHaveAttribute("aria-current", "page");
  await expect(page.getByLabel("Fleet observation summary", { exact: true })).toHaveCount(0);
  await expect(page.getByRole("navigation", { name: "Dashboards" }).getByRole("link", { name: "Activities", exact: true })).toBeVisible();
  expect(calls.some(call => ["/v1/jobs", "/v1/operations/dashboard", "/v1/enterprise/retention"].includes(call.path))).toBe(false);
});

// Plan WP CON-2: each persona's left menu lists only its own sections, grouped under the owning persona (B0 shell);
// the super user sees every group. Screenshots are the per-persona evidence.
const ownerMenu = ["Users", "Personas and spokes", "Identity providers", "Settings"];
const controlMenu = ["Universal controls", "Spokes", "Spoke controls", "Catalogue", "Candidate reviews", "History", "Controls in action"];
const executeMenu = ["Dashboard", "Onboarding", "Durable workflows", "Observability", "Human review"];
for (const [role, groups, menu] of [
  ["identity-admin", ["Start", "Owner (platform)"], ["Console assistant", ...ownerMenu]],
  ["admin", ["Start", "Control"], ["Console assistant", ...controlMenu]],
  ["builder", ["Start", "Build"], ["Console assistant", "Build"]],
  ["operator", ["Start", "Execute"], ["Console assistant", ...executeMenu]],
  // Controls in action is listed under Execute when the reader also holds the Execute persona, else under Control.
  ["superuser", ["Start", "Owner (platform)", "Control", "Build", "Execute"], ["Console assistant", ...ownerMenu, ...controlMenu.filter(item => item !== "Controls in action"), "Build",
    "Dashboard", "Onboarding", "Controls in action", "Durable workflows", "Observability", "Human review"]],
] as const) {
  test(`${role} sees only its persona menu, no profile banner and no internal wording`, async ({ page }, testInfo) => {
    await fixture(page, role);
    await page.goto("/");
    await expect(page.getByRole("region", { name: "Console assistant", exact: true })).toBeVisible();
    // Owner item 4: the demo profile banner is gone, even though the session reports a profile.
    await expect(page.getByLabel("Active profile", { exact: true })).toHaveCount(0);
    const navigation = page.getByRole("navigation", { name: "AIGP workspaces", exact: true });
    await expect(navigation.getByRole("heading", { level: 2 })).toHaveText([...groups]);
    await expect(navigation.getByRole("listitem").getByRole("link")).toHaveText([...menu]);
    // The product brand (top bar identity and the menu's brand link) may say AIGP; no other page text may.
    const text = await page.evaluate(selector => {
      const brand = [...document.querySelectorAll<HTMLElement>(selector)], shown = brand.map(item => item.style.display);
      brand.forEach(item => { item.style.display = "none"; });
      const visible = document.body.innerText;
      brand.forEach((item, index) => { item.style.display = shown[index]; });
      return visible;
    }, `#console-header a[href="/"], .enterprise-navigation-brand`);
    expect(text).not.toMatch(/(?<![\w-])aigp(es)?(?![\w-])/i);
    await expect(page.locator(".role-assignments strong")).toHaveText(role === "superuser" ? ["Owner (platform)", "Control", "Build", "Execute", "Super user"] : [groups[1]]);
    // The panel is viewport-tall and scrolls on its own, so a full-page screenshot shows only one panel-height of it:
    // scroll it to the end and prove the last item comes into view.
    const last = navigation.getByRole("listitem").getByRole("link").last();
    await last.scrollIntoViewIfNeeded();
    await expect(last).toBeInViewport();
    await page.screenshot({ path: testInfo.outputPath(`persona-menu-${role}-end.png`) });
    await page.screenshot({ path: testInfo.outputPath(`persona-menu-${role}.png`), fullPage: true });
  });
}

// Live bug 28 Dec: the owner's five console-* groups, live scope shapes, and a remembered use-case environment scope
// (a child of the application). The menu still lists every section the grants allow.
test("the five console groups see every section with a remembered environment scope", async ({ page }) => {
  await fixture(page, "superuser");
  const roles = ["admin", "builder", "identity-admin", "operator", "superuser"];
  const app = "application:simple-rag", env = "application-environment:simple-rag-demo";
  const grants: Record<string, string[]> = {
    "control:read": [app, "hub:demo"], "control:activate": [app, "hub:demo"], "fleet:read": [app, "hub:demo"], "build:read": [app, "hub:demo"],
    "execute:read": [app, "hub:demo"], "onboarding:read": [app, "hub:demo"], "temporal:read": [app, "hub:demo"], "execute:resilience": [app],
    "identity:read": [], "settings:read": [], "releases:read": [app, "hub:demo"],
  };
  await page.route("**/v1/session", route => route.fulfill({ json: { subject: "actor:owner", actions: Object.keys(grants), scope_refs: [app, "hub:demo"],
    action_scope_refs: grants, console_roles: roles, visible_sections: ["overview", "releases", "control", "build", "execute", "fleet"], hardening_profile: "demo" } }));
  const domain = "security-domain:aigp-console";
  await page.route("**/v1/scopes", route => route.fulfill({ json: [
    { scope_type: "application", safe_ref: env, display_name: "simple-rag in environment:demo", parent_ref: app, security_domain_ref: domain, environment: "environment:demo" },
    { scope_type: "application", safe_ref: app, display_name: "simple-rag", parent_ref: null, security_domain_ref: domain, environment: null },
    { scope_type: "organisation", safe_ref: "hub:demo", display_name: "AIGP demo hub", parent_ref: null, security_domain_ref: domain, environment: null },
  ] }));
  await page.addInitScript(ref => sessionStorage.setItem("aigp.console.scope", ref), env);
  await page.goto("/");
  const navigation = page.getByRole("navigation", { name: "AIGP workspaces", exact: true });
  await expect(navigation.getByRole("listitem").getByRole("link")).toHaveText(["Console assistant", ...ownerMenu,
    ...controlMenu.filter(item => item !== "Controls in action"), "Build", ...executeMenu.slice(0, 2), "Controls in action", ...executeMenu.slice(2)]);
});
