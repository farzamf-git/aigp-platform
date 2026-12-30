// The shared AgentPanel: one Console agent working inline at a journey step, beside the deterministic result. It shows
// that an AI agent is working (name and "AI agent" badge, styled apart from checks), the live steps it takes, the
// answer as it is written, then the final block. Advisory only: failure is "advice unavailable" and blocks nothing.
import { useEffect, useState } from "react";
import { Alert, Badge, Box, Button, ExpandableSection, Link, SpaceBetween, StatusIndicator } from "@cloudscape-design/components";
import type * as Wire from "./contracts.generated";
import { finishedRuns, runAgent, type AgentRun, type AgentSource } from "./agentRun";
import { Ref } from "./ui";
import { RecentList } from "./RecentList";
import "./UniversalControls.css";
import "./AgentPanel.css";

const SETTLE_MS = 600;
// Run the agent when the step opens; a finished run is reused for the same input key.
export function useAgentRun(inputKey: string, source: AgentSource, enabled = true) {
  const [run, setRun] = useState<AgentRun | null>(() => finishedRuns.get(inputKey) ?? null), [attempt, setAttempt] = useState(0);
  useEffect(() => {
    const cached = finishedRuns.get(inputKey);
    if (cached) { setRun(cached); return; }
    if (!enabled) { setRun(null); return; }
    const controller = new AbortController();
    setRun(null);
    // Wait for the input to settle (typing in an editor) before running the agent.
    const timer = setTimeout(() => void runAgent(source, next => {
      if (controller.signal.aborted) return;
      setRun(next);
      if (next.phase === "done") finishedRuns.set(inputKey, next);
    }, controller.signal), SETTLE_MS);
    return () => { clearTimeout(timer); controller.abort(); };
    // The source is rebuilt every render; the input key is what decides a re-run.
  }, [inputKey, enabled, attempt]);
  return { run, retry: () => setAttempt(value => value + 1) };
}

export function AgentPanel({ agent, purpose, inputKey, source, enabled = true, applyLabel, onApply }: {
  agent: string; purpose: string; inputKey: string; source: AgentSource; enabled?: boolean;
  applyLabel?: string; onApply?: (proposal: Wire.Proposal) => string;
}) {
  const { run, retry } = useAgentRun(`${agent}:${inputKey}`, source, enabled);
  return <AgentPanelView agent={agent} purpose={purpose} run={run} enabled={enabled} retry={retry} applyLabel={applyLabel} onApply={onApply} />;
}

// The agent's tool calls, newest first, 5 at a time (one run's result: nothing to refresh).
function Steps({ agent, steps }: { agent: string; steps: AgentRun["steps"] }) {
  return <RecentList items={steps.map((step, index) => ({ step, index })).reverse()} label={`${agent} steps`}>{visible =>
    <ol className="agent-panel-steps" aria-label={`${agent} steps`}>
      {visible.map(({ step, index }) => <li key={index}>Called <code>{step.tool}</code>{step.records_read.length ? <> · read {step.records_read.map(ref => <Ref key={ref} value={ref} />)}</> : " · no records read"}</li>)}
    </ol>}</RecentList>;
}

// The panel for a given run state (rendered on its own in tests).
export function AgentPanelView({ agent, purpose, run, enabled = true, retry, applyLabel = "Use this draft", onApply }: {
  agent: string; purpose: string; run: AgentRun | null; enabled?: boolean; retry?: () => void;
  applyLabel?: string; onApply?: (proposal: Wire.Proposal) => string;
}) {
  const [applied, setApplied] = useState("");
  const proposal = run?.phase === "done" ? run.proposal : null;
  return <section className="agent-panel" aria-label={`${agent} AI agent`} aria-busy={run?.phase === "thinking" || run?.phase === "writing"}>
    <div className="agent-panel-head">
      <Badge color="blue">AI agent</Badge> <b>{agent}</b>
      <Box variant="small" color="text-body-secondary">{purpose} Advisory only: the check above decides.</Box>
    </div>
    {!enabled && <Box color="text-body-secondary">The agent runs when this step has its input.</Box>}
    {enabled && !run && <StatusIndicator type="loading">Starting the agent</StatusIndicator>}
    {run && !proposal && run.steps.length > 0 && <Steps agent={agent} steps={run.steps} />}
    {run?.phase === "thinking" && <StatusIndicator type="loading">Thinking</StatusIndicator>}
    {run?.phase === "writing" && <p className="agent-panel-typing" aria-live="polite">{run.text}</p>}
    {run?.phase === "unavailable" && <Alert type="warning" header="Advice unavailable" action={retry ? <Button onClick={retry}>Try again</Button> : undefined}>
      {run.reason} This step is not blocked.</Alert>}
    {proposal && <SpaceBetween size="xs">
      <Box>{proposal.answer ?? proposal.summary}</Box>
      <ExpandableSection variant="footer" headerText={`How the agent reasoned (${run?.steps.length ?? 0} records read, ${proposal.recommendations.length} recommendations)`}>
        <SpaceBetween size="xs">
          {run && run.steps.length > 0 && <Steps agent={agent} steps={run.steps} />}
          {proposal.answer && <Box color="text-body-secondary"><b>Reason:</b> {proposal.summary}</Box>}
          {proposal.recommendations.length > 0 && <div><b>Recommendations</b><ul className="agent-recommendations">{proposal.recommendations.map(item => <li key={item}>{item}</li>)}</ul></div>}
          {(proposal.cited_docs.length > 0 || proposal.rejected_citations.length > 0) && <div><b>Citations</b><ul className="agent-panel-citations">
            {proposal.cited_docs.map(item => <li key={item}><code>{item}</code></li>)}
            {proposal.rejected_citations.map(item => <li key={item} className="dropped"><code>{item}</code> <Badge color="red">dropped: not in the docs pack</Badge></li>)}
          </ul></div>}
          {Object.keys(proposal.proposed_configuration).length > 0 && <ExpandableSection headerText="Proposed draft (JSON)"><pre className="universal-code">{JSON.stringify(proposal.proposed_configuration, null, 2)}</pre></ExpandableSection>}
          <Box variant="small" color="text-body-secondary">
            Model <Ref value={proposal.model_ref} /> · prompt <Ref value={proposal.prompt_version} /> · {run?.duration_ms === null || run?.duration_ms === undefined ? "duration unknown" : `${(run.duration_ms / 1000).toFixed(1)} s`} · {run?.trace_url ? <Link href={run.trace_url} external>Trace</Link> : "no trace link"}
          </Box>
        </SpaceBetween>
      </ExpandableSection>
      {onApply && <div><Button onClick={() => setApplied(onApply(proposal))}>{applyLabel}</Button></div>}
      {applied && <Alert type="info">{applied}</Alert>}
    </SpaceBetween>}
  </section>;
}
