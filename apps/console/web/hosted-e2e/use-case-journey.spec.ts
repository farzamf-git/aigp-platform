// W5c: one use case's journey on the hosted Console, through the UI only (Build, Control, Execute, Check it's live).
// Each persona signs in with its own account and only clicks: Create use case makes the Gateway caller client, and the
// Console deploys the approved stack as the executor role. A screenshot per step goes to build/use-case-journey/.
//   AIGP_CONSOLE_URL            the hosted Console (https)
//   AIGP_JOURNEY_PERSONAS_FILE  JSON {"builder"|"controller"|"executor": {"username", "password_file"}}
//   AIGP_JOURNEY_KIT_DIR        the kit checkout the Builder's files (template, parameters, code zip, documents) come from
//   AIGP_JOURNEY_KIT_FILE       JSON: the use case's New use case fields, needs and kit file paths (see journeyKit)
// The executor's shell (AWS_PROFILE / AWS_CONFIG_FILE) is the caller's; this spec adds no credentials.
import { test, expect, type Browser, type Locator, type Page } from "@playwright/test";
import { mkdirSync, readFileSync } from "node:fs";
import { resolve } from "node:path";
import { fileURLToPath } from "node:url";

type Persona = { username: string; password_file: string };
type Kit = {
  use_case_id: string; display_name: string; owner: string; classification: string; repository: string; commit: string;
  path: string; generator: string; runtime_target: string; environment: string; groups: string; reason: string;
  stack_name: string; template: string; parameters: string; code_zip: string; documents: string[];
  needs: { tools: string; models: string; max_tokens: string; rpm: string; tpm: string; target: string; model_target?: string };
  // The model route of New build: suggested as new on the first run, the existing hub route with these values on a rerun.
  model_route?: { model_id: string; max_tokens: number };
  hub: { rpm: number; tpm: number; budget: number; tools: string[] };
  spoke: { id: string; name: string; hub_scope: string; owner: string; rpm: number; tpm: number; budget: number };
};
const personasFile = process.env.AIGP_JOURNEY_PERSONAS_FILE, kitFile = process.env.AIGP_JOURNEY_KIT_FILE;
const kitDir = process.env.AIGP_JOURNEY_KIT_DIR ?? "";
const shots = fileURLToPath(new URL("../../../../build/use-case-journey/", import.meta.url));

function personas(): Record<"builder" | "controller" | "executor", Persona> { return JSON.parse(readFileSync(personasFile!, "utf8")); }
function journeyKit(): Kit { return JSON.parse(readFileSync(kitFile!, "utf8")); }

async function signIn(browser: Browser, persona: Persona, scope?: string): Promise<Page> {
  const page = await (await browser.newContext({ baseURL: process.env.AIGP_CONSOLE_URL, viewport: { width: 1500, height: 1000 } })).newPage();
  if (scope) await page.addInitScript(ref => sessionStorage.setItem("aigp.console.scope", ref), scope);
  // Open every box by default (the reader's "Expand all" choice), so the journey reaches content shown collapsed.
  await page.addInitScript(() => sessionStorage.setItem("aigp.console.boxes", "expanded"));
  await page.goto("/");
  await page.getByRole("button", { name: "Sign in", exact: true }).click();
  await page.locator('input[name="username"]:visible').fill(persona.username);
  await page.locator('input[name="password"]:visible').fill(readFileSync(persona.password_file, "utf8").trim());
  await page.locator('input[name="signInSubmitButton"]:visible, button[type="submit"]:visible').first().click();
  await expect(page.getByRole("button", { name: /^Account menu / })).toBeVisible({ timeout: 60_000 });
  return page;
}

let step = 0;
async function shot(page: Page, name: string) {
  mkdirSync(shots, { recursive: true });
  await page.screenshot({ path: resolve(shots, `${String(++step).padStart(2, "0")}-${name}.png`), fullPage: true });
}

// Ask the agent's reply: the element labelled "Agent answer" carries the raw reply as JSON in data-json.
async function replyOf(answer: Locator): Promise<Record<string, any>> {  // the reply as the agent gave it
  return JSON.parse((await answer.getAttribute("data-json")) ?? "{}");
}

async function select(page: Page, label: string, option: string) {
  // A Cloudscape select's trigger: its accessible name starts with the label (a segment button may share the label).
  await page.locator('button[aria-haspopup="listbox"]').and(page.getByRole("button", { name: new RegExp(`^${label} `) })).click();
  await page.getByRole("option").filter({ hasText: option }).first().click();
}

// Not serial: a failed test is recorded and the next one still runs, so one live run finds every failure.
test.describe.configure({ mode: "default" });
test.skip(!personasFile || !kitFile || !kitDir || !process.env.AIGP_CONSOLE_URL?.startsWith("https://"),
  "The use-case journey needs AIGP_CONSOLE_URL, AIGP_JOURNEY_PERSONAS_FILE, AIGP_JOURNEY_KIT_FILE and AIGP_JOURNEY_KIT_DIR");
