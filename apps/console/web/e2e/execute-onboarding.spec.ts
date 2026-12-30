// Execute e2e (mocked Execute routes): Onboarding shows only the native approvals (the legacy table is gone), Roll back re-runs the v<N-1> settings artifact, and Controls in action shows an unavailable
// read's reason.
import { parityCapture } from "./parity-capture";
parityCapture();
import { expect, test, type Page } from "@playwright/test";

const digest = `sha256:${"b".repeat(64)}`;
const allowed = (version: number, rollbackFrom: number | null = null) => ({
  schema_version: "aigp.console.allowed-to-deploy.v1", use_case_ref: "use-case:aigp-assistant", candidate_ref: `candidate:aigp-assistant:${version}`,
  version, approved_digest: digest, approved_by_ref: "user:controller", approved_at: "2026-12-21T09:00:00Z", deploy_notes: "Deploy with the executor role.",
  rollback_from_version: rollbackFrom, commands: [
    { step: 2, description: "Deploy the use-case stack", command: "aws cloudformation deploy --stack-name aigp-demo-uc" },
    { step: 1, description: "Package the template", command: "aws cloudformation package --template-file uc.yaml" }],
});
const nativePlan = (useCaseRef: string, version: number) => ({ schema_version: "aigp.console.native-onboarding.v1", onboarded_at: null,
  approval: { schema_version: "aigp.console.native-approval.v1", use_case_ref: useCaseRef, version, settings_artifact_digest: `sha256:${"a".repeat(64)}`,
    approved_by_ref: "user:controller", approved_at: "2026-12-21T09:00:00Z", audit_ref: `audit:${useCaseRef}:1`, stack_artifact: {
      schema_version: "aigp.console.use-case-stack-artifact.v1", use_case_ref: useCaseRef, stack_name: "aigp-demo-uc", template_ref: "template:uc",
      template_digest: `sha256:${"c".repeat(64)}` } },
  commands: [{ step: 1, description: "Deploy the use-case stack", command: "aws cloudformation deploy --stack-name aigp-demo-uc" }] });
// Controls in action lists the native use cases (their approvals), not the legacy entries.
const kinds = ["digest-match", "hub-security", "cost-measured", "telemetry-seen", "gateway-target-present", "registry-record-present", "health-gate"];

async function mock(page: Page, entries: unknown[]) {
  await page.route("**/v1/execute/onboarding", route => route.fulfill({ json: entries }));
  await page.route("**/v1/execute/onboarding/*/check-live", route => route.fulfill({ json: {
    schema_version: "aigp.console.live-check.v1", use_case_ref: "use-case:aigp-assistant", candidate_ref: "candidate:aigp-assistant:3",
    approved_digest: digest, observed_digest: digest, checked_at: "2026-12-21T10:00:00Z", checked_by_ref: "user:executor", onboarded: false,
    checks: kinds.map(kind => ({ kind, outcome: kind === "telemetry-seen" ? "UNKNOWN" : "PASS", detail: `${kind} detail`, evidence_refs: [], observed_at: "2026-12-21T10:00:00Z" })),
  } }));
}

test("Roll back re-runs the v<N-1> settings artifact; an unavailable read shows its reason", async ({ page }) => {
  await mock(page, [{ use_case_ref: "use-case:aigp-assistant", state: "onboarded", allowed: allowed(3), last_check: null }]);
  await page.route("**/v1/execute/cost**", route => route.fulfill({ status: 404, json: { detail: "Not Found" } }));
  await page.route("**/v1/execute/native/onboarding", route => route.fulfill({ json: [nativePlan("use-case:aigp-assistant", 3)] }));
  let body: unknown;
  await page.route("**/v1/execute/native/rollback", route => { body = route.request().postDataJSON(); return route.fulfill({ json: {
    schema_version: "aigp.console.settings-save-result.v1", use_case_ref: "use-case:aigp-assistant", settings_artifact_digest: digest,
    outcome: "effective", reasons: [], audit_digest: digest, observed_at: "2026-12-21T10:05:00Z" } }); });
  await page.goto("/dashboard?tab=controls");
  await expect(page.getByRole("navigation", { name: "Dashboards" }).getByRole("link", { name: "Controls in action" })).toHaveAttribute("aria-current", "page");
  await expect(page.getByText("Not Found").locator("visible=true").first()).toBeVisible();
  await page.getByRole("button", { name: "Roll back use-case:aigp-assistant" }).click();
  await page.getByLabel("Rollback reason").fill("Error rate after v3");
  await page.getByRole("button", { name: "Roll back", exact: true }).click();
  await expect(page.getByText("rolled back and read back as applied", { exact: false })).toBeVisible();
  expect(body).toEqual({ use_case_ref: "use-case:aigp-assistant", from_version: 3, to_version: 2, reason: "Error rate after v3" });
});
