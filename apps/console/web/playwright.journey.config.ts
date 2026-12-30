// Playwright config for the live use-case journey (hosted-e2e/use-case-journey.spec.ts): one worker, no retries,
// screenshots per step under build/use-case-journey/ (gitignored). It refuses to run without the hosted Console URL.
import { defineConfig, devices } from "@playwright/test";

if (!process.env.AIGP_CONSOLE_URL?.startsWith("https://")) throw new Error("The use-case journey requires AIGP_CONSOLE_URL (https).");
export default defineConfig({
  testDir: "./hosted-e2e",
  testMatch: "use-case-journey.spec.ts",
  workers: 1,
  retries: 0,
  outputDir: "../../../build/use-case-journey/artifacts",
  expect: { timeout: 30_000 },
  reporter: [["list"], ["json", { outputFile: "../../../build/use-case-journey/report.json" }]],
  use: { baseURL: process.env.AIGP_CONSOLE_URL, ...devices["Desktop Chrome"], actionTimeout: 30_000, navigationTimeout: 60_000,
    trace: "retain-on-failure", launchOptions: { channel: "chrome" } },
});
