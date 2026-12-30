import { parityCapture } from "./parity-capture";
parityCapture();
import { expect, test } from "@playwright/test";
import AxeBuilder from "@axe-core/playwright";

// These specs exercise pages that still read one scope, so they start in the search's single use case mode.
test.beforeEach(async ({ page }) => { await page.addInitScript(() => sessionStorage.setItem("aigp.console.search", JSON.stringify({ mode: "use-case" }))); });

test("the shared shell fits its viewport", async ({ page }) => {
  await page.goto("/");
  await expect(page.getByRole("region", { name: "Console assistant", exact: true })).toBeVisible();
  expect(await page.evaluate(() => document.documentElement.scrollWidth - document.documentElement.clientWidth)).toBeLessThanOrEqual(1);
});

test("every reference Console route passes serious and critical accessibility checks", async ({ page }) => {
  test.setTimeout(120_000);
  const routes = [
    ["/", "Console assistant"],
    ["/dashboard", "Dashboards"],
    ["/dashboard?dashboard=health", "Dashboards"],
    ["/dashboard?dashboard=finops", "Dashboards"],
    ["/dashboard?dashboard=models", "Dashboards"],
    ["/control", "Universal controls"],
    ["/build", "Build"],
    ["/fleet", "Dashboards"],
    ["/observability", "Observability"],
    ["/hitl", "Human review"],
    ["/releases", "Releases"],
    ["/releases?view=agents", "Releases"],
  ];
  const writes: string[] = [];
  page.on("request", request => {
    if (new URL(request.url()).pathname.startsWith("/v1/") && request.method() !== "GET")
      writes.push(`${request.method()} ${new URL(request.url()).pathname}`);
  });
  for (const [route, heading] of routes) {
    await page.goto(route);
    await expect(page.getByRole("heading", { name: heading, level: 1, exact: true })).toBeVisible();
    await page.waitForLoadState("networkidle");
    const result = await new AxeBuilder({ page }).analyze();
    expect(result.violations.filter(item => ["serious", "critical"].includes(item.impact ?? "")), route).toEqual([]);
    await expect.poll(() => page.evaluate(() => document.documentElement.scrollWidth - document.documentElement.clientWidth), route).toBeLessThanOrEqual(1);
    test.info().annotations.push({ type: "reference-a11y", description: `${route}: no serious or critical violations` });
  }
  expect(writes).toEqual([]);
});

// 2.K: the old Onboard a build page is gone; its bookmark opens the one Build page.
test("the old Onboard a build address redirects to Build", async ({ page }) => {
  await page.goto("/build/onboard");
  await expect(page).toHaveURL(/\/build$/);
  await expect(page.getByRole("heading", { name: "Onboard a build", exact: true })).toHaveCount(0);
});
