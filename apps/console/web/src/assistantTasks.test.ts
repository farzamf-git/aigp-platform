// The Console assistant suggests only tasks the session's permissions allow (owner item 13).
import { describe, expect, it } from "vitest";
import { assistantTasks } from "./AssistantCabinet";

describe("Console assistant tasks", () => {
  it("lists only tasks whose action the session holds, at most four", () => {
    expect(assistantTasks([])).toEqual([]);
    expect(assistantTasks(["build:read"])).toEqual(["Show the status of my builds"]);
    expect(assistantTasks(["control:read", "hitl:decide"])).toEqual(["Explain the controls in effect for a use case", "Decide a waiting human review"]);
    expect(assistantTasks(["*"])).toHaveLength(4);
  });
});
