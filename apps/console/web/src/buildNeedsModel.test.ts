import { describe, expect, it } from "vitest";
import { proposedControls, registryStage } from "./buildNeedsModel";

describe("proposedControls", () => {
  it("reads a JSON object of scalars and scalar lists, and empty text as no proposal", () => {
    expect(proposedControls("")).toEqual({ controls: {} });
    expect(proposedControls('{"observability.retention_days": 90, "ci.ci_cd.ci_required_gates": ["tests"]}').controls)
      .toEqual({ "observability.retention_days": 90, "ci.ci_cd.ci_required_gates": ["tests"] });
  });
  it("refuses text that is not an object of scalars", () => {
    expect(proposedControls("[1]").error).toMatch(/JSON object/);
    expect(proposedControls("{").error).toMatch(/JSON object/);
    expect(proposedControls('{"a": {"b": 1}}').error).toMatch(/a is a scalar/);
  });
});

describe("registryStage", () => {
  it("uses the environment when it is a CD stage, else dev, else nothing", () => {
    expect(registryStage(["prod"], ["dev", "prod"])).toBe("prod");
    expect(registryStage(["demo"], ["dev", "staging", "prod"])).toBe("dev");
    expect(registryStage([], ["dev"])).toBe("");
    expect(registryStage(["demo"], [])).toBe("");
  });
});
