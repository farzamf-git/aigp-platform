// Durable workflows e2e: the page is "coming soon" and calls no durable route.
import { parityCapture } from "./parity-capture";
parityCapture();
import { expect, test } from "@playwright/test";

test("Durable workflows shows coming soon and calls no durable route", async ({ page }) => {
  let durableCalls = 0;
  await page.route("**/v1/execute/durable/**", route => { durableCalls += 1; return route.abort(); });
  await page.goto("/temporal");
  await expect(page.getByRole("heading", { name: "Durable workflows", exact: true })).toBeVisible();
  await expect(page.getByText("Coming soon", { exact: true })).toBeVisible();
  expect(durableCalls).toBe(0);
});
