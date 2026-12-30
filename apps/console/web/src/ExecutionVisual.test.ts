// Unit tests for the Releases tab search helpers.
import { describe, expect, it, vi } from "vitest";

// The tested helpers interpret navigation; they do not render controls.
vi.mock("@cloudscape-design/components", () => ({}));
vi.mock("./PlatformExplorer", () => ({ AigpExplorer: () => null, AigpLink: () => null }));
import { releaseTab, releaseTabSearch } from "./Execution";

describe("release deep links", () => {
  it("opens the agents view and defaults an absent, removed (Capabilities) or unsupported view to platform", () => {
    expect(releaseTab("?view=aigpCapabilities&aigp=context")).toBe("platform");
    expect(releaseTab("?view=agents")).toBe("agents");
    expect(releaseTab("?aigp=context")).toBe("platform");
    expect(releaseTab("?view=unsupported")).toBe("platform");
  });

  it("preserves explorer selection, search, and repeated unrelated parameters on a tab change", () => {
    const result = new URLSearchParams(releaseTabSearch(
      "?view=aigpCapabilities&aigp=context&aigpDomain=reasoning&aigpSearch=shared+memory&tag=a&tag=b",
      "agents",
    ));
    expect(result.get("view")).toBe("agents");
    expect(result.get("aigp")).toBe("context");
    expect(result.get("aigpDomain")).toBe("reasoning");
    expect(result.get("aigpSearch")).toBe("shared memory");
    expect(result.getAll("tag")).toEqual(["a", "b"]);
  });
});
