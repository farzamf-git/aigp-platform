import { describe, expect, it } from "vitest";
import type * as Wire from "./contracts.generated";
import { blockedKinds, blockedRowKind } from "./DashboardOverview";

const metric = (blocks: { label: string; kind: string; count: number }[], noPolicy: number | null = 2) => ({
  allow_decisions: 10, deny_decisions: 5, no_determining_policies: noPolicy, observed_at: "2026-12-30T00:00:00Z",
  policy_blocks: blocks, policy_blocks_reason: null, reason: null, schema_version: "aigp.console.native-metrics.v1",
  status: "available", throttles: 0, use_case_ref: "a", window_end: "", window_start: "",
}) as unknown as Wire.NativeMetricsRead;

describe("blocked requests by kind", () => {
  it("merges guardrails, reads a new kind generically, skips faults and keeps a missing reading unknown", () => {
    const rows = blockedKinds(["a", "b"], [metric([
      { label: "uc_guard_in_prom", kind: "blocked", count: 3 }, { label: "uc_guard_in_cont", kind: "blocked", count: 1 },
      { label: "uc_max_tokens", kind: "blocked", count: 2 }, { label: "delete_record", kind: "tool", count: 4 },
      { label: "uc_guard_in_prom", kind: "not_evaluated", count: 9 }])], [{ request_refusals: { body: 1, field: 2 } } as unknown as Wire.ActivityDay]);
    const by = Object.fromEntries(rows.map(row => [row.kind, row]));
    expect(by.Guardrail.counts).toEqual([4, null]);
    expect(by["max_tokens cap"].counts).toEqual([2, null]);
    expect(by.Tool.counts).toEqual([4, null]);
    expect(by["Model access (default deny)"].counts).toEqual([2, null]);
    expect(by["Request size (413)"]).toMatchObject({ counts: [3, null], freshness: "daily" });
    expect(rows.reduce((sum, row) => sum + (row.counts[0] ?? 0), 0)).toBe(15);  // the fault row is not counted
  });
});

describe("recent blocked request rows", () => {
  const event = (name: string | null, outcome: string, source: Wire.PlatformLogEvent["source"] = "span") =>
    ({ name, outcome, source, caller: null, timestamp: "", log_group: "" }) as unknown as Wire.PlatformLogEvent;
  it("reads the kind from the outcome and the policy from the row name", () => {
    expect(blockedRowKind(event("blocked: Prompt attack guardrail", "blocked"))).toEqual({ kind: "Guardrail", policy: "Prompt attack guardrail" });
    expect(blockedRowKind(event("blocked: max_tokens cap", "blocked"))).toEqual({ kind: "max_tokens cap", policy: "max_tokens cap" });
    expect(blockedRowKind(event("default_deny", "default_deny")).kind).toBe("Model access (default deny)");
    expect(blockedRowKind(event("blocked: delete_record", "blocked", "tool")).kind).toBe("Tool");
    expect(blockedRowKind(event(null, "refused"))).toEqual({ kind: "Refused", policy: "Not named" });
  });
});