test.setTimeout(3 * 60 * 60_000);

// File order is run order (one worker): the clean start and hub v1 run before the journey creates anything.

// Every Console view, as each persona sees it, must show the onboarded use case with live values: "unavailable",
// sample or zero values fail the view, except where no traffic exists yet. Each view records PASS, FAIL or UNKNOWN
// with its reason and a screenshot; a failed view fails the test at the end (soft), after every view ran.
type View = { persona: "builder" | "controller" | "executor"; name: string; path: string; emptyIsUnknown?: boolean;
  costPending?: boolean };
const VIEWS: View[] = [
  { persona: "executor", name: "dashboard-use-cases", path: "/dashboard?dashboard=usecases" },
  { persona: "executor", name: "dashboard-health", path: "/dashboard?dashboard=health" },
  // Spend evidence shows "unavailable" until priced usage carries the cost tag (Cost Explorer lags about a day).
  { persona: "executor", name: "dashboard-finops", path: "/dashboard?dashboard=finops", costPending: true },
  { persona: "executor", name: "dashboard-fleet", path: "/dashboard?dashboard=fleet" },
  { persona: "executor", name: "controls-in-action", path: "/dashboard?tab=controls" },
  { persona: "executor", name: "observability", path: "/observability" },
  { persona: "executor", name: "human-review", path: "/hitl", emptyIsUnknown: true },  // no review yet: UNKNOWN
  { persona: "executor", name: "onboarding", path: "/onboarding" },
  { persona: "controller", name: "universal-controls", path: "/controller/universal" },
  { persona: "controller", name: "spoke-controls", path: "/controller/spokes" },
  { persona: "controller", name: "history", path: "/controller/overview" },
  { persona: "controller", name: "registry", path: "/controller/registry" },
  { persona: "controller", name: "controls-in-action", path: "/dashboard?tab=controls" },
  { persona: "controller", name: "candidate-reviews", path: "/controller/reviews" },
  { persona: "controller", name: "dashboard-use-cases", path: "/dashboard?dashboard=usecases" },
  { persona: "builder", name: "build", path: "/build" },
  { persona: "builder", name: "dashboard-use-cases", path: "/dashboard?dashboard=usecases" },
];

async function judge(page: Page, useCaseId: string, costPending = false): Promise<{ status: "PASS" | "FAIL" | "UNKNOWN"; reason: string }> {
  const text = await page.locator("main").innerText();
  const unavailable = text.split("\n").filter(line => /unavailable|not on this api|not built yet|sample/i.test(line)
    && !(costPending && line.trim() === "unavailable"));  // a spend category's own status, not a failed read
  if (unavailable.length) return { status: "FAIL", reason: unavailable.slice(0, 3).join(" | ").slice(0, 500) };
  if (/access restricted|does not exist/i.test(text)) return { status: "FAIL", reason: text.slice(0, 200) };
  return text.includes(useCaseId) ? { status: "PASS", reason: `shows ${useCaseId}` } : { status: "UNKNOWN", reason: `${useCaseId} is not on this view` };
}

// Clean start (before the journey, after delete-use-case): no Console view names the use case, so the journey is a
// brand-new onboarding. Each view records PASS (absent) or FAIL with the line that names it, and a screenshot.
test("clean start: no Console view shows the use case", async ({ browser }) => {
  const people = personas(), kit = journeyKit();
  const pages: Partial<Record<View["persona"], Page>> = {};
  for (const view of VIEWS) {
    const page = pages[view.persona] ??= await signIn(browser, people[view.persona]);
    await page.goto(view.path);
    await page.waitForLoadState("networkidle").catch(() => undefined);
    await page.waitForTimeout(5_000);
    await shot(page, `clean-${view.persona}-${view.name}`);
    const named = (await page.locator("main").innerText()).split("\n").filter(line => line.includes(kit.use_case_id));
    test.info().annotations.push({ type: "clean-view", description: JSON.stringify({ view: view.name, persona: view.persona,
      status: named.length ? "FAIL" : "PASS", reason: named.slice(0, 2).join(" | ") || `no ${kit.use_case_id}` }) });
    expect.soft(named, `${view.persona} ${view.name} still names ${kit.use_case_id}`).toEqual([]);
  }
});

// Hub v1 and the spoke, then proof the controls work (owner 24 Dec). A save is the approval: the Console applies each
// member use case's settings as the executor. Each check is PASS, FAIL or UNKNOWN; a FAIL fails at the end (soft).
function record(check: string, status: "PASS" | "FAIL" | "UNKNOWN", reason: string) {
  test.info().annotations.push({ type: "check", description: JSON.stringify({ check, status, reason }) });
  expect.soft(status === "FAIL" ? "FAIL" : "ok", `${check}: ${reason}`).toBe("ok");
}

