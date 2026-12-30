// Render tests for the shared AgentPanel: an AI agent is obviously working (badge, live steps, typing), the final
// block carries model, prompt version, duration, trace link and dropped citations, and failure never blocks.
import { describe, expect, it } from "vitest";
import { renderToStaticMarkup } from "react-dom/server";
import { AgentPanelView } from "./AgentPanel";
import { applyEvent, startRun } from "./agentRun";
import type * as Wire from "./contracts.generated";

const proposal = (): Wire.Proposal => ({
  agent_id: "policy_drafting", answer: "Tighten max_tokens to 1536.", cited_docs: ["docs/policies.md"], docs_pack_digest: null, evaluation: null,
  model_ref: "model:claude", persona: "control", prompt_version: "policy_drafting@1", proposed_configuration: {}, recommendations: ["Set 1536"],
  rejected_citations: ["docs/made-up.md"], status: "proposed", summary: "The hub allows 4096.",
});

describe("AgentPanel", () => {
  it("labels the agent and shows its live steps while thinking", () => {
    const run = applyEvent(startRun(), { type: "step", tool: "read_records", records_read: ["spoke:retail"] });
    const html = renderToStaticMarkup(<AgentPanelView agent="policy_drafting" purpose="Drafts values." run={run} />);
    expect(html).toContain("AI agent");
    expect(html).toContain("policy_drafting");
    expect(html).toContain("read_records");
    expect(html).toContain("spoke:retail");
    expect(html).toContain("Thinking");
    expect(html).toContain('aria-busy="true"');
  });
  it("shows the answer as it is written", () => {
    const run = applyEvent(startRun(), { type: "token", text: "Tighten max" });
    expect(renderToStaticMarkup(<AgentPanelView agent="a" purpose="p" run={run} />)).toContain("agent-panel-typing");
  });
  it("shows the final block with model, prompt version, duration, trace link and flagged dropped citations", () => {
    const run = applyEvent(startRun(), { type: "final", proposal: proposal(), duration_ms: 2300, trace_url: "https://trace.example/1" });
    const html = renderToStaticMarkup(<AgentPanelView agent="policy_drafting" purpose="p" run={run} />);
    for (const text of ["Tighten max_tokens to 1536.", "The hub allows 4096.", "Set 1536", "docs/policies.md", "model:claude", "policy_drafting@1", "2.3 s", "https://trace.example/1"])
      expect(html).toContain(text);
    expect(html).toContain("dropped: not in the docs pack");
  });
  it("says advice unavailable and that the step is not blocked", () => {
    const run = applyEvent(startRun(), { type: "error", reason: "Bedrock throttled." });
    const html = renderToStaticMarkup(<AgentPanelView agent="a" purpose="p" run={run} />);
    expect(html).toContain("Advice unavailable");
    expect(html).toContain("This step is not blocked.");
  });
});
