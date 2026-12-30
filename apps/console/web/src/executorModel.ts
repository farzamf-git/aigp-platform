import type * as Wire from "./contracts.generated";

export const CLIENT_WIDE = "*";
// The pause request the Execute use-case actions send; the budget cap is a check-only override (demo budget check).
export type PauseKind = Exclude<Wire.PauseRequest["kind"], "cap_budget" | "drain">;
// The record version the screen shows is the CAS the server checks; a moved record answers 409.
export const versionOf = (state: Wire.PauseState | undefined, target: string) =>
  state?.overrides.find(item => item.target_ref === target)?.version ?? null;

export function pauseRequest(routingScope: string, kind: PauseKind | "drain", toolName: string, hours: number, state: Wire.PauseState | undefined, now = Date.now()): Wire.PauseRequest {
  const tool = kind === "disable_route" ? toolName.trim() : null;
  if (kind === "disable_route" && (!tool || tool === CLIENT_WIDE)) throw new Error("Name the one route to disable.");
  if (!Number.isInteger(hours) || hours < 1 || hours > 24) throw new Error("A pause lasts 1 to 24 hours.");
  return { routing_scope: routingScope, kind, tool_name: tool, expires_at: new Date(now + hours * 3_600_000).toISOString(),
    expected_version: versionOf(state, tool ?? CLIENT_WIDE), budget_limit_usd: null };
}