// One save at one level: open a control box, its Edit screen (every box at that level on one screen), fill the fields,
// save. Boxes with no fields fold into one "N more boxes, none set" line: expand it first when it shows.
// The values already equal the target: the store holds them, so the save counts as applied.
const UNCHANGED = "unchanged: the values already equal the target";
async function saveLevel(page: Page, level: "hub" | "spoke", box: string, values: Record<string, unknown>, reason: string) {
  const map = page.getByLabel("Control boxes");
  await expect(map).toBeVisible({ timeout: 60_000 });
  const more = page.getByRole("button", { name: /^\d+ more boxes, none set$/ });
  const target = map.or(page.getByRole("group", { name: "Boxes with no fields" })).getByRole("button", { name: new RegExp(`^${box}`) }).first();
  // Wait until the box shows or the folded line that holds it does, then expand the line only when the box is hidden.
  await expect.poll(async () => await target.isVisible() || await more.isVisible()).toBe(true);
  const folded = !(await target.isVisible()) && (await more.getAttribute("aria-expanded")) !== "true";
  if (folded) await more.click();
  await target.click();
  await page.getByRole("button", { name: level === "hub" ? "Edit controls" : "Edit spoke values", exact: true }).click();
  const dialog = page.getByRole("dialog");
  for (const [field, value] of Object.entries(values))
    await dialog.getByRole("textbox", { name: `${field} ${level} value`, exact: true }).fill(JSON.stringify(value));
  await dialog.getByRole("textbox").last().fill(reason);
  const save = dialog.getByRole("button", { name: "Save", exact: true });
  if (await save.isDisabled()) {  // the values already equal the target: nothing to save (the store holds them)
    await page.keyboard.press("Escape");
    return UNCHANGED;
  }
  await save.click();
  await expect(dialog.getByText(/^(Saved as .* control set v\d+|Refused)$/)).toBeVisible({ timeout: 120_000 });
  // The result, not the form: the one-screen edit lists every box and level first, so the first 900 characters
  // never reached "<use case>: pending" (live 25 Dec: saved v18 read as not applied).
  const all = await dialog.innerText(), at = all.search(/Saved as .* control set v\d+|Refused/);
  const text = all.slice(Math.max(0, at), Math.max(0, at) + 900);
  await page.keyboard.press("Escape");
  return text;
}

test("hub v1 and the spoke, before the use case exists", async ({ browser }) => {
  const people = personas(), kit = journeyKit(), spokeRef = `spoke:${kit.spoke.id}`;
  const controller = await signIn(browser, people.controller);
  await controller.goto("/controller/spoke-list");
  await expect(controller.getByRole("table", { name: "Spokes" })).toBeVisible({ timeout: 60_000 });
  if (!(await controller.getByRole("table", { name: "Spokes" }).innerText()).includes(spokeRef)) {
    await controller.getByRole("tab", { name: "New spoke", exact: true }).click();
    for (const [label, value] of [["Spoke ID", kit.spoke.id], ["Display name", kit.spoke.name], ["Hub", kit.spoke.hub_scope], ["Owner group", kit.spoke.owner]])
      await controller.getByRole("textbox", { name: `New spoke ${label}`, exact: true }).fill(value);
    await controller.getByRole("button", { name: "Create spoke", exact: true }).click();
    await expect(controller.getByText(`Created ${spokeRef}.`)).toBeVisible({ timeout: 60_000 });
  }
  record("new spoke", "PASS", `${spokeRef} is listed`);

  // The hub control set is seeded first (demo_console.py seed-hub, the owner's live order: Console stack, seed,
  // hub-publish, up), so it already holds every hub field; this save adds the renderer's four values on top as the
  // next hub control-set version (any vN), and the seeded fields stay.
  await controller.goto("/controller/universal");
  const hub = await saveLevel(controller, "hub", "Rate limits", { "rate.rpm": kit.hub.rpm, "rate.tpm": kit.hub.tpm,
    "tools.allowed": kit.hub.tools, "budget.monthly_use_case_usd": kit.hub.budget }, "Hub v1: RPM, TPM, tools and budget");
  record("hub v1 (one save)", hub === UNCHANGED || /Saved as hub control set v\d+/.test(hub) ? "PASS" : "FAIL", hub);

  const spokeSave = async (box: string, values: Record<string, unknown>, reason: string) => {
    await controller.goto("/controller/spokes");
    await controller.getByRole("button", { name: /Spoke to edit/ }).click();
    await controller.getByRole("option").filter({ hasText: spokeRef }).first().click();
    return saveLevel(controller, "spoke", box, values, reason);
  };
  // One save for the spoke: every box is on one Edit screen, so RPM, TPM, tools and budget go in one version.
  const saved = await spokeSave("Rate limits", { "rate.rpm": kit.spoke.rpm, "rate.tpm": kit.spoke.tpm, "tools.allowed": kit.hub.tools,
    "budget.monthly_use_case_usd": kit.spoke.budget }, `${kit.spoke.name}: RPM, TPM, tools and budget`);
  record("spoke (one save)", saved === UNCHANGED || /Saved as spoke control set v\d+/.test(saved) ? "PASS" : "FAIL", saved);
  const looser = await spokeSave("Rate limits", { "rate.rpm": kit.hub.rpm * 2 }, "enforcement check: above the hub");
  record("tighten-only", /Refused/.test(looser) && /only tighten/.test(looser) && /is looser than/.test(looser) ? "PASS" : "FAIL", looser);
  // A field outside the renderer's four: a spoke keeps logs longer than the hub (a minimum: higher is tighter), and
  // a shorter retention is refused. The use case's stack takes the value in effect at deploy (LogRetentionDays).
  const longer = await spokeSave("Observability", { "observability.retention_days": 30 }, `${kit.spoke.name}: keep logs 30 days`);
  record("spoke tightens retention", longer === UNCHANGED || /Saved as spoke control set v\d+/.test(longer) ? "PASS" : "FAIL", longer);
  const shorter = await spokeSave("Observability", { "observability.retention_days": 1 }, "enforcement check: below the hub");
  record("retention tighten-only", /Refused/.test(shorter) && /is looser than/.test(shorter) ? "PASS" : "FAIL", shorter);
});

