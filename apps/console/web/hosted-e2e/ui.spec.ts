// Hosted e2e: the live shell, configuration failure, Cognito sign-in errors and refresh-token recovery.
import { expect, type Page } from "@playwright/test";
import AxeBuilder from "@axe-core/playwright";
import { readFileSync } from "node:fs";
import { test, login, check } from "./helpers";

test.setTimeout(480_000);
async function accessibility(page: Page, route: string, role: string, width: number) {
  const results = await new AxeBuilder({ page }).withTags(["wcag2a", "wcag2aa", "wcag21a", "wcag21aa"]).analyze();
  const findings = results.violations.map(item => ({ id: item.id, impact: item.impact, targets: item.nodes.map(node => node.target) }));
  test.info().annotations.push({ type: "a11y-findings", description: JSON.stringify({ route, role, width, violations: findings }) });
  expect(results.violations.filter(item => ["critical", "serious"].includes(item.impact ?? "")), JSON.stringify(findings)).toEqual([]);
}

test("production configuration failure offers a working reload action", async ({ page }) => {
  await page.route("**/runtime-config.json", route => route.fulfill({ json: { mode: "oidc", version: "0.2.1" } }));
  await page.goto("/");
  await expect(page.getByText("Sign-in could not be completed.", { exact: false })).toBeVisible();
  await expect(page.getByRole("button", { name: "Sign in", exact: true })).toHaveCount(0);
  await page.unroute("**/runtime-config.json");
  await page.getByRole("button", { name: "Reload sign-in", exact: true }).click();
  await expect(page.getByRole("button", { name: "Sign in", exact: true })).toBeVisible();
  check("authentication-11");
});

test("Cognito rejects a wrong password and exposes password recovery without sending mail", async ({ page }) => {
  const superuser = JSON.parse(readFileSync(process.env.AIGP_CONSOLE_SUPERUSER_CREDENTIALS_FILE!, "utf8"));
  await page.goto("/"); await page.getByRole("button", { name: "Sign in", exact: true }).click();
  await page.locator('input[name="username"]:visible').fill(superuser.username);
  await page.locator('input[name="password"]:visible').fill("DeliberatelyWrong!123");
  await page.locator('input[name="signInSubmitButton"]:visible, button[type="submit"]:visible').first().click();
  await expect(page.locator('[id="loginErrorMessage"]:visible')).toHaveText(/Incorrect username or password|Invalid username or password/i);
  await page.getByRole("link", { name: /Forgot your password/i }).click();
  await expect(page).toHaveURL(/forgotPassword/);
  await expect(page.locator('input[name="username"]:visible')).toBeVisible();
  await expect(page.locator('input[type="submit"]:visible, button[type="submit"]:visible').first()).toBeVisible();
  check("authentication-05", "authentication-06");
});

test("an unusable refresh token returns to sign-in and can recover", async ({ page }) => {
  const superuser = JSON.parse(readFileSync(process.env.AIGP_CONSOLE_SUPERUSER_CREDENTIALS_FILE!, "utf8"));
  await login(page, superuser, true, "/");
  await page.evaluate(() => {
    const key = Object.keys(sessionStorage).find(key => key.startsWith("oidc.user:"))!;
    const user = JSON.parse(sessionStorage.getItem(key)!);
    user.expires_at = Math.floor(Date.now() / 1000) - 1;
    user.refresh_token = "invalid-refresh-token-for-ui-audit";
    sessionStorage.setItem(key, JSON.stringify(user));
  });
  await page.reload();
  await expect(page.getByText("Your session ended.", { exact: false })).toBeVisible({ timeout: 30_000 });
  await expect(page.getByRole("button", { name: "Sign in", exact: true })).toBeVisible();
  await page.getByRole("button", { name: "Sign in", exact: true }).click();
  // Cognito may reuse this browser's valid provider session.
  await expect.poll(async () => await page.locator('input[name="username"]:visible').isVisible() || await page.getByRole("button", { name: /^Authorized scope/ }).isVisible()).toBe(true);
  if (await page.locator('input[name="username"]:visible').isVisible()) {
    await page.locator('input[name="username"]:visible').fill(superuser.username);
    await page.locator('input[name="password"]:visible').fill(superuser.password);
    await page.locator('input[name="signInSubmitButton"]:visible, button[type="submit"]:visible').first().click();
  }
  await expect(page.getByRole("heading", { name: "Assistant", exact: true })).toBeVisible({ timeout: 60_000 });
  await page.getByRole("button", { name: /^Account menu / }).click();
  await page.getByText("Sign out", { exact: true }).click();
  await expect(page.getByRole("button", { name: "Sign in", exact: true })).toBeVisible();
  check("authentication-09");
});
