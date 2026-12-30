import { describe, expect, it } from "vitest";
import type * as Wire from "./contracts.generated";
import { pauseRequest, versionOf } from "./executorModel";

const state = { routing_scope: "application:a", gateway_published: true, blocking_target_refs: ["*"],
  overrides: [{ target_ref: "*", version: 3 }] } as unknown as Wire.PauseState;

describe("pause requests", () => {
  it("builds a drain as a whole-client request on the pause route (2.K: no durable drain route)", () => {
    const request = pauseRequest("application:a", "drain", "", 24, undefined, 0);
    expect(request).toMatchObject({ routing_scope: "application:a", kind: "drain", tool_name: null, budget_limit_usd: null });
  });

  it("builds the pause request with the shown version and refuses an unnamed route", () => {
    const now = Date.parse("2026-11-04T00:00:00Z");
    expect(pauseRequest("application:a", "pause", "", 8, state, now)).toEqual({ routing_scope: "application:a", kind: "pause",
      tool_name: null, expires_at: "2026-11-04T08:00:00.000Z", expected_version: 3, budget_limit_usd: null });
    expect(pauseRequest("application:a", "disable_route", " search ", 1, state, now).expected_version).toBeNull();
    expect(() => pauseRequest("application:a", "disable_route", " ", 1, state, now)).toThrow("Name the one route");
    expect(() => pauseRequest("application:a", "disable_route", "*", 1, state, now)).toThrow("Name the one route");
    expect(() => pauseRequest("application:a", "pause", "", 48, state, now)).toThrow("1 to 24 hours");
    expect(versionOf(undefined, "*")).toBeNull();
  });
});
