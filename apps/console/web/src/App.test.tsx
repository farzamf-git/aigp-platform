import { describe, expect, it } from "vitest";

describe("AIGP Console plane boundaries", () => {
  it("lets Build submit both artifacts without reaching Execute routes", async () => {
    const source = (await import("./BuildPage?raw")).default;
    expect(source).toContain("native.submitCandidate(");
    expect(source).not.toMatch(/["'`]\/v1\/execute\//);
  });
});