// The later tests need the journey's result: the use case onboarded (Execute ran). The Controller's Native use cases
// table (Controls in action) lists every approved native use case; without an Onboarded row the test is skipped.
async function skipUnlessOnboarded(browser: Browser, useCaseRef: string) {
  const page = await signIn(browser, personas().controller);
  await page.goto("/dashboard?tab=controls");
  const table = page.getByRole("table", { name: "Native use cases" });
  await expect(table).toBeVisible({ timeout: 60_000 });
  const rows = table.getByRole("row").filter({ hasText: useCaseRef }).filter({ hasText: "Onboarded" });
  await expect.poll(() => rows.count(), { timeout: 30_000 }).toBeGreaterThan(0).catch(() => undefined);
  const found = await rows.count() > 0;
  await page.context().close();
  test.skip(!found, `precondition: no onboarded use case (${useCaseRef} has no Onboarded row in Native use cases)`);
}

test("a use case goes from Build > New use case to live, through the Console UI only", async ({ browser }) => {
  const people = personas(), kit = journeyKit();
  const useCaseRef = `use-case:${kit.use_case_id}`, applicationRef = `application:${kit.use_case_id}`;
  // AIGP_JOURNEY_START=3, 4, 5 or 6 resumes at Build, the Controller's candidate review, Execute, or Execute with
  // the stack already deployed (Verify only) (the earlier steps already ran on the hosted Console).
  const start = Number(process.env.AIGP_JOURNEY_START ?? "1");

  if (start <= 1) {
  // 1. Builder: New use case (Create use case also makes its Gateway caller client).
  const builder = await signIn(browser, people.builder);
  await builder.goto("/build");
  await builder.getByRole("button", { name: "New build", exact: true }).click();
  // Item 20: Spoke first; the ID is made from the Name; classification and environment are drop-downs; the groups and
  // the settings generator are derived.
  await select(builder, "Use case", "Create a new use case");
  await select(builder, "Spoke", `spoke:${kit.spoke.id}`);  // required: the kit's spoke (Controller made it)
  await builder.getByRole("textbox", { name: "Name", exact: true }).fill(kit.display_name);
  await builder.getByRole("textbox", { name: "Owner", exact: true }).fill(kit.owner);
  await select(builder, "Data classification", kit.classification.replace(/^classification:/, ""));
  await select(builder, "Environment", kit.environment);
  const fields: [string, string][] = [["Kit repository", kit.repository], ["Kit commit", kit.commit], ["Kit path", kit.path],
    ["Runtime target", kit.runtime_target], ["Reason", kit.reason]];
  for (const [label, value] of fields) await builder.getByRole("textbox", { name: label, exact: true }).fill(value);
  await shot(builder, "builder-new-use-case");
  await builder.getByRole("button", { name: "Create use case", exact: true }).click();
  await expect(builder.getByText(`Drafted ${kit.display_name}`)).toBeVisible();
  await shot(builder, "builder-use-case-drafted");

  // 2. No separate record approval: the Controller approves the record with the candidate (step 4).
  }

  if (start <= 3) {
  // 3. Builder: define the build (stack, template, deploy steps, needs, model route), preview, submit both artifacts.
  // Name and Owner are read-only: they come from the use-case record (still pending: its drafter builds on it).
  const build = await signIn(browser, people.builder, applicationRef);
  await build.goto("/build");
  await build.getByRole("button", { name: "New build", exact: true }).click();
  await select(build, "Use case", kit.display_name);
  await build.getByRole("textbox", { name: "Stack name", exact: true }).fill(kit.stack_name);
  await build.getByLabel("CloudFormation template").setInputFiles(resolve(kitDir, kit.template));
  await build.getByLabel("Stack parameters").setInputFiles(resolve(kitDir, kit.parameters));
  await build.getByLabel("Code zip").setInputFiles(resolve(kitDir, kit.code_zip));
  await build.getByLabel("Documents").setInputFiles(kit.documents.map(item => resolve(kitDir, item)));
  // Target, Tools and Models are read from the template and the route; the limits are pre-filled and only tighten.
  const needs: [string, string][] = [["max_tokens", kit.needs.max_tokens], ["RPM", kit.needs.rpm], ["TPM", kit.needs.tpm]];
  for (const [label, value] of needs) await build.getByRole("textbox", { name: label, exact: true }).fill(value);
  const route = kit.model_route;
  if (!route?.model_id || !Number.isInteger(route.max_tokens))
    throw new Error(`${kitFile} needs "model_route": {"model_id": "<model ID>", "max_tokens": <whole number>} for New build's model route`);
  const routePicker = build.locator('button[aria-haspopup="listbox"]').and(build.getByRole("button", { name: /Route / }));
  await expect(routePicker).not.toContainText("Loading routes", { timeout: 60_000 });
  await routePicker.click();
  const existing = build.getByRole("option").filter({ hasText: `${route.model_id} · max tokens ${route.max_tokens}` });
  if (await existing.count()) await existing.first().click();  // a rerun: the route is already in the hub list
  else {
    await build.getByRole("option").filter({ hasText: "+ Suggest a new route" }).first().click();
    await select(build, "Model ID", route.model_id);
    await build.getByRole("textbox", { name: "Route max tokens", exact: true }).fill(String(route.max_tokens));
  }
  await build.getByRole("button", { name: "Next", exact: true }).click();  // step 2 done: the check runs
  await build.getByRole("tab", { name: /^Rendered Cedar/ }).click();
  await expect(build.getByText("Candidate artifacts")).toBeVisible({ timeout: 60_000 });
  await expect(build.getByText("No hub or spoke forbid or cap denies a declared need.")).toBeVisible();
  await shot(build, "builder-preview");
  await build.getByRole("button", { name: "Next", exact: true }).click();  // step 3 done: Submit opens
  await build.getByText("UAT passed", { exact: false }).first().click();
  // Submit uploads the code zip (about 40 MB) to the bundle bucket first, then submits: on a home uplink that
  // takes minutes (24 Dec: the PUT was still running after 60 s), so wait for the upload, not a fixed minute.
  const submit = build.getByRole("button", { name: "Submit both artifacts", exact: true });
  await expect(submit).toBeEnabled({ timeout: 5 * 60_000 });
  await submit.click();
  await expect(build.getByText("Candidate submitted")).toBeVisible({ timeout: 15 * 60_000 });
  await shot(build, "builder-submitted");
  }

  if (start <= 4) {
  // 4. Controller (not the Builder): read the pending record, the checks and the agent panel, approve once: both
  // digests and the record, one audited action.
  const controller = await signIn(browser, people.controller);
  await controller.goto("/controller/reviews");
  await controller.getByRole("button", { name: `Open checks of ${useCaseRef}`, exact: true }).click({ timeout: 60_000 });  // one row per use case
  const rows = controller.getByRole("table", { name: "Candidate check rows" });
  await expect(rows).toBeVisible({ timeout: 60_000 });
  await expect(rows.getByRole("row").filter({ hasText: "observability" })).toContainText("PASS");
  await expect(controller.getByText("No row fails")).toBeVisible();
  await expect(controller.getByText("AI agent").first()).toBeVisible();
  // The model route sentence: pre-approved (already in the hub list) or new (approved with this candidate).
  await expect(controller.getByText(/^Model route .+ is (pre-approved|new):/)).toBeVisible();
  await controller.getByRole("textbox", { name: "Native approval reason", exact: true }).fill(`Approve ${kit.display_name}: every check row passes`);
  await shot(controller, "controller-checks");
  await controller.getByRole("button", { name: "Approve", exact: true }).click();
  await expect(controller.getByText(/^Approved v\d+$/)).toBeVisible({ timeout: 60_000 });
  await shot(controller, "controller-approved");
  }

  // 5. Executor, clicks only: Create change set (the Console creates it from the approved template as the executor),
  // review it, then Execute and verify (execute, the stack settles, the settings run, Check it's live), one question
  // through the Gateway, and Check it's live re-runs itself until telemetry arrives.
  const executor = await signIn(browser, people.executor, applicationRef);
  // The approval grants the record's groups the use case; each Console API instance re-reads the approved records
  // every 45 s (use_case_registry.RecordReader), and the session and scopes are read at page load. So reload until
  // the grant shows, within that bound plus a margin (live 24 Dec: the grant came 58 s after the approval).
  const deploy = executor.getByRole("list", { name: `Deploy steps ${useCaseRef}` });
  await expect(async () => {
    await executor.goto("/onboarding");
    await expect(deploy).toBeVisible({ timeout: 15_000 });
  }).toPass({ timeout: 120_000, intervals: [5_000] });
  await shot(executor, "executor-onboarding");
  if (start <= 5) {
  await executor.getByRole("button", { name: "Create change set", exact: true }).click();
  // The use case's own profile on its route first (and a new route with it): every first deploy starts one
  // routes-stack update, and Create change set polls every 10 s, up
  // to 20 min, then re-reads the change set every 5 s, up to 10 min, until CREATE_COMPLETE (createChangeSetThrough).
  // Wait for both bounds, not 2 min.
  await expect(executor.getByRole("group", { name: "Stack resources" })).toBeVisible({ timeout: 31 * 60_000 });  // the deploy view tiles
  await shot(executor, "executor-change-set");
  }
  // After a rerun (start 6) the stack is deployed and the Settings run node offers Run settings artifact: the settings run and Check it's live.
  await executor.getByRole("button", { name: /^(Approve and deploy|Run settings artifact)$/ }).click();
  if (start <= 5) {
  const stack = executor.getByLabel("Stack status");
  await expect(stack).toHaveText(/^(CREATE|UPDATE)_COMPLETE$|FAILED|ROLLBACK/, { timeout: 60 * 60_000 });
  await shot(executor, "executor-deployed");
  await expect(stack, await executor.locator("main").innerText()).toHaveText(/^(CREATE|UPDATE)_COMPLETE$/);
  }
  // Every step passed when Check it's live ran (its table shows the rows that did not pass; passed ones are collapsed).
  const steps = executor.getByRole("list", { name: "Execute flow steps" });
  const checked = executor.getByRole("table", { name: "Native Check it's live rows" });
  // A failed step stops the chain before Check it's live: report the steps as the Console shows them.
  await expect(checked).toBeVisible({ timeout: 20 * 60_000 }).catch(async error => {
    throw new Error(`Execute and verify stopped: ${await steps.innerText().catch(() => "no steps shown")}`, { cause: error });
  });
  await shot(executor, "executor-verified");
  await executor.getByRole("textbox", { name: "Question for the agent", exact: true }).fill("When does the Harbour Lane office open?");
  await executor.getByRole("button", { name: "Try a question", exact: true }).click();
  const answer = executor.getByLabel("Agent answer", { exact: true });
  await expect(answer).toBeVisible({ timeout: 120_000 });
  await shot(executor, "executor-answer");
  const reply = await replyOf(answer);
  expect(reply.outcome, "one question through the Gateway, answered from the knowledge base").toBe("answered");
  expect(reply.citations.length).toBeGreaterThan(0);
  test.info().annotations.push({ type: "gateway-answer", description: String(reply.answer) });
  if (kit.needs.model_target) {
    // The cap check: the model call goes through the use case's inference target, so a max_tokens above the use
    // case's cap is a Gateway deny shown in the answer; a normal question still answers.
    const over = String(Number(kit.needs.max_tokens) * 2);
    await executor.getByRole("textbox", { name: "max_tokens for this question", exact: true }).fill(over);
    await executor.getByRole("button", { name: "Try a question", exact: true }).click();
    await expect.poll(async () => ((await answer.getAttribute("data-json")) ?? "").includes("model_call_refused"), { timeout: 120_000 }).toBe(true);
    await shot(executor, "executor-cap-denied");
    const denied = await replyOf(answer);
    expect(denied.status, `max_tokens ${over} over the cap ${kit.needs.max_tokens}: ${denied.detail}`).toBe(403);
    await executor.getByRole("textbox", { name: "max_tokens for this question", exact: true }).fill("");
    await executor.getByRole("button", { name: "Try a question", exact: true }).click();
    await expect.poll(async () => (await replyOf(answer)).outcome, { timeout: 120_000 }).toBe("answered");
  }
  // Telemetry arrives a few minutes after the first call; while only telemetry is UNKNOWN, Check it's live re-runs
  // itself every 60 s for up to 30 min. Cost UNKNOWN is a warning, so a live result may still say cost is pending.
  await expect(executor.getByText(/^Live: every row passed/)).toBeVisible({ timeout: 31 * 60_000 });
  // The model route's cap: a call above max_tokens on the route is denied (a passed row, under Passed checks).
  await executor.getByText(/^Passed checks \(\d+\)$/).click();
  await expect(executor.getByRole("table", { name: "Passed Check it's live rows" }).getByRole("row")
    .filter({ hasText: "A call above max_tokens on the use case's model route is denied" })).toContainText("PASS");
  await shot(executor, "executor-live");
});

