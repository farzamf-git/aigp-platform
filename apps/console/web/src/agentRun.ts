// The live state of one Console agent run at a journey step, built from the agent runner's SSE events (step, token,
// final, error) or, when the route does not stream, from its one-shot Proposal. Advisory only: an agent failure is
// "advice unavailable" and never blocks the step.
import { streamOrJson, type ServerEvent } from "./api";
import type * as Wire from "./contracts.generated";

export type AgentStep = { tool: string; records_read: string[] };
export type AgentEvent =
  | { type: "step"; tool: string; records_read: string[] }
  | { type: "token"; text: string }
  | { type: "final"; proposal: Wire.Proposal; duration_ms: number | null; trace_url: string | null }
  | { type: "error"; reason: string };
export type AgentRun = {
  phase: "thinking" | "writing" | "done" | "unavailable";
  steps: AgentStep[]; text: string; proposal: Wire.Proposal | null;
  duration_ms: number | null; trace_url: string | null; reason: string | null;
};
// A source runs the agent once: it streams events to onEvent, or returns the one-shot Proposal.
export type AgentSource = (onEvent: (event: AgentEvent) => void, signal: AbortSignal) => Promise<Wire.Proposal | undefined>;

export const startRun = (): AgentRun => ({ phase: "thinking", steps: [], text: "", proposal: null, duration_ms: null, trace_url: null, reason: null });

// Apply one event. A final "unavailable" proposal is advice unavailable with the agent's own summary as the reason.
export function applyEvent(run: AgentRun, event: AgentEvent): AgentRun {
  if (run.phase === "done" || run.phase === "unavailable") return run;
  switch (event.type) {
    case "step": return { ...run, steps: [...run.steps, { tool: event.tool, records_read: event.records_read }] };
    case "token": return { ...run, phase: "writing", text: run.text + event.text };
    case "error": return { ...run, phase: "unavailable", reason: event.reason };
    case "final": return event.proposal.status === "unavailable"
      ? { ...run, phase: "unavailable", reason: event.proposal.summary, proposal: event.proposal }
      : { ...run, phase: "done", proposal: event.proposal, duration_ms: event.duration_ms, trace_url: event.trace_url };
  }
}

// Map a parsed SSE event to an agent event; anything unexpected is an error, never a silent pass.
export function toAgentEvent({ event, data }: ServerEvent): AgentEvent {
  const value = (data ?? {}) as Record<string, unknown>;
  if (event === "step" && typeof value.tool === "string")
    return { type: "step", tool: value.tool, records_read: Array.isArray(value.records_read) ? value.records_read.map(String) : [] };
  if (event === "token" && typeof value.text === "string") return { type: "token", text: value.text };
  if (event === "final" && value.proposal && typeof value.proposal === "object")
    return { type: "final", proposal: value.proposal as Wire.Proposal,
      duration_ms: typeof value.duration_ms === "number" ? value.duration_ms : null, trace_url: typeof value.trace_url === "string" ? value.trace_url : null };
  if (event === "error") return { type: "error", reason: typeof value.reason === "string" ? value.reason : "The agent stream failed." };
  return { type: "error", reason: `Unexpected agent event "${event}".` };
}

// A helper-agent route (HelperAgentRequest and friends): streams when the runner offers SSE, else one-shot Proposal.
export const routeSource = (path: string, body: unknown): AgentSource => async (onEvent, signal) =>
  (await streamOrJson(path, body, event => onEvent(toAgentEvent(event)), signal)) as Wire.Proposal | undefined;

// Run a source to the end. One-shot fallback: the client-measured duration, and no trace link.
// A run with no answer by then ends in "advice unavailable" with that reason, never an endless spinner.
export const AGENT_DEADLINE_MS = 90_000;
export async function runAgent(source: AgentSource, onRun: (run: AgentRun) => void, signal: AbortSignal, now = () => Date.now(),
  deadlineMs = AGENT_DEADLINE_MS) {
  let run = startRun();
  const started = now(), emit = (event: AgentEvent) => { run = applyEvent(run, event); onRun(run); };
  onRun(run);  // "Thinking" from the request on: a one-shot route sends no event until its answer
  const own = new AbortController(), stop = () => own.abort();
  signal.addEventListener("abort", stop);
  const timer = setTimeout(stop, deadlineMs);
  try {
    const proposal = await source(emit, own.signal);
    if (proposal) emit({ type: "final", proposal, duration_ms: now() - started, trace_url: null });
    else if (run.phase !== "done" && run.phase !== "unavailable") emit({ type: "error", reason: "The agent stream ended without an answer." });
  } catch (error) {
    if (signal.aborted) return run;
    emit({ type: "error", reason: own.signal.aborted ? `The agent did not answer within ${Math.round(deadlineMs / 1000)} s.`
      : error instanceof Error ? error.message : "The agent could not be reached." });
  } finally {
    clearTimeout(timer);
    signal.removeEventListener("abort", stop);
  }
  return run;
}

// Finished runs by input key: reopening a step does not re-run; a changed input is a new key and re-runs.
export const finishedRuns = new Map<string, AgentRun>();

