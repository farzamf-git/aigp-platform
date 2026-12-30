import { createContext, useContext } from "react";
import { Button, Container, Header, SpaceBetween } from "@cloudscape-design/components";
import type { AssistantProposal } from "./api";

/** A proposal is editor input, never execution authority or a persisted mutation. */
export const AssistantReviewContext = createContext<{
  proposal: AssistantProposal | null;
  clear: () => void;
  // The Build page's selected source system: build proposals are bound to it.
  setSystemRef: (systemRef: string | null) => void;
}>({ proposal: null, clear: () => {}, setSystemRef: () => {} });
export const useAssistantReview = () => useContext(AssistantReviewContext);


/** The helper proposal for this page, read only: copy what you accept into the page's own editor. */
export function AssistantProposalReview({ section }: { section: "build" | "control" }) {
  const { proposal, clear } = useAssistantReview();
  if (proposal?.section !== section) return null;
  return <Container header={<Header variant="h2" description="The helper proposes input. Nothing is saved until you change it on this page.">Review helper proposal</Header>}>
    <SpaceBetween size="m"><pre className="bundle-code">{JSON.stringify(proposal.proposed_configuration, null, 2)}</pre>
      <Button onClick={clear}>Dismiss proposal</Button></SpaceBetween>
  </Container>;
}
