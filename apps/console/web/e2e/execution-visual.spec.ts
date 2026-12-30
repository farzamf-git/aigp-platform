// Execute lifecycle e2e (mocked API): selection locks, readable tables and browser history.
import { parityCapture } from "./parity-capture";
parityCapture();
import { expect, test, type Page } from "@playwright/test";
import seed from "./seed.json" with { type: "json" };

// Controlled browser evidence: held HTTP responses expose navigation races
// without starting provider work or creating shared live infrastructure.
async function executionFixture(page: Page, operation: "prepare" | "approve" | "execute") {
  const application = "application:reference", environment = "environment:reference";
  const digest = "sha256:" + "a".repeat(64), now = new Date().toISOString();
  const candidates = ["original", "other"].map(id => ({
    candidate_ref: `candidate:${id}`, state: "certified", release_id: `release:${id}`,
    system_ref: "system:reference", system_digest: digest, control_profile_ref: "control:reference@1",
    control_profile_digest: digest, source_revision: `source:${id}`, signature_ref: `signature:${id}`,
    artifact_ref: `artifact:${id}`, artifact_digest: digest, ci_profile_ref: "ci:reference",
    governance_digest: digest, evidence_refs: [], created_at: now,
  }));
  const receipt = {
    intent: { target: { provider: "aws", scope_ref: "aws:reference", environment,
      principal_ref: "executor:reference", regions: ["us-west-2"] },
      allow_removals: false, allow_replacements: false, release: { ref: "release:original", digest },
      requirements: [{ check_id: "identity-bound", max_age_seconds: 120, recheck_before_each_step: true }] },
    readiness: [{ check_id: "identity-bound", outcome: "passed", observed_at: now,
      target: { provider: "aws", scope_ref: "aws:reference", environment, principal_ref: "executor:reference", regions: ["us-west-2"] } }],
    previews: [{ execution_ref: "operation:reference", effects: [], coverage_gaps: [], no_changes: true }],
  };
  const review = {
    review_ref: "review:original", application_ref: application, environment, candidate_ref: "candidate:original",
    target_ref: "target:reference", job_ref: "job:reference", state: operation === "execute" ? "approved" : "ready",
    plan_digest: digest, receipt, expires_at: new Date(Date.now() + 300_000).toISOString(),
    created_at: now, updated_at: now, evidence_refs: [], failure: null,
  };
  const reviews = [review, { ...structuredClone(review), review_ref: "review:other", candidate_ref: "candidate:other" }];
  const nominations = candidates.map(candidate => ({
    nomination_ref: `nomination:${candidate.candidate_ref}`, candidate_ref: candidate.candidate_ref,
    target_ref: "target:reference", application_ref: application, environment, state: "nominated",
    nominated_at: now, nominated_by_ref: "actor:builder", governance_digest: digest,
  }));
  const calls: { method: string; path: string; body: unknown; key?: string }[] = [];
  let release!: () => void, observed!: () => void;
  const gate = new Promise<void>(resolve => { release = resolve; });
  const dispatched = new Promise<void>(resolve => { observed = resolve; });
  await page.route("**/v1/**", async route => {
    const request = route.request(), path = new URL(request.url()).pathname, method = request.method();
    const body = request.postData() ? request.postDataJSON() : null;
    calls.push({ method, path, body, key: request.headers()["idempotency-key"] });
    let value: unknown;
    if (method === "POST") {
      observed();
      await gate;
      if (operation === "prepare") {
        const prepared = { ...structuredClone(review), review_ref: "review:prepared" };
        const existing = reviews.findIndex(item => item.review_ref === prepared.review_ref);
        if (existing >= 0) reviews[existing] = prepared; else reviews.push(prepared);
        value = prepared;
      } else {
        review.state = operation === "approve" ? "approved" : "verified";
        value = review;
      }
    } else if (path === "/v1/session") value = {
      subject: "actor:operator", actions: ["execute:read", "execute:prepare", "execute:approve", "execute:promote", "fleet:read", "releases:read", "evidence:query"],
      scope_refs: [application, environment], action_scope_refs: null, console_roles: ["operator"],
      visible_sections: ["overview", "execute", "fleet", "releases"],
    };
    else if (path === "/v1/scopes") value = seed.scopes;
    else if (path === "/v1/execute/candidates") value = candidates;
    else if (path === "/v1/execute/targets") value = seed.targets;
    else if (path === "/v1/execute/nominations") value = nominations;
    else if (path === "/v1/execute/deployment-reviews") value = reviews;
    else if (path === "/v1/releases") value = [{
      version: "0.2.1", distributions: ["aigp-runtime"], registry: "registry:reference",
      source_revision: "source:sdk", signature_ref: "signature:sdk", evidence_refs: [],
    }];
    else if (/^\/v1\/jobs\/[^/]+$/.test(path)) value = {
      job_ref: "job:reference", state: "succeeded", journey_ref: "journey:reference",
      scope_ref: application, evidence_refs: [], updated_at: now,
    };
    else value = [];
    await route.fulfill({ json: value });
  });
  return { release, dispatched, calls, digest, reviews };
}

test("Release tabs retain unrelated query parameters across reload and have no Capabilities tab", async ({ page }) => {
  const fixture = await executionFixture(page, "prepare");
  try {
    // 2.K removed Capabilities: an old ?view=aigpCapabilities bookmark opens the platform tab.
    await page.goto("/releases?view=aigpCapabilities&aigp=context&marker=preserved#aigp-inspector");
    await expect(page.getByRole("tab", { name: "AIGP platform", exact: true })).toHaveAttribute("aria-selected", "true");
    await expect(page.getByRole("tab", { name: "Capabilities", exact: true })).toHaveCount(0);
    for (const [label, view] of [["Deployed agents", "agents"], ["AIGP platform", "platform"]]) {
      await page.getByRole("tab", { name: label, exact: true }).click();
      await expect.poll(() => new URL(page.url()).searchParams.get("view")).toBe(view);
      expect(new URL(page.url()).searchParams.get("aigp")).toBe("context");
      expect(new URL(page.url()).searchParams.get("marker")).toBe("preserved");
      expect(new URL(page.url()).hash).toBe("#aigp-inspector");
      await page.reload();
      await expect(page.getByRole("tab", { name: label, exact: true })).toHaveAttribute("aria-selected", "true");
    }
    expect(fixture.calls.some(call => call.method !== "GET")).toBe(false);
  } finally {
    fixture.release();
  }
});
