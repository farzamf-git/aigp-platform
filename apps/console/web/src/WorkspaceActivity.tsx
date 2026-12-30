import { HashValue, actorLabel } from "./HashValue";
import { useContext } from "react";
import { useQuery } from "@tanstack/react-query";
import { Link } from "react-router-dom";
import { ColumnLayout, Header, SpaceBetween, Table } from "@cloudscape-design/components";
import * as api from "./api";
import * as native from "./nativeApi";
import { Empty, ErrorMessage, JobTimeline, Ref, Status, usePermission, useScope } from "./ui";
import { UseCasesContext } from "./UseCases";
import { RecentList } from "./RecentList";
import { recordedTime } from "./operationsModel";

export function RecentWorkAndHandoffs() {
  const scope = useScope();
  const { principal, onSelect } = useContext(UseCasesContext);
  const authority = JSON.stringify([principal?.subject, principal?.actions, principal?.scope_refs, principal?.action_scope_refs]);
  const canBuild = usePermission("build:read"), canExecute = usePermission("execute:read"),
    canControl = usePermission("control:read");
  const jobs = useQuery({ queryKey: ["jobs", authority], queryFn: api.jobs, enabled: canBuild || canExecute || canControl, refetchInterval: 5000 });
  const candidates = useQuery({ queryKey: ["candidates", scope.applicationRef, authority], queryFn: () => api.candidates(scope.applicationRef), enabled: canBuild, refetchInterval: 5000 });
  // A native use case's candidates are submitted in Build without CI certification; they count here too.
  const nativeRef = scope.applicationRef ? native.useCaseRefOf(scope.applicationRef) : "";
  const nativeCandidates = useQuery({ queryKey: ["native-candidates", nativeRef], queryFn: () => native.candidates(nativeRef),
    enabled: canBuild && Boolean(nativeRef), refetchInterval: 5000 });
  const nativeRows = nativeCandidates.data?.status === "available" ? nativeCandidates.data.data : [];
  const certified = candidates.data?.filter(item => item.state === "certified")
    .sort((a, b) => Date.parse(b.created_at) - Date.parse(a.created_at)) ?? [];
  const work = jobs.data?.filter(item => [scope.applicationRef, scope.ref].includes(item.scope_ref) &&
    (["ci", "build-validation", "local-test"].includes(item.kind) ? canBuild : item.kind.startsWith("control") ? canControl : canExecute))
    .sort((a, b) => Date.parse(b.updated_at) - Date.parse(a.updated_at)) ?? [];
  return <SpaceBetween size="l">
    <Header variant="h2">Recent work and pending handoffs</Header>
    <ErrorMessage error={jobs.error ?? candidates.error ?? nativeCandidates.error} retry={() => {
      if (canBuild || canExecute || canControl) void jobs.refetch();
      if (canBuild) { void candidates.refetch(); void nativeCandidates.refetch(); }
    }} />
    {canBuild && <ColumnLayout columns={1}>
      {canBuild && <section className="overview-column" aria-label="Certified candidates">
        <Header variant="h3" counter={`(${certified.length + nativeRows.length})`}>Certified candidates</Header>
        {certified.slice(0, 2).map(item => <details className="summary-entry" key={item.candidate_ref}>
          <summary><Status value={item.state} /><strong>{item.system_ref}</strong><Ref value={item.candidate_ref} /></summary>
          <div className="summary-details"><span>Source <HashValue value={item.source_revision} friendly="Source revision" /></span>
            <span>Controls <Ref value={item.control_profile_ref} /></span><span><HashValue value={item.signature_ref} friendly="Signed" /></span></div>
        </details>)}
        {nativeRows.slice(0, 2).map(item => <details className="summary-entry" key={item.settings_artifact.digest}>
          <summary><Status value="submitted" /><strong>{item.settings_artifact.use_case_ref}</strong><HashValue value={item.settings_artifact.digest} friendly="Settings artifact" /></summary>
          <div className="summary-details"><span>{item.stack_artifact ? <HashValue value={item.stack_artifact.template_digest} friendly="Template" /> : "No template"}</span>
            <span>Submitted by <HashValue value={item.submitted_by_ref} friendly={actorLabel(item.submitted_by_ref)} /></span></div>
        </details>)}
        {nativeCandidates.data?.status === "unavailable" && <Empty>{nativeCandidates.data.reason}</Empty>}
        {!certified.length && !nativeRows.length && nativeCandidates.data?.status !== "unavailable" && <Empty>Submit a system to CI in Build to produce the first certified candidate.</Empty>}
        {!!(certified.length + nativeRows.length) && <Link onClick={() => onSelect(scope.ref)} to="/build">Open build workspace</Link>}
      </section>}
    </ColumnLayout>}
    <RecentList items={work} label="recent work" onRefresh={() => { void jobs.refetch(); }} refreshing={jobs.isFetching} refreshedAt={jobs.dataUpdatedAt}>{visible =>
    <Table header={<Header variant="h3" description="The most recent tasks in this authorized workspace, newest first.">Recent work</Header>}
      trackBy="job_ref" items={[...visible]} loading={jobs.isLoading}
      empty={<Empty>No work has been requested in this scope.</Empty>}
      columnDefinitions={[
        { id: "kind", header: "Task", cell: item => item.kind },
        { id: "state", header: "Status", cell: item => <Status value={item.state} /> },
        { id: "updated", header: "Updated", cell: item => recordedTime(item.updated_at) },
        { id: "details", header: "Evidence", cell: item => <JobTimeline jobRef={item.job_ref} /> },
      ]} />}</RecentList>
  </SpaceBetween>;
}
