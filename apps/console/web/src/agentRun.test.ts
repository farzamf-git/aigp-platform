// Unit tests for the AgentPanel run state: streamed steps and tokens, the final block, the one-shot fallback, and
// "advice unavailable" on any failure.
import { describe, expect, it } from "vitest";
import type * as Wire from "./contracts.generated";
import { applyEvent, runAgent, startRun, toAgentEvent, type AgentRun, type AgentSource } from "./agentRun";

const proposal = (extra: Partial<Wire.Proposal> = {}): Wire.Proposal => ({
  agent_id: "policy_drafting", answer: "Tighten max_tokens to 1536.", cited_docs: ["docs/policies.md"], docs_pack_digest: null, evaluation: null,
  model_ref: "model:claude", persona: "control", prompt_version: "policy_drafting@1", proposed_configuration: {}, recommendations: ["Set 1536"],
  rejected_citations: ["docs/made-up.md"], status: "proposed", summary: "The hub allows 4096.", ...extra,
});

describe("agent run state", () => {
  it("streams steps, then the answer as it is written, then the final block", () => {
    let run = startRun();
    run = applyEvent(run, { type: "step", tool: "read_records", records_read: ["spoke:retail"] });
    expect(run.phase).toBe("thinking");
    run = applyEvent(applyEvent(run, { type: "token", text: "Tighten " }), { type: "token", text: "it." });
    expect(run).toMatchObject({ phase: "writing", text: "Tighten it.", steps: [{ tool: "read_records", records_read: ["spoke:retail"] }] });
    run = applyEvent(run, { type: "final", proposal: proposal(), duration_ms: 2300, trace_url: "https://trace" });
    expect(run).toMatchObject({ phase: "done", duration_ms: 2300, trace_url: "https://trace" });
    expect(applyEvent(run, { type: "error", reason: "late" }).phase).toBe("done");
  });
  it("turns an error or an unavailable proposal into advice unavailable", () => {
    expect(applyEvent(startRun(), { type: "error", reason: "Bedrock throttled" })).toMatchObject({ phase: "unavailable", reason: "Bedrock throttled" });
    expect(applyEvent(startRun(), { type: "final", proposal: proposal({ status: "unavailable", summary: "Model not enabled" }), duration_ms: null, trace_url: null }))
      .toMatchObject({ phase: "unavailable", reason: "Model not enabled" });
  });
  it("maps SSE events and treats an unknown event as an error", () => {
    expect(toAgentEvent({ event: "step", data: { tool: "search_registry", records_read: ["tool:a"] } })).toEqual({ type: "step", tool: "search_registry", records_read: ["tool:a"] });
    expect(toAgentEvent({ event: "token", data: { text: "x" } })).toEqual({ type: "token", text: "x" });
    expect(toAgentEvent({ event: "surprise", data: {} })).toMatchObject({ type: "error" });
  });
  it("runs a streaming fake source to the end", async () => {
    const seen: AgentRun[] = [];
    const source: AgentSource = async emit => {
      emit({ type: "step", tool: "read_records", records_read: [] });
      emit({ type: "token", text: "ok" });
      emit({ type: "final", proposal: proposal(), duration_ms: 900, trace_url: null });
      return undefined;
    };
    const run = await runAgent(source, next => seen.push(next), new AbortController().signal);
    expect(seen.map(item => item.phase)).toEqual(["thinking", "thinking", "writing", "done"]);  // the first: at the request
    expect(run.duration_ms).toBe(900);
  });
  it("falls back to the one-shot proposal with a measured duration and no trace link", async () => {
    let clock = 1000;
    const run = await runAgent(async () => { clock += 1500; return proposal(); }, () => undefined, new AbortController().signal, () => clock);
    expect(run).toMatchObject({ phase: "done", duration_ms: 1500, trace_url: null });
  });
  it("shows advice unavailable when the source fails or ends without an answer", async () => {
    const failed = await runAgent(async () => { throw new Error("403 persona"); }, () => undefined, new AbortController().signal);
    expect(failed).toMatchObject({ phase: "unavailable", reason: "403 persona" });
    const empty = await runAgent(async () => undefined, () => undefined, new AbortController().signal);
    expect(empty.phase).toBe("unavailable");
  });
  it("ends a run with no answer by its deadline in advice unavailable with the reason", async () => {
    const hung: AgentSource = (_onEvent, signal) => new Promise((_resolve, reject) => signal.addEventListener("abort", () => reject(new Error("aborted"))));
    const run = await runAgent(hung, () => undefined, new AbortController().signal, () => Date.now(), 1000);
    expect(run).toMatchObject({ phase: "unavailable", reason: "The agent did not answer within 1 s." });
  });
});