test("every Console view shows the onboarded use case live, then pause and resume", async ({ browser }) => {
  const people = personas(), kit = journeyKit();
  const useCaseRef = `use-case:${kit.use_case_id}`, applicationRef = `application:${kit.use_case_id}`;
  await skipUnlessOnboarded(browser, useCaseRef);
  const pages: Partial<Record<View["persona"], Page>> = {};
  for (const view of VIEWS) {
    const page = pages[view.persona] ??= await signIn(browser, people[view.persona], view.persona === "controller" ? undefined : applicationRef);
    await page.goto(view.path);
    await page.waitForLoadState("networkidle").catch(() => undefined);
    await page.waitForTimeout(5_000);  // live reads settle (each read shows its own loading state until then)
    await shot(page, `view-${view.persona}-${view.name}`);
    const result = await judge(page, kit.use_case_id, view.costPending);
    test.info().annotations.push({ type: "view", description: JSON.stringify({ view: view.name, persona: view.persona, ...result }) });
    expect.soft(view.emptyIsUnknown && result.status === "UNKNOWN" ? "PASS" : result.status, `${view.persona} ${view.name}: ${result.reason}`).toBe("PASS");
  }
  // Pause (Executor) reads back Paused; Resume (Controller) reads back Running.
  const executor = pages.executor!, controller = pages.controller!;
  await executor.goto("/dashboard?tab=controls");
  await executor.getByRole("button", { name: `Pause ${useCaseRef} (native)`, exact: true }).click();
  await expect(executor.getByText(/^Paused \(forbid /)).toBeVisible({ timeout: 5 * 60_000 });
  await shot(executor, "paused");
  await controller.goto("/dashboard?tab=controls");
  await controller.getByRole("button", { name: `Resume ${useCaseRef} (native)`, exact: true }).click();
  await executor.reload();
  await expect(executor.getByRole("table", { name: "Native use cases" }).getByText("Running")).toBeVisible({ timeout: 5 * 60_000 });
  await shot(executor, "resumed");
});

test("the spoke's controls enforce on the onboarded use case", async ({ browser }) => {
  const people = personas(), kit = journeyKit(), useCaseRef = `use-case:${kit.use_case_id}`, applicationRef = `application:${kit.use_case_id}`;
  await skipUnlessOnboarded(browser, useCaseRef);
  const controller = await signIn(browser, people.controller, applicationRef);
  const executor = await signIn(browser, people.executor, applicationRef);
  // A spoke save applies directly; it counts once Live on the Gateway reads the new value back (a rate entry, or
  // the use case's permit gone or back), then the Gateway's minute window turns over. The live tables load after the
  // page (live W5c: reading right after goto saw the loading state and never the value), so wait for them first.
  let changed = false;  // a spoke save went through, so the finally block restores the spoke's own values
  const liveText = async () => {
    await controller.goto("/controller/spokes");
    const tables = [controller.getByRole("table", { name: "Live rate limits" }), controller.getByRole("table", { name: "Live Cedar policies" })];
    for (const table of tables) await expect(table).toBeVisible({ timeout: 60_000 });
    return (await Promise.all(tables.map(table => table.innerText()))).join("\n");
  };
  const spokeSave = async (box: string, values: Record<string, unknown>, reason: string, live: (text: string) => boolean) => {
    await controller.goto("/controller/spokes");
    const text = await saveLevel(controller, "spoke", box, values, reason);
    if (text !== UNCHANGED) changed = true;
    // Unchanged: the spoke already holds these values (a rerun after a failed one); the live readback still decides.
    const applied = text === UNCHANGED || text.includes(`${useCaseRef}: pending`) || text.includes(`${useCaseRef}: effective`);
    if (applied) await expect.poll(async () => live(await liveText()), { timeout: 10 * 60_000, intervals: [15_000] }).toBe(true);
    if (applied) await controller.waitForTimeout(61_000);
    return { applied, text };
  };
  const rpm = (value: number) => (text: string) => text.includes(`: ${value} requests per 60 s`);
  const permit = (present: boolean) => (text: string) => text.includes(`aigp_usecase_${kit.use_case_id.replace(/-/g, "_")}_permit`) === present;
  async function ask(reload = true): Promise<{ outcome?: string; status?: number; detail?: string }> {
    if (reload) await executor.goto("/onboarding");
    await executor.getByRole("textbox", { name: "Question for the agent", exact: true }).fill("When does the Harbour Lane office open?");
    const button = executor.getByRole("button", { name: "Try a question", exact: true });
    await button.click();
    // The button is disabled while the call runs: wait for it, so a repeat ask never reads the previous answer.
    await expect(button).toBeDisabled({ timeout: 5_000 }).catch(() => undefined);
    await expect(button).toBeEnabled({ timeout: 120_000 });
    const answer = executor.getByLabel("Agent answer", { exact: true });
    await expect(answer).toBeVisible({ timeout: 120_000 });
    return replyOf(answer);
  }

  try {
  // 1 RPM (rates under 1 per second are approximate, agentcore-facts 3a): ten quick questions inside one minute.
  const low = await spokeSave("Rate limits", { "rate.rpm": 1, "rate.tpm": kit.spoke.tpm }, "enforcement check: 1 RPM", rpm(1));
  // Below 1 rps the Gateway enforces approximately and a rate change can take over a minute to apply (live W5c:
  // ten asks in the first minute all answered), so keep asking, without a reload, until the first 429 or 4 minutes.
  const answers = [], started = Date.now();
  while (Date.now() - started < 4 * 60_000) {
    const reply = await ask(answers.length === 0);
    answers.push(reply);
    if (reply.status === 429) break;
  }
  const throttled = answers.at(-1)?.status === 429, seconds = Math.round((Date.now() - started) / 1000);
  record("rate-limit", low.applied && throttled ? "PASS" : "FAIL", `${low.applied ? "applied" : low.text}; ${throttled
    ? `first 429 after ${seconds} s and ${answers.length} asks` : `no 429 in ${seconds} s and ${answers.length} asks`}`);
  const up = await spokeSave("Rate limits", { "rate.rpm": kit.spoke.rpm, "rate.tpm": kit.spoke.tpm }, "restore the spoke RPM", rpm(kit.spoke.rpm));
  // A loosened Gateway value takes over 60 s to apply (agentcore-facts 3a): ask until answered, at most 4 min.
  const answered = async () => { let reply = await ask(); for (let tries = 0; reply.outcome !== "answered" && tries < 8; tries++) { await executor.waitForTimeout(30_000); reply = await ask(); } return reply; };
  const normal = await answered();
  record("rate-limit restore", up.applied && normal.outcome === "answered" ? "PASS" : "FAIL", `${up.applied ? "applied" : up.text}; ${normal.outcome ?? normal.status}`);

  const none = await spokeSave("Policies", { "tools.allowed": [] }, "enforcement check: no tool", permit(false));
  const denied = await ask();
  record("tools", none.applied && denied.outcome !== "answered" && denied.status !== 429 ? "PASS" : "FAIL",
    `${none.applied ? "applied" : none.text}; ${JSON.stringify(denied).slice(0, 300)}`);
  const back = await spokeSave("Policies", { "tools.allowed": kit.hub.tools }, "restore the spoke tools", permit(true));
  const again = await answered();
  record("tools restore", back.applied && again.outcome === "answered" ? "PASS" : "FAIL", `${back.applied ? "applied" : back.text}; ${again.outcome ?? again.status}`);
  } finally {
    // Whatever failed above, the spoke goes back to its own values (the Gateway must not stay at 1 RPM or no tool).
    // A restore that fails is reported, never thrown: it must not hide the error that sent us here.
    // Nothing saved (an early failure): the spoke still holds its own values, so there is nothing to restore.
    if (changed) for (const [box, values] of [["Rate limits", { "rate.rpm": kit.spoke.rpm, "rate.tpm": kit.spoke.tpm }], ["Policies", { "tools.allowed": kit.hub.tools }]] as const) {
      try {
        await controller.goto("/controller/spokes");
        test.info().annotations.push({ type: "restore", description: await saveLevel(controller, "spoke", box, values, "restore after the enforcement checks") });
      } catch (error) {
        record(`restore ${box}`, "FAIL", String(error).slice(0, 300));
      }
    }
  }

  await controller.goto("/controller/spokes");
  await controller.getByLabel("Control boxes").getByRole("button", { name: /^FinOps/ }).first().click();
  const budget = await controller.getByRole("row").filter({ hasText: "budget.monthly_use_case_usd" }).first().innerText();
  record("budget shown", budget.includes(String(kit.hub.budget)) && budget.includes(String(kit.spoke.budget)) ? "PASS" : "FAIL", budget);
  record("budget enforced", "UNKNOWN", "not spent: the automatic pause on the monthly budget is not exercised live");
});
