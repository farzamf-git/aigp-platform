import { describe, expect, it } from "vitest";
import type * as Wire from "./contracts.generated";
import { changes, controlOf, controlSetSave, fieldsOf, notInEffect } from "./controlLayersModel";

const head = (level: Wire.ControlLevel, scope_ref: string, version: number) => ({ level, scope_ref, version }) as Wire.ControlSetVersion;
const read = {
  use_case_ref: "use-case:payments", spoke_ref: "spoke:payments", hub: head("hub", "hub", 12), spoke: head("spoke", "spoke:payments", 4), use_case: null,
  fields: [
    { field: "rate-limits.rpm", hub: 600, spoke: 300, use_case: null, in_effect: 300, in_effect_level: "spoke" },
    { field: "finops.monthly_budget_usd", hub: 500, spoke: 800, use_case: null, in_effect: 500, in_effect_level: "hub" },
    { field: "guardrails.prompt_attack", hub: "MEDIUM", spoke: null, use_case: null, in_effect: "MEDIUM", in_effect_level: "hub" },
  ],
} as unknown as Wire.LayeredControlRead;

describe("Control page layers", () => {
  it("groups fields by control and marks own values that are not in effect", () => {
    expect(fieldsOf(read.fields, "rate-limits").map(item => item.field)).toEqual(["rate-limits.rpm"]);
    expect(notInEffect(read.fields[1], "spoke")).toBe(true);
    expect(notInEffect(read.fields[0], "spoke")).toBe(false);
  });
  it("puts the seeded hub prefixes in their boxes", () => {
    expect(["models.primary", "deployment.edition.mode", "ci.ci_cd.ci_required_gates", "rate.rpm"].map(controlOf))
      .toEqual(["routing", "edition", "ci", "rate-limits"]);
  });
  it("saves the whole level as a control set on the head shown, never a hub version", () => {
    const save = controlSetSave(read, "spoke", { "rate-limits.rpm": "200", "guardrails.prompt_attack": "\"HIGH\"" }, " tighten ");
    expect(save).toEqual({ level: "spoke", scope_ref: "spoke:payments", expected_version: 4, reason: "tighten",
      controls: { "rate-limits.rpm": 200, "finops.monthly_budget_usd": 800, "guardrails.prompt_attack": "HIGH" } });
    expect(controlSetSave(read, "use-case", {}, "x")).toMatchObject({ scope_ref: "use-case:payments", expected_version: 0, controls: {} });
  });
  it("lists only real changes and clears a value with an empty edit", () => {
    expect(changes(read.fields, "hub", { "rate-limits.rpm": "600", "finops.monthly_budget_usd": "" }))
      .toEqual([{ field: "finops.monthly_budget_usd", old: 500, next: null }]);
  });
});
