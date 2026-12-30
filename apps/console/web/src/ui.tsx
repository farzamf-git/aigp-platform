import { createContext, useContext, useEffect, useState, type ReactNode } from "react";
import { useQuery } from "@tanstack/react-query";
import { Alert, Button, Box, Container, Header, SpaceBetween, StatusIndicator, ExpandableSection } from "@cloudscape-design/components";
import * as api from "./api";
import { RecentList } from "./RecentList";
import { recordedTime } from "./operationsModel";

export const ScopeContext = createContext<{
  ref: string; applicationRef: string; environmentRef: string; actions: Set<string>; authorityApplicationRef?: string;
}>({ ref: "", applicationRef: "", environmentRef: "", actions: new Set<string>() });
export const useScope = () => useContext(ScopeContext);
// The shell's use-case search (owner items 14 and 19): the whole platform (the default), one spoke, or one use case.
// Pages read it to narrow what they list; the API still returns only items in scopes the caller holds.
export type UseCaseFilter = { mode: "platform" | "spoke" | "use-case"; ref: string };
// choose writes the shell's search (the Dashboard's scope menu uses it); absent outside the shell.
export const UseCaseFilterContext = createContext<UseCaseFilter & { choose?: (next: UseCaseFilter) => void }>({ mode: "platform", ref: "" });
export function usePermission(action: string) { const { actions } = useScope(); return actions.has(action) || actions.has("*"); }
export function ErrorMessage({ error, retry }: { error: unknown; retry?: () => void }) { return error ? <Alert type="error" action={retry ? <Button onClick={retry}>Retry loading</Button> : undefined}>{error instanceof Error ? error.message : "Unable to load this view. Try again."}</Alert> : null; }
export function useNow() {
  const [now, setNow] = useState(Date.now());
  useEffect(() => { const timer = setInterval(() => setNow(Date.now()), 1000); return () => clearInterval(timer); }, []);
  return now;
}
export function Empty({ children }: { children: ReactNode }) { return <Box color="text-body-secondary" padding="l">{children}</Box>; }
export function Status({ value }: { value: string }) {
  const type = ["succeeded", "verified", "certified", "approved", "passed", "healthy", "ok"].includes(value) ? "success" : ["failed", "error", "rejected"].includes(value) ? "error" : ["running", "preparing", "executing", "queued"].includes(value) ? "in-progress" : "pending";
  return <StatusIndicator type={type}>{value.replaceAll("_", " ")}</StatusIndicator>;
}
export function Ref({ value }: { value?: string | null }) { return <code className="reference">{value ?? "Unavailable"}</code>; }
export function JobTimeline({ jobRef }: { jobRef: string }) {
  const [expanded, setExpanded] = useState(false);
  return <ExpandableSection headerText="View timeline" expanded={expanded} onChange={({ detail }) => setExpanded(detail.expanded)}>{expanded && <JobDetail jobRef={jobRef} />}</ExpandableSection>;
}
export function JobDetail({ jobRef }: { jobRef: string }) {
  const scope = useScope();
  const principal = useQuery({ queryKey: ["session"], queryFn: api.session, enabled: false });
  const actor = principal.error ? undefined : principal.data;
  const authority = JSON.stringify([actor?.subject, actor?.actions, actor?.scope_refs, actor?.action_scope_refs,
    scope.ref, scope.applicationRef, scope.environmentRef, [...scope.actions].sort()]);
  const [evidenceOpen, setEvidenceOpen] = useState(false);
  const query = useQuery({ queryKey: ["job", jobRef, authority], queryFn: () => api.job(jobRef), enabled: Boolean(actor), refetchInterval: query => !query.state.data || ["queued", "running"].includes(query.state.data.state) ? 2000 : false });
  const job = actor && !query.error ? query.data : undefined, active = !job || ["queued", "running"].includes(job.state);
  const events = useQuery({ queryKey: ["job-events", jobRef, job?.state, authority], queryFn: () => api.jobEvents(jobRef), enabled: Boolean(job), refetchInterval: active ? 2000 : false });
  const evidence = useQuery({ queryKey: ["evidence", job?.journey_ref, job?.state, authority], queryFn: () => api.journeyEvidence(job!.journey_ref), enabled: evidenceOpen && Boolean(job?.journey_ref), refetchInterval: active ? 3000 : false });
  return <SpaceBetween size="m"><ErrorMessage error={principal.error ?? events.error ?? evidence.error ?? query.error} retry={() => { if (job) void events.refetch(); if (evidenceOpen && job?.journey_ref) void evidence.refetch(); if (actor) void query.refetch(); }} />{job && <Status value={job.state} />}
    {job && !events.error && events.data && <RecentList items={[...events.data].sort((a, b) => b.sequence - a.sequence)} label="job events"
      onRefresh={() => { void events.refetch(); }} refreshing={events.isFetching} refreshedAt={events.dataUpdatedAt}>{visible =>
      <ol className="event-timeline">{visible.map(event => <li key={event.sequence}><time>{recordedTime(event.observed_at, { time: true })}</time><div>{event.message}{event.evidence_ref && <Ref value={event.evidence_ref} />}</div></li>)}</ol>}</RecentList>}
    <ExpandableSection headerText="Verification evidence" expanded={evidenceOpen} onChange={({ detail }) => setEvidenceOpen(detail.expanded)}><SpaceBetween size="m">{job && !evidence.error && evidence.data?.map(item => <Container key={item.evidence_ref} header={<Header variant="h3">{item.category}</Header>}><SpaceBetween size="s"><Status value={item.outcome} /><Ref value={item.evidence_ref} /><pre>{JSON.stringify(item.attributes, null, 2)}</pre></SpaceBetween></Container>)}{(!job || evidence.error || !evidence.data?.length) && <Empty>Evidence appears as the worker completes each check.</Empty>}</SpaceBetween></ExpandableSection>
  </SpaceBetween>;
}
