import { describe, expect, it } from "vitest";
import { capabilityPatch, CONTROL_CAPABILITIES, newUseCaseDraft } from "./controlBuildModel";

describe("visual configuration boundaries", () => {
  it("cannot use one capability editor to alter unrelated capabilities", () => {
    const identity = CONTROL_CAPABILITIES.find(item => item.id === "identity")!;
    expect(capabilityPatch('{"identity_profile_ref":"identity:enterprise","mode":"log_only"}', identity).error).toContain("only identity_profile_ref");
    expect(capabilityPatch('{"identity_profile_ref":"identity:enterprise"}', identity).patch).toEqual({ identity_profile_ref: "identity:enterprise" });
  });
  it("rejects duplicate, empty, and malformed collection references before mutating the editor", () => {
    const policies = CONTROL_CAPABILITIES.find(item => item.id === "policies")!;
    for (const text of ['{"policy_profile_refs":["policy:a","policy:a"]}', '{"policy_profile_refs":[""]}', '{"policy_profile_refs":"policy:a"}']) {
      expect(capabilityPatch(text, policies).error).toBeTruthy();
    }
    expect(capabilityPatch('{"policy_profile_refs":[]}', policies).patch).toEqual({ policy_profile_refs: [] });
  });
  it("keeps the SDK's 13 capabilities discoverable without inventing policy payloads", () => {
    expect(CONTROL_CAPABILITIES).toHaveLength(13);
    expect(new Set(CONTROL_CAPABILITIES.map(item => item.field)).size).toBe(13);
    expect(CONTROL_CAPABILITIES.every(item => item.field.endsWith("_ref") || item.field.endsWith("_refs"))).toBe(true);
  });
  it("allows the policy capability to express the SDK mode, without granting other capabilities that authority", () => {
    const policies = CONTROL_CAPABILITIES.find(item => item.id === "policies")!;
    expect(capabilityPatch('{"policy_profile_refs":["policy:a"],"mode":"canary"}', policies).error).toBe("");
    expect(capabilityPatch('{"policy_profile_refs":["policy:a"],"mode":"off"}', policies).error).toContain("Choose");
  });
});

describe("Build > New use case (2.K)", () => {
  const fields = { id: "orders", displayName: " Orders ", owner: "owner:team", classification: "",
    generator: "orders-kit-v1", environment: "demo",
    group: "console-builder, console-admin", reason: "onboard orders", clientId: "client1", spoke: "spoke:team-a" };
  it("drafts the use-case record with its application grants, the Gateway client and no allocation", () => {
    const draft = newUseCaseDraft(fields);
    expect(draft.use_case).toMatchObject({ id: "orders", use_case_ref: "use-case:orders", application_ref: "application:orders",
      display_name: "Orders", owner_ref: "owner:team", data_classification_ref: null, kit: null, try_agent_target: null });
    expect(draft.grants).toEqual({ application: ["console-builder", "console-admin"], environment: [] });
    expect(draft.use_case.gateway_client_id).toBe("client1");
    expect(draft.environments).toEqual(["demo"]);
    expect(JSON.stringify(draft)).not.toContain("allocation");
  });
  it("refuses an incomplete draft and names the missing fields", () => {
    expect(() => newUseCaseDraft({ ...fields, reason: " ", group: "" })).toThrow("Complete group, reason.");
  });
});
