// UI parity capture (boxed-layout redesign): with AIGP_PARITY_DIR set, every test in a spec that imports this file
// (and calls parityCapture() at top level) writes the page's visible text at its end, with every box open (what "Expand all" does). scripts/ui-parity-check.mjs
// then fails if any text shown BEFORE (main) is missing AFTER (the branch). Without the variable it captures nothing.
// It also opens every box by default (the reader's "Expand all" choice, kept in sessionStorage), so the specs reach
// content that a fresh reader sees collapsed.
import { test } from "@playwright/test";
import { mkdirSync, writeFileSync } from "node:fs";

// Called once per spec file: a shared module loads once per worker, so hooks registered at import would reach only one file.
export function parityCapture() {
test.beforeEach(async ({ page }) => { await page.addInitScript(() => sessionStorage.setItem("aigp.console.boxes", "expanded")); });

test.afterEach(async ({ page }, info) => {
  const dir = process.env.AIGP_PARITY_DIR, shots = process.env.AIGP_SHOTS_DIR;
  if (!dir || info.status !== info.expectedStatus || page.isClosed()) return;
  test.setTimeout(info.timeout + 60_000);  // the capture gets its own time, beyond the test's budget
  const name = `${info.project.name}--${info.titlePath.slice(1).join("--")}`.replace(/[^\w.-]+/g, "_").slice(0, 180);
  // What Expand all and Collapse all do, set directly: a test may end with a dialog over the page buttons.
  const setBoxes = (open: boolean) => page.evaluate(value => document.querySelectorAll<HTMLDetailsElement>("details[data-box]").forEach(box => { box.open = value; }), open);
  // Let the page's reads settle first: a test that ends right after navigating would catch them mid-load.
  await page.waitForLoadState("networkidle", { timeout: 10_000 }).catch(() => undefined);
  const boxed = await page.locator("details[data-box]").count();
  if (boxed) await setBoxes(true);
  const text = await page.locator("main").first().innerText({ timeout: 5_000 }).catch(() => page.locator("body").innerText());
  // With AIGP_SHOTS_DIR set, also screenshot the page collapsed and expanded (after the text, which they do not change).
  if (shots && boxed) { await setBoxes(false); await page.screenshot({ path: `${shots}/${name}--collapsed.png`, fullPage: true }); await setBoxes(true); }
  if (shots) await page.screenshot({ path: `${shots}/${name}--expanded.png`, fullPage: true });
  mkdirSync(dir, { recursive: true });
  writeFileSync(`${dir}/${name}.json`, JSON.stringify({ test: info.titlePath.slice(1).join(" > "), project: info.project.name, path: new URL(page.url()).pathname, search: new URL(page.url()).search, text }, null, 1));
});
}
