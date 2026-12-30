import { HashValue } from "./HashValue";
import { useEffect, useRef, useState } from "react";
import { useMutation } from "@tanstack/react-query";
import { Alert, Button, ExpandableSection, FormField, Header, HelpPanel, SpaceBetween, Textarea } from "@cloudscape-design/components";
import * as api from "./api";
import { useSession } from "./session";
import { ErrorMessage, Ref } from "./ui";
import "./AssistantCabinet.css";

// Suggested tasks follow the session's permissions (owner item 13): a task shows only when the session holds its action.
// Order is display order; at most four show.
export const taskByAction: [string, string][] = [
  ["control:draft", "Draft a control change for a spoke"], ["control:activate", "Review a waiting candidate"], ["control:read", "Explain the controls in effect for a use case"],
  ["build:edit", "Start a new build"], ["build:submit-ci", "Submit my build for checks"], ["build:read", "Show the status of my builds"],
  ["execute:prepare", "Show what is allowed to deploy"], ["hitl:decide", "Decide a waiting human review"], ["execute:read", "Show use cases that need attention"],
  ["identity:manage", "Add a user to a Console group"], ["settings:manage", "Change Console settings"], ["identity:read", "List OAuth clients and groups"],
];
export function assistantTasks(actions: readonly string[]) {
  const held = new Set(actions);
  return taskByAction.filter(([action]) => held.has("*") || held.has(action)).slice(0, 4).map(([, task]) => task);
}

type Message = { text: string; proposal?: api.AssistantProposal };
export function assistantSection(path: string, search = ""): api.AssistantRequest["section"] {
  const section = path.split("/")[1];
  if (section === "dashboard") {
    const tab = new URLSearchParams(search).get("dashboard");
    return tab === "health" || tab === "finops" || tab === "models" ? tab : "dashboard";
  }
  return section === "observability" ? "traces" : section === "fleet" ? "dashboard"
    : ["control", "build", "execute", "hitl", "releases", "onboarding", "temporal"].includes(section)
      ? section as api.AssistantRequest["section"] : "welcome";
}

// A34: a first question about the page the user is on, ready to send or change.
const suggestedQuestion: Partial<Record<api.AssistantRequest["section"], string>> = {
  control: "What do the controls on this page decide?", build: "What must my use case have before I submit it?",
  execute: "What does this page let me do?", onboarding: "What does Check it's live check?",
  hitl: "Why is this list empty?", dashboard: "Which use cases need attention?", health: "Which use case is not healthy?",
  finops: "Which use case costs the most?", models: "Which models do the use cases call?", traces: "What do these traces show?",
  releases: "What changed in the latest release?", temporal: "What will durable runs do?",
};

export function AssistantCabinet({ section, applicationRef, environment, systemRef, controlMode, controlCapability, actions, onReview }: {
  actions: readonly string[];
  section: api.AssistantRequest["section"];
  applicationRef: string;
  environment: string;
  systemRef?: string;
  controlMode?: "enterprise" | "application";
  controlCapability?: string | null;
  onReview: (proposal: api.AssistantProposal) => string | void;
}) {
  const session = useSession();
  const mounted = useRef(false);
  const [message, setMessage] = useState(suggestedQuestion[section] ?? "");
  const [conversation, setConversation] = useState<Message[]>([]);
  const [reviewError, setReviewError] = useState("");
  useEffect(() => { mounted.current = true; return () => { mounted.current = false; }; }, []);
  const request = useMutation({
    mutationFn: ({ input, isCurrentSession }: { input: api.AssistantRequest; isCurrentSession: () => boolean }) => {
      if (!isCurrentSession()) throw new Error("Your session changed. Ask again in your current workspace.");
      return api.assistantProposal(input);
    },
    onSuccess: (proposal, origin) => {
      if (mounted.current && origin.isCurrentSession()) {
        setConversation(items => [...items, { text: proposal.summary, proposal }].slice(-12));
      }
    },
  });
  function ask() {
    const text = message.trim();
    if (!text || !applicationRef || request.isPending) return;
    setReviewError("");
    setConversation(items => [...items, { text }].slice(-12));
    setMessage("");
    request.mutate({ input: { section, application_ref: applicationRef, environment: environment || null,
      system_ref: section === "build" ? systemRef ?? null : null, control_mode: controlMode ?? "application",
      control_capability: section === "control" ? controlCapability ?? null : null, message: text }, isCurrentSession: session.isCurrentSession });
  }
  const tasks = assistantTasks(actions);
  // Only the chat box (owner item 5): no heading, intro, scope label or fixed prompts.
  return <HelpPanel>
    <SpaceBetween size="m">
      <div className="assistant-conversation" role="log" aria-live="polite" aria-label="Assistant conversation">
        {conversation.map((item, index) => <article key={index} className={item.proposal ? "assistant-reply" : "assistant-question"}>
          <strong>{item.proposal ? "Console assistant" : "You"}</strong><p>{item.text}</p>
          {item.proposal && <SpaceBetween size="s">
            <small>{item.proposal.source === "bedrock" ? `Model: ${item.proposal.model_ref}` : "Guided response"}</small>
            {!!item.proposal.limitation && <Alert type="info">{item.proposal.limitation}</Alert>}
            {!!item.proposal.answer && <p className="assistant-answer">{item.proposal.answer}</p>}
            {!!item.proposal.cited_docs?.length && <small>Sources (AIGP docs pack): {item.proposal.cited_docs.join(", ")}</small>}
            <ul>{item.proposal.recommendations.map((value, i) => <li key={i}>{value}</li>)}</ul>
            <ExpandableSection headerText="Review proposed configuration"><pre className="assistant-configuration">{JSON.stringify(item.proposal.proposed_configuration, null, 2)}</pre>
              <p>Bound to <HashValue value={item.proposal.context_digest} friendly="the context it read" />. This response has not changed any resource.</p></ExpandableSection>
            {["control", "build"].includes(item.proposal.section) && <Button disabled={!item.proposal.can_apply || request.isPending} onClick={() => setReviewError(onReview(item.proposal!) || "")}>Review in {item.proposal.section === "control" ? "Control" : "Build"}</Button>}
            {!item.proposal.can_apply && <small>Your assigned role can inspect this proposal. Applying configuration requires {item.proposal.required_action ?? "the relevant workspace authority"}.</small>}
          </SpaceBetween>}
        </article>)}
      </div>
      <ErrorMessage error={request.error} />
      {!!reviewError && <Alert type="warning">{reviewError}</Alert>}
      {tasks.length > 0 && <div className="assistant-topic-list" aria-label="Suggested tasks">{tasks.map(task => <button key={task} type="button" disabled={request.isPending || !applicationRef} onClick={() => setMessage(task)}>{task}</button>)}</div>}
      <FormField label="What would you like to set up?" constraintText="Up to 4,000 characters. Suggestions do not apply automatically.">
        <Textarea value={message} rows={4} disabled={request.isPending || !applicationRef} onChange={({ detail }) => setMessage(detail.value.slice(0, 4000))} />
      </FormField>
      <Button variant="primary" loading={request.isPending} disabled={!message.trim() || !applicationRef} onClick={ask}>Ask assistant</Button>
    </SpaceBetween>
  </HelpPanel>;
}
