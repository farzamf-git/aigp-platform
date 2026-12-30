// Dashboards, Observability and Human review screens: capability groups and instances, the resource inspector and the
// human review queue with its decisions.
import { HashValue } from "./HashValue";
import { useContext, useEffect, useRef, useState, type ReactNode } from "react";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { Link as RouterLink, useLocation, useNavigate } from "react-router-dom";
import { Alert, Box, Button, Container, ExpandableSection, FormField, Header, Input, Popover, Select, SpaceBetween, Table, Tabs, Textarea } from "@cloudscape-design/components";
import * as api from "./api";
import type { HumanDecisionResult, HumanReviewItem, ResourceInstance, ResourceDetail } from "./contracts.generated";
import { useSession } from "./session";
import { Empty, ErrorMessage, Ref, Status, useNow, usePermission, useScope } from "./ui";
import { Lineage, FleetHealth } from "./Execution";
import { AigpLink } from "./PlatformExplorer";
import { DashboardScopeSelect, DashboardSelectionBar, WorkspaceInsight, useDashboardPortfolio } from "./DashboardPortfolio";
import { BlockedRequests, CostHeadline, DashboardOverview, useNativeFigures, type OverviewFacts } from "./DashboardOverview";
import { ControlCharts, DashboardCharts } from "./DashboardCharts";
import { dashboardWorkspaceAllowed, dashboardWorkspaceLabel, resourceViewKey } from "./dashboardPortfolioModel";
import { UseCasesContext, UseCasesDashboard } from "./UseCases";
import { resourceDetailQuery } from "./resourceDetailQuery";
import { EnterpriseAccess, EnterpriseAssets, EnterpriseAttention, EnterpriseFinops, EnterpriseInfrastructure } from "./EnterpriseInsights";
import { DASHBOARD_CHOICES, dashboardSearch, dashboardTab, deploymentNeedsAttention, deploymentObservation, displayUnknown,
  groupCapabilities, OPERATION_GROUPS, recordedTime, resourceFactRows, resourceSearch, waitingText } from "./operationsModel";
import "./OperationsDashboard.css";
import { AutomaticPauses, DailyActivityCharts, EstimatedCost } from "./ExecuteWorkspace";
import { RecentList } from "./RecentList";
import { useCaseRefOf } from "./nativeApi";
import { BoxedPage, BoxSection, Chip, Kpi, KpiStrip, Panel, Summary } from "./Boxes";

// A box title that stays a heading (specs and screen readers find each section by its heading), as on the Control pages.
const Title = ({ children }: { children: ReactNode }) => <h2 className="aigp-panel-heading">{children}</h2>;

function ReadableStatus({ value }: { value: string }) {
  return <span className="operations-readable-status"><Status value={value} /></span>;
}

const time = recordedTime;
function groupId(value: string) { return value === "execution" ? "runtimes" : value; }
function ResourceIcon({ capability, provider }: { capability: string; provider?: string | null }) {
  const aws = provider?.toLowerCase() === "aws";
  const icon = ["identity", "iam", "policies"].includes(capability) ? "aws-iam"
    : ["inference", "evaluation", "guardrails"].includes(capability) ? "amazon-bedrock"
    : ["observability", "health", "finops"].includes(capability) ? "amazon-cloudwatch"
    : capability === "aws" ? "amazon-vpc" : "amazon-bedrock-agentcore";
  return aws ? <img className="operations-resource-icon" src={`/architecture-icons/${icon}.svg`} alt="" />
    : <svg className="operations-resource-icon" viewBox="0 0 32 32" fill="none" stroke="currentColor" strokeWidth="1.5" aria-hidden="true">
      <path d={capability === "gateway" ? "M4 7h24v18H4zM9 11h14M9 16h14M9 21h8"
        : capability === "identity" ? "M16 3 28 8v8c0 8-12 13-12 13S4 24 4 16V8zM11 15l4 4 7-8"
        : capability === "registry" ? "M5 4h22v24H5zM10 10h12M10 16h12M10 22h8"
        : "M5 7h22v18H5zM11 3v4M21 3v4M11 25v4M21 25v4M10 12h12v8H10z"} />
    </svg>;
}

function ResourceFacts({ instance, now }: { instance: ResourceInstance; now: number }) {
  const cost = instance.cost;
  const staleCost = cost && (!Number.isFinite(Date.parse(cost.expires_at)) || Date.parse(cost.expires_at) <= now);
  return <dl className="operations-facts" aria-label="Selected instance details">
    {resourceFactRows(instance, now).map(([label, value]) => <div key={label}><dt>{label}</dt><dd>{value}</dd></div>)}
    {cost && <div className="operations-cost-provenance"><dt>Cost window and source</dt><dd>{time(cost.window_start)} – {time(cost.window_end)}<Ref value={cost.source} />
      {staleCost && <span>Last recorded amount: {cost.amount.toFixed(2)} {cost.currency}; not a current cost.</span>}</dd></div>}
  </dl>;
}

function SignalHelp({ title, children }: { title: string; children: ReactNode }) {
  return <Popover header={title} dismissButton triggerType="custom" content={children}>
    <Button ariaLabel={`What is in ${title}?`} iconName="status-info" variant="icon" />
  </Popover>;
}

type Refresh = { onRefresh: () => void; refreshing: boolean; refreshedAt: number };
const newest = <T,>(items: readonly T[], at: (item: T) => string) => [...items].sort((a, b) => Date.parse(at(b)) - Date.parse(at(a)));
function ResourceSignals({ detail, refresh }: { detail: ResourceDetail; refresh: Refresh }) {
  const spans = newest(detail.spans ?? [], span => span.started_at), logs = newest(detail.logs ?? [], log => log.observed_at);
  // Job events newest first, then the control events (they carry no common time field) in reverse record order.
  const events = [...newest(detail.events, event => event.observed_at).map(job => ({ job, control: null, index: -1 })),
    ...detail.control_events.map((control, index) => ({ job: null, control, index })).reverse()];
  const descriptions: Record<string, string> = {
    events: "Persisted Console job events and universal-control audit events linked to this exact resource. This is an audit trail, not a live traffic feed.",
    traces: "Bounded, scoped trace spans returned by the configured telemetry adapter: operation, status, duration, trace/span references, and linked evidence.",
    logs: "Resource-scoped log records returned by the configured telemetry adapter: observation time, severity, redacted message, and source.",
    evidence: "Immutable verification records linked to this instance: category, outcome, producer, observation time, and recorded attributes.",
  };
  return <SpaceBetween size="s">
    {detail.telemetry_resource_ref && <Box>Observed resource binding <Ref value={detail.telemetry_resource_ref} /></Box>}
    <div className="operations-signal-help" aria-label="Resource signal help">
    {Object.entries(descriptions).map(([key, value]) => <span key={key}>{key[0].toUpperCase() + key.slice(1)}<SignalHelp title={key[0].toUpperCase() + key.slice(1)}>{value}</SignalHelp></span>)}
  </div><Tabs i18nStrings={{ scrollLeftAriaLabel: "Show previous resource signals", scrollRightAriaLabel: "Show next resource signals" }} tabs={[
    { id: "events", label: `Events (${detail.events.length + detail.control_events.length})`, content: <>
      {!(detail.events.length + detail.control_events.length) && <Empty>No persisted events are linked to this instance.</Empty>}
      <RecentList items={events} label="resource events" {...refresh}>{visible => <ol className="operations-event-list">
        {visible.map(({ job, control, index }) => job
          ? <li key={`${job.job_ref}:${job.sequence}`}><time>{time(job.observed_at)}</time><strong>{job.event_type}</strong><span>{job.message}</span>{job.evidence_ref && <Ref value={job.evidence_ref} />}</li>
          : <li key={`control:${index}`}><ExpandableSection headerText={`Control event ${index + 1}`}><pre>{JSON.stringify(control, null, 2)}</pre></ExpandableSection></li>)}
      </ol>}</RecentList></> },
    { id: "traces", label: "Traces", content: <SpaceBetween size="m"><ReadableStatus value={detail.trace_status} /><Box>{detail.telemetry_reason}</Box>
      {detail.trace_status === "available" && <><div className="operations-telemetry-source">Source <Ref value={detail.telemetry_source} /> · observed {time(detail.telemetry_observed_at)}</div>
        {!spans.length && <Empty>No trace spans were returned for this resource in the current bounded query.</Empty>}
        <RecentList items={spans} label="resource trace spans" {...refresh}>{visible =>
        <ol className="operations-span-list" aria-label="Resource trace spans">{visible.map(span => <li key={span.span_ref}>
          <div className="operations-span-row"><strong>{span.operation}</strong><ReadableStatus value={span.status} /><time>{time(span.started_at)}</time></div>
          <div className="operations-span-timing">{span.ended_at ? `${Math.max(0, Date.parse(span.ended_at) - Date.parse(span.started_at))} ms` : "No end time recorded"}</div>
          <ExpandableSection headerText={`Inspect span ${span.span_ref}`}><Lineage refs={[{ label: "Trace", value: span.trace_ref }, { label: "Span", value: span.span_ref }, { label: "Parent span", value: span.parent_span_ref }, { label: "Source", value: span.source }]} />
            <div className="operations-span-evidence">{span.evidence_refs.map(ref => <Ref key={ref} value={ref} />)}</div></ExpandableSection>
        </li>)}</ol>}</RecentList></>}</SpaceBetween> },
    { id: "logs", label: "Logs", content: <SpaceBetween size="m"><ReadableStatus value={detail.log_status} /><Box>{detail.telemetry_reason}</Box>
      {detail.log_status === "available" && <><div className="operations-telemetry-source">Source <Ref value={detail.telemetry_source} /> · observed {time(detail.telemetry_observed_at)}</div>
        {!logs.length && <Empty>No redacted log records were returned for this resource in the current bounded query.</Empty>}
        <RecentList items={logs} label="resource redacted logs" {...refresh}>{visible =>
        <ol className="operations-log-list" aria-label="Resource redacted logs">{visible.map(log => <li key={log.log_ref}><div><time>{time(log.observed_at)}</time><ReadableStatus value={log.severity} /></div>
          <p>{log.message}</p><ExpandableSection headerText={`Inspect log ${log.log_ref}`}><Ref value={log.log_ref} /><Ref value={log.source} /><Box>Adopter redaction attested</Box>{log.evidence_refs.map(ref => <Ref key={ref} value={ref} />)}</ExpandableSection>
        </li>)}</ol>}</RecentList></>}</SpaceBetween> },
    { id: "evidence", label: `Evidence (${detail.evidence.length})`, content: <SpaceBetween size="m">
      {!detail.evidence.length && <Empty>No verification evidence is linked to this instance.</Empty>}
      {detail.evidence.map(item => <ExpandableSection key={item.evidence_ref} headerText={<>{item.category}: <Status value={item.outcome.toLowerCase()} /></>}>
        <SpaceBetween size="s"><Ref value={item.evidence_ref} /><Box>Producer: {item.producer} · {time(item.observed_at)}</Box><pre>{JSON.stringify(item.attributes, null, 2)}</pre></SpaceBetween>
      </ExpandableSection>)}</SpaceBetween> },
  ]} /></SpaceBetween>;
}

// Side panel with one resource instance's recorded facts and evidence.
export function OperationsInspector({ instance, onClose, onOpenWorkspace, allocatedScope }: {
  instance: ResourceInstance; onClose?: () => void; onOpenWorkspace?: () => void;
  allocatedScope?: { applicationRef: string; environmentRef: string };
}) {
  const now = useNow(), scope = useScope(), location = useLocation(), { principal } = useContext(UseCasesContext);
  const query = useQuery({ ...resourceDetailQuery(instance, allocatedScope?.applicationRef ?? scope.applicationRef,
    allocatedScope?.environmentRef ?? scope.environmentRef, Boolean(allocatedScope),
    JSON.stringify([principal?.subject, principal?.actions, principal?.scope_refs, principal?.action_scope_refs])),
    refetchInterval: 15_000 });
  const current = query.data?.instance ?? instance;
  const configuration = current.configuration ?? {};
  const ownerConfiguration = configuration.owner_configuration;
  const workspaceParameters = new URLSearchParams(resourceSearch(location.search, instance.resource_ref));
  if (allocatedScope) {
    workspaceParameters.set("application", allocatedScope.applicationRef);
    workspaceParameters.set("environment", allocatedScope.environmentRef);
  }
  const configurationRows = Object.entries(configuration).filter(([key]) => !["owner_configuration", "owner_configuration_status"].includes(key))
    .map(([key, value]) => ({ field: key.replaceAll("_", " "), value: value == null ? "Not recorded" : typeof value === "string" ? value : JSON.stringify(value, null, 2) }));
  return <aside className="operations-inspector" aria-label="Resource inspector">
    <div className="operations-inspector-heading"><div><h2>{instance.label}</h2><ReadableStatus value={instance.status} /></div>{onClose && <Button ariaLabel="Close resource inspector" onClick={onClose}>Close</Button>}</div>
    <Ref value={instance.resource_ref} />
    {instance.instance_kind === "configured-binding" && <Box color="text-body-secondary">This is a configured control or system requirement. Runtime, location, billing and heartbeat fields apply to deployed instances.</Box>}
    <ResourceFacts instance={current} now={now} />
    {!!configurationRows.length && <ExpandableSection headerText="Binding configuration">
      <SpaceBetween size="m"><Table items={configurationRows} columnDefinitions={[
        { id: "field", header: "Binding field", cell: item => item.field },
        { id: "value", header: "Recorded value", cell: item => <span className="operations-config-value">{item.value}</span> },
      ]} wrapLines />
      {current.configuration_digest && <div><Box variant="awsui-key-label">Configuration</Box><HashValue value={current.configuration_digest} friendly="Recorded configuration" /></div>}
      <AigpLink aigp={instance.capability}>Inspect {instance.capability} contracts and configuration inputs</AigpLink>
      {ownerConfiguration ? <><Box variant="awsui-key-label">Reviewed owner configuration</Box><pre>{JSON.stringify(ownerConfiguration, null, 2)}</pre></>
        : <Box color="text-body-secondary">No reviewed owner configuration has been registered for this binding. Configure its capability in Control before attributing native provider settings to it.</Box>}
      </SpaceBetween>
    </ExpandableSection>}
    <ErrorMessage error={query.error} retry={() => { void query.refetch(); }} />
    {query.isLoading && <Box color="text-body-secondary">Loading resource events and evidence…</Box>}
    {query.data && <ResourceSignals detail={query.data} refresh={{ onRefresh: () => { void query.refetch(); }, refreshing: query.isFetching, refreshedAt: query.dataUpdatedAt }} />}
    {current.delivery_setup_snapshot && <ExpandableSection headerText="Deployment delivery setup"><pre>{JSON.stringify(current.delivery_setup_snapshot, null, 2)}</pre></ExpandableSection>}
    <ExpandableSection headerText="Configuration and lineage">
      <SpaceBetween size="m"><div className="operations-signal-help"><SignalHelp title="Configuration and lineage">The exact scoped resource projection, referenced control or system versions, immutable source/digest references, and original delivery setup where recorded. A control binding does not imply a deployed service.</SignalHelp></div>
        <Lineage refs={instance.lineage_refs.map((value, index) => ({ label: `Reference ${index + 1}`, value }))} />
        <pre>{JSON.stringify(query.data?.instance ?? instance, null, 2)}</pre></SpaceBetween>
    </ExpandableSection>
    {location.pathname !== "/observability" && <RouterLink onClick={onOpenWorkspace} to={`/observability?${workspaceParameters}`}>Open full observability workspace</RouterLink>}
  </aside>;
}

function useOperations(enabled = true) {
  const scope = useScope(), applicationRef = scope.authorityApplicationRef ?? scope.applicationRef, environmentRef = scope.environmentRef;
  const { principal } = useContext(UseCasesContext);
  return useQuery({ queryKey: ["operations-dashboard", applicationRef, environmentRef,
    JSON.stringify([principal?.subject, principal?.actions, principal?.scope_refs, principal?.action_scope_refs])],
    queryFn: () => api.operationsDashboard(applicationRef, environmentRef), enabled, refetchInterval: enabled ? 30_000 : false });
}
function useResourceSelection(instances: ResourceInstance[]) {
  const location = useLocation(), navigate = useNavigate();
  const ref = new URLSearchParams(location.search).get("resource") ?? "";
  const selected = instances.find(instance => instance.resource_ref === ref);
  const select = (value: string) => navigate({ pathname: location.pathname, search: resourceSearch(location.search, value), hash: location.hash });
  return { selected, requestedRef: ref, select };
}

// The Dashboards page: one tab per dashboard choice; the caller supplies the activities tab.
export function OperationsDashboard({ activitiesContent, pages = {} }: {
  activitiesContent?: ReactNode;
  pages?: Partial<Record<"releases" | "controls", ReactNode>>;  // ?tab= pages linked from the pill row (Releases, Controls in action)
}) {
  const now = useNow(), location = useLocation(), navigate = useNavigate();
  const pageTab = new URLSearchParams(location.search).get("tab") as "releases" | "controls" | null;
  const page = pageTab ? pages[pageTab] : undefined;
  // Overview is the start tab; a resource bookmark opens Inventory, where its inspector is.
  const requestedDashboard = dashboardTab(location.search) ?? (new URLSearchParams(location.search).has("resource") ? "fleet" : "overview");
  // Overview reads what Health reads (the attention rows and health readings); Controls makes its own reads.
  const portfolio = useDashboardPortfolio(page ? undefined : requestedDashboard === "overview" ? "health" : requestedDashboard);
  const principal = portfolio.context.principal;
  const canObserve = portfolio.workspaces.some(workspace => ["fleet:read", "execute:read"].some(action => dashboardWorkspaceAllowed(principal, workspace, action)));
  const controlRead = portfolio.workspaces.some(workspace => dashboardWorkspaceAllowed(principal, workspace, "control:read"));
  const showObservations = !page && canObserve && ["overview", "fleet", "health", "finops", "models", "usecases"].includes(requestedDashboard);
  const [selectedGroup, setSelectedGroup] = useState("");
  const [capability, setCapability] = useState("");
  const instanceRows = portfolio.snapshots.flatMap(snapshot => {
    const records = new Map<string, ResourceInstance>();
    snapshot.operations?.groups.flatMap(group => group.instances).forEach(instance => records.set(instance.resource_ref, instance));
    snapshot.insights?.assets.items.forEach(asset => { if (asset.instance) records.set(asset.instance.resource_ref, asset.instance); });
    return [...records.values()].map(instance => ({ instance, workspace: snapshot.workspace }));
  });
  const instances = instanceRows.map(row => row.instance);
  const workspaceFor = (instance: ResourceInstance) => instanceRows.find(row => row.instance === instance)?.workspace ?? portfolio.ownerFor(instance);
  const instanceKey = (instance: ResourceInstance) => { const workspace = workspaceFor(instance); return workspace ? resourceViewKey(instance, workspace) : instance.resource_ref; };
  const workspaceCell = (instance: ResourceInstance) => { const workspace = workspaceFor(instance); return workspace ? dashboardWorkspaceLabel(workspace) : "Workspace not available"; };
  const params = new URLSearchParams(location.search), requestedRef = params.get("resource") ?? "", requestedWorkspace = params.get("resource_workspace");
  const matching = instanceRows.filter(row => row.instance.resource_ref === requestedRef && (!requestedWorkspace || row.workspace.safeRef === requestedWorkspace));
  // A raw ID cannot establish ownership while another selected workspace is
  // still loading or unavailable. Qualified bookmarks carry their own authority.
  const canResolve = Boolean(requestedWorkspace) || !portfolio.isLoading && !portfolio.errors.length;
  const selection = { requestedRef, selected: canResolve && matching.length === 1 ? matching[0].instance : undefined,
    select: (instance: ResourceInstance | "") => {
      const next = new URLSearchParams(resourceSearch(location.search, instance ? instance.resource_ref : ""));
      const workspace = instance && workspaceFor(instance);
      if (workspace) next.set("resource_workspace", workspace.safeRef); else next.delete("resource_workspace");
      navigate({ pathname: location.pathname, search: next.toString(), hash: location.hash });
    } };
  const inspector = (instance: ResourceInstance, closable = false) => {
    const workspace = workspaceFor(instance);
    return workspace ? <OperationsInspector key={resourceViewKey(instance, workspace)} instance={instance}
      allocatedScope={{ applicationRef: workspace.authorityApplicationRef, environmentRef: workspace.environmentRef }}
      onOpenWorkspace={() => portfolio.context.onSelect(workspace.safeRef)} onClose={closable ? () => selection.select("") : undefined} /> : <Empty>This instance has no unambiguous authorized workspace.</Empty>;
  };
  const perWorkspace = (content: ReactNode) => <SpaceBetween size="l">{portfolio.snapshots.map(snapshot => <section key={snapshot.workspace.safeRef} aria-label={dashboardWorkspaceLabel(snapshot.workspace)}>
    <Header variant="h2">{dashboardWorkspaceLabel(snapshot.workspace)}</Header>
    {snapshot.insights || requestedDashboard === "activities"
      ? <WorkspaceInsight snapshot={snapshot} portfolio={portfolio}>{content}</WorkspaceInsight>
      : <Empty>No dashboard data for this use case: your role cannot read it, or no reading came back. Ask the platform team if you expected data.</Empty>}</section>)}</SpaceBetween>;
  const groups = OPERATION_GROUPS.map(group => ({ ...group, instances: instances.filter(instance => groupId(instance.group_id) === group.id) }));
  const activeGroup = groups.find(group => group.id === selectedGroup);
  const available = groupCapabilities(selectedGroup);
  const groupInstances = activeGroup?.instances.filter(instance => !capability || instance.capability === capability) ?? [];
  const fleet = portfolio.snapshots.flatMap(snapshot => (snapshot.operations?.fleet ?? []).map(row => ({ ...row, workspace: snapshot.workspace })));
  const attention = fleet.filter(row => deploymentNeedsAttention(row, now));
  const health = portfolio.snapshots.flatMap(snapshot => (snapshot.operations?.health ?? []).map(row => ({ ...row, workspace: snapshot.workspace })));
  // Health counts for the summary: the component readings this view already shows, an expired reading counted as expired.
  const healthCounts = [...health.reduce((counts, row) => { const status = Date.parse(row.expires_at) <= now ? "expired" : row.status;
    return counts.set(status, (counts.get(status) ?? 0) + 1); }, new Map<string, number>())];
  const query = { data: portfolio.operations.length ? { health, pending_reviews: portfolio.operations.filter(item => item.pending_reviews > 0).length,
    observed_at: [...portfolio.operations].sort((a,b) => Date.parse(a.observed_at) - Date.parse(b.observed_at))[0].observed_at,
    cost_status: portfolio.operations.every(item => item.cost_status === "observed") ? "observed" : "unavailable" } : undefined,
    isLoading: portfolio.isLoading, isFetching: portfolio.isLoading, error: null, refetch: portfolio.refetch };
  const on = (id: string) => requestedDashboard === id;  // mount only the open tab, so a closed tab makes no reads
  const choices = DASHBOARD_CHOICES.filter(choice => choice.id === "activities" ? activitiesContent !== undefined
    : choice.id === "models" ? canObserve || controlRead : choice.id === "usecases" || choice.id === "overview" || canObserve);
  const selectedDashboard = choices.find(choice => choice.id === requestedDashboard);
  const selectedRefs = portfolio.selected.map(workspace => workspace.safeRef).join("|");
  useEffect(() => { setSelectedGroup(""); setCapability(""); }, [selectedRefs]);
  useEffect(() => { if (selection.selected) setSelectedGroup(groupId(selection.selected.group_id)); }, [selection.selected?.resource_ref, requestedWorkspace]);
  const open = (id: string) => { setSelectedGroup(selection.selected ? groupId(selection.selected.group_id) : ""); setCapability("");
    const search = new URLSearchParams(dashboardSearch(location.search, id)); search.delete("tab");
    navigate({ pathname: location.pathname, search: search.toString(), hash: location.hash }); window.scrollTo?.(0, 0); };
  // Scope of the native figures: every native use case, or those of the selected workspaces.
  // shortcut: matches a native use-case ref (use-case:<id>) to a workspace by its application ref in use-case form, safe
  // ref or label; a typed link when the API carries one.
  const figures = useNativeFigures(ref => portfolio.selection.mode === "all"
    || portfolio.selected.some(workspace => [useCaseRefOf(workspace.applicationRef), workspace.applicationRef, workspace.safeRef, workspace.label].includes(ref)));
  const sizes = (rows: { label: string }[]) => [...rows.reduce((map, row) => map.set(row.label, (map.get(row.label) ?? 0) + 1), new Map<string, number>())]
    .map(([label, count]) => ({ label, count }));
  const facts: OverviewFacts = { attention: query.data ? attention.length : undefined, healthCounts,
    bindings: query.data ? sizes(instances.filter(instance => instance.model_refs.length || instance.capability === "inference").map(instance => ({ label: workspaceCell(instance) }))) : undefined,
    groups: query.data ? groups.filter(group => group.instances.length).map(group => ({ label: group.label, count: group.instances.length })) : undefined };
  const current = page ? undefined : selectedDashboard;
  const title = page ? (pageTab === "releases" ? "Releases" : "Controls in action") : current?.label ?? "Dashboards";
  return <div className="operations-surface"><SpaceBetween size="l">
    <nav className="dashboard-pills" aria-label="Dashboards">
      {choices.map(choice => <RouterLink key={choice.id} className="dashboard-pill" aria-current={current?.id === choice.id ? "page" : undefined}
        to={{ pathname: location.pathname, search: (() => { const q = new URLSearchParams(dashboardSearch(location.search, choice.id)); q.delete("tab"); return q.toString(); })() }}>{choice.label}</RouterLink>)}
      {(Object.keys(pages) as ("releases" | "controls")[]).map(id => <RouterLink key={id} className="dashboard-pill" aria-current={pageTab === id ? "page" : undefined}
        to={{ pathname: location.pathname, search: (() => { const q = new URLSearchParams(location.search); q.set("tab", id); q.delete("dashboard"); return q.toString(); })() }}>
        {id === "releases" ? "Releases" : "Controls in action"} ↗</RouterLink>)}
    </nav>
    {(page || current?.id !== "overview") && <button type="button" className="operations-text-link dashboard-back" onClick={() => open("overview")}>← Overview</button>}
    <Header variant="h1" description={page ? undefined : current?.description}
      actions={!page && <SpaceBetween direction="horizontal" size="xs" alignItems="center">
        <Box variant="small" color="text-body-secondary">{query.data ? `Snapshot ${time(query.data.observed_at)}` : "Charts daily"} · Blocked requests live</Box>
        <DashboardScopeSelect portfolio={portfolio} />
        {showObservations && <Button loading={query.isFetching} onClick={() => { void query.refetch(); }}>Refresh observations</Button>}</SpaceBetween>}>{title}</Header>
    {page ?? <>
    <DashboardSelectionBar portfolio={portfolio} />
    {showObservations && <ErrorMessage error={query.error} retry={() => { void query.refetch(); }} />}
    {!selectedDashboard ? <Empty>No dashboards are available for your current role and scope.</Empty> : <BoxedPage>
    {selectedDashboard.id === "health" && showObservations && <>
    {/* Importance order: what needs attention first, then reviews, running and registered deployments. */}
    <div className="operations-summary" aria-label="Fleet observation summary">
      <span><strong>{query.data ? attention.length : "—"}</strong> need attention or observation</span><span><strong>{query.data?.pending_reviews ?? "—"}</strong> workspaces with pending human reviews</span>
      <span><strong>{query.data ? fleet.filter(row => deploymentObservation(row, now) === "Observed running").length : "—"}</strong> observed running</span><span><strong>{query.data ? fleet.length : "—"}</strong> registered deployments</span>
      <span>Snapshot {query.data ? time(query.data.observed_at) : "loading"}</span>
    </div>
    <KpiStrip label="Health counts">
      <Kpi label="Deployments needing attention" value={query.data ? attention.length : "—"} tone={attention.length ? "warn" : "ok"} />
      {healthCounts.map(([status, count]) => <Kpi key={status} label={`Components ${status.replaceAll("_", " ")}`} value={count} tone={status === "healthy" ? "ok" : "warn"} />)}
      <Kpi label="Component readings" value={query.data ? health.length : "—"} />
    </KpiStrip></>}
    {selectedDashboard.id === "finops" && <CostHeadline figures={figures} />}
    {[
      { id: "overview", label: "Overview", content: on("overview") ? <DashboardOverview choices={choices} facts={facts} figures={figures} onOpen={open} /> : null },
      { id: "blocked", label: "Blocked requests", content: on("blocked") ? <BlockedRequests figures={figures} useCase={portfolio.selected.length === 1 ? portfolio.selected[0].applicationRef : undefined} /> : null },
      { id: "health", label: "Health", content: on("health") ? <BoxSection title="Health" note="readings first, then charts and attention by use case">
        <Panel open tone="attention" title={<Title>Needs attention</Title>} chip={<Chip tone={attention.length ? "warn" : "ok"}>{`${attention.length} deployments`}</Chip>} summary="Registered deployments that need a look under their current observation."><Table items={attention} trackBy={row => JSON.stringify([row.workspace.safeRef, row.deployment_ref])} wrapLines
          empty={<Empty>{fleet.length ? "No registered deployment requires attention under its current observation." : "No registered deployments have health evidence yet."}</Empty>}
          columnDefinitions={[
            { id: "workspace", header: "Use case", cell: row => dashboardWorkspaceLabel(row.workspace) },
            { id: "system", header: "System", cell: row => <Ref value={row.system_ref} /> },
            { id: "runtime", header: "Runtime", cell: row => deploymentObservation(row, now) },
            { id: "health", header: "Health", minWidth: 110, cell: row => <ReadableStatus value={row.health_status} /> },
            { id: "telemetry", header: "Telemetry", minWidth: 100, cell: row => <span className="operations-readable-status">{row.telemetry_status}</span> },
            { id: "next", header: "Next step", cell: row => <RouterLink onClick={() => portfolio.context.onSelect(row.workspace.safeRef)} to={`/observability?${new URLSearchParams({ resource: instanceRows.find(item => item.workspace.safeRef === row.workspace.safeRef && item.instance.deployment_ref === row.deployment_ref)?.instance.resource_ref ?? row.deployment_ref, application: row.workspace.authorityApplicationRef, environment: row.workspace.environmentRef })}`}>Inspect evidence</RouterLink> },
          ]} /></Panel>
        <RouterLink to="/hitl">Review human decisions and escalations</RouterLink>
        <Panel open title={<Title>Component health observations</Title>} chip={<Chip tone="info">{`${health.length} readings`}</Chip>} summary="Each component's latest health reading and how long it stays valid."><Table items={query.data?.health ?? []} trackBy={row => JSON.stringify([row.workspace.safeRef, row.component_ref])} wrapLines
          empty={<Empty>No component health readings yet: they appear after the first health check. No reading does not mean healthy.</Empty>}
          columnDefinitions={[
            { id: "workspace", header: "Use case", cell: row => dashboardWorkspaceLabel(row.workspace) },
            { id: "component", header: "Component", cell: row => <Ref value={row.component_ref} /> },
            { id: "status", header: "Status", minWidth: 110, cell: row => <ReadableStatus value={Date.parse(row.expires_at) <= now ? "expired" : row.status} /> },
            { id: "reason", header: "Reasons", cell: row => row.reason_codes.join(", ") || "No reason codes" },
            { id: "time", header: "Observed / valid until", cell: row => <>{time(row.observed_at)}<small className="operations-subtext">{time(row.expires_at)}</small></> },
          ]} /></Panel>
        <Panel open title="Runtime charts" chip={<Chip tone="info">charts</Chip>} summary="Runtime charts over the selected use cases."><DashboardCharts insights={portfolio.insights} operations={portfolio.operations} workspaceLabels={portfolio.workspaceLabels} mode="runtime" loading={portfolio.isLoading} /></Panel>
        <Panel open title="Attention by use case" chip={<Chip tone="info">{`${portfolio.snapshots.length} use cases`}</Chip>} summary="Unhealthy or stale items and waiting decisions in each use case.">{perWorkspace(<EnterpriseAttention />)}</Panel>
      </BoxSection> : null },
      { id: "usecases", label: "Usage", content: on("usecases") ? <BoxSection title="Usage" note="what exists first, then activity">
        <Panel open title="Your use cases" chip={<Chip tone="info">{`${portfolio.selected.length} selected`}</Chip>} summary="Each use case, where it runs and its readings."><UseCasesDashboard portfolio={portfolio} /></Panel>
        <Panel open title="Daily activity" chip={<Chip tone="info">daily</Chip>} summary="Requests and runs per day for the native use cases."><DailyActivityCharts /></Panel></BoxSection> : null },
      { id: "finops", label: "Cost", content: on("finops") ? <BoxSection title="Cost" note="cost first, then charts and observations">
        <Panel open title={<Title>Estimated cost</Title>} chip={<Chip tone="info">estimate, list price</Chip>} summary="Each native use case's whole-stack usage plus the AIGP platform's own, priced at list price by the hourly cost rollup. An estimate: it does not include discounts, credits or tax."><EstimatedCost /></Panel>
        <Panel open title="Cost charts" chip={<Chip tone="info">charts</Chip>} summary="FinOps charts over the selected use cases."><DashboardCharts insights={portfolio.insights} operations={portfolio.operations} workspaceLabels={portfolio.workspaceLabels} mode="finops" loading={portfolio.isLoading} /></Panel>
        <Panel open title="FinOps by use case" chip={<Chip tone="info">{`${portfolio.snapshots.length} use cases`}</Chip>} summary="Budgets and spend in each use case.">{perWorkspace(<EnterpriseFinops />)}</Panel>
        <Panel open title={<Title>Cost observations</Title>} chip={<Chip tone={query.data?.cost_status === "observed" ? "ok" : "warn"}>{query.data?.cost_status ?? "unavailable"}</Chip>} summary="Costs require scoped adopter usage or billing observations. No estimate is substituted for missing evidence."><ExpandableSection headerText="Resource billing observations" defaultExpanded><SpaceBetween size="m">
        <ReadableStatus value={query.data?.cost_status ?? "unavailable"} />
        <Table items={instances.filter(instance => instance.cost)} trackBy={instanceKey} wrapLines empty={<Empty>No cost readings yet: no FinOps ledger or billing adapter is connected. Ask the platform team to connect one.</Empty>}
          columnDefinitions={[
            { id: "workspace", header: "Use case", cell: workspaceCell },
            { id: "resource", header: "Resource", minWidth: 150, cell: item => <button type="button" className="operations-text-link" onClick={() => selection.select(item)}>{item.label}</button> },
            { id: "cost", header: "Recorded cost", minWidth: 150, cell: item => <>{item.cost!.amount.toFixed(2)} {item.cost!.currency}</> },
            { id: "freshness", header: "Current evidence", minWidth: 175, cell: item => Date.parse(item.cost!.expires_at) <= now ? "Expired · refresh billing evidence" : "Within observation validity" },
            { id: "window", header: "Window", minWidth: 225, cell: item => <>{time(item.cost!.window_start)} – {time(item.cost!.window_end)}</> },
            { id: "source", header: "Source", minWidth: 160, cell: item => <Ref value={item.cost!.source} /> },
          ]} />
        <AigpLink aigp="finops">Budget reservations, attribution and reconciliation</AigpLink>
        {selection.selected && inspector(selection.selected, true)}
      </SpaceBetween></ExpandableSection></Panel></BoxSection> : null },
      { id: "controls", label: "Controls", content: on("controls") ? <BoxSection title="Controls" note="one chart per control"><ControlCharts /></BoxSection> : null },
      { id: "models", label: "Models and routes", content: on("models") ? <BoxSection title="Models and routes">
        {canObserve && <Panel open title={<Title>Model & inference bindings</Title>} chip={<Chip tone="info">{`${instances.filter(instance => instance.model_refs.length || instance.capability === "inference").length} bindings`}</Chip>} summary="The models each use case is set up to use. This does not show that the provider offers the model or that it gets traffic.">
        <Table items={instances.filter(instance => instance.model_refs.length || instance.capability === "inference")} trackBy={instanceKey} wrapLines
          empty={<Empty>No configured model bindings are available in the selected use cases.</Empty>}
          columnDefinitions={[
            { id: "workspace", header: "Use case", cell: workspaceCell },
            { id: "resource", header: "Instance", cell: item => <button type="button" className="operations-text-link" onClick={() => selection.select(item)}>{item.label}</button> },
            { id: "models", header: "Model / inference references", cell: item => item.model_refs.length ? item.model_refs.map(ref => <Ref key={ref} value={ref} />) : "No inference requirement recorded" },
            { id: "runtime", header: "Runtime bindings", cell: item => item.runtime_refs.length ? item.runtime_refs.map(ref => <Ref key={ref} value={ref} />) : "No runtime requirement recorded" },
            { id: "state", header: "Binding state", cell: item => <ReadableStatus value={item.status} /> },
          ]} /><AigpLink aigp="inference">Inspect inference contracts</AigpLink>
        {selection.selected && inspector(selection.selected, true)}
      </Panel>}
        {controlRead && <Panel open title="Access & routes" chip={<Chip tone="info">{`${portfolio.snapshots.length} use cases`}</Chip>} summary="Who can do what, and the routes each use case may call.">{perWorkspace(<EnterpriseAccess />)}</Panel>}
      </BoxSection> : null },
      { id: "fleet", label: "Inventory", content: on("fleet") ? <div className={`operations-layout ${selection.selected ? "has-inspector" : ""}`}>
        <div className="operations-main"><BoxSection title="Inventory" note="assets first, then the architecture, instances and infrastructure">
          <Panel open title="Assets" chip={<Chip tone="info">{`${instances.length} instances`}</Chip>} summary="The registered assets of the selected use cases."><EnterpriseAssets insights={portfolio.insights} workspaceLabels={portfolio.workspaceLabels} loading={portfolio.isLoading}
        canResolveUnqualified={!portfolio.isLoading && !portfolio.errors.length} renderInspector={instance => inspector(instance)} /></Panel>
          <Panel open title={<Title>Enterprise architecture</Title>} chip={<Chip tone="info">{`${groups.length} groups`}</Chip>} summary="How the AIGP capability groups fit together. Lines show how parts connect, not live traffic.">
          <div className="operations-architecture" aria-label="AIGP architectural groups">
            <svg className="operations-architecture-lines" viewBox="0 0 800 300" preserveAspectRatio="none" aria-hidden="true"><path d="M120 150H680M400 45V255M120 65V235M680 65V235" /></svg>
            {groups.map(group => <button key={group.id} type="button" className={`operations-group ${selectedGroup === group.id ? "selected" : ""}`}
              aria-pressed={selectedGroup === group.id} onClick={() => { setSelectedGroup(group.id); setCapability(""); selection.select(""); }}>
              <ResourceIcon capability={group.id} /><strong>{group.label}</strong>
              <span>{group.instances.length} registered or configured instances</span><span>{groupCapabilities(group.id).length} available capabilities</span>
            </button>)}
          </div>
          <div className="operations-provider-legend"><img src="/architecture-icons/amazon-bedrock-agentcore.svg" alt="" /><img src="/architecture-icons/aws-iam.svg" alt="" /><img src="/architecture-icons/amazon-cloudwatch.svg" alt="" />
            <span>AWS service icons appear on AWS instances. AIGP contracts also support other adopter providers.</span></div>
        </Panel>
        {activeGroup ? <Panel open title={<Title>{activeGroup.label}</Title>} chip={<Chip tone="info">{`${groupInstances.length} instances`}</Chip>} summary="Choose a capability, then an instance to see its setup and readings.">
          <div className="operations-capabilities" role="group" aria-label="Filter architectural capabilities">
            <Button variant={!capability ? "primary" : "normal"} onClick={() => setCapability("")}>All instances</Button>
            {available.map(entry => <Button key={entry.name} variant={capability === entry.name ? "primary" : "normal"} onClick={() => setCapability(entry.name)}>{entry.title}</Button>)}
          </div>
          <Table trackBy={instanceKey} items={groupInstances} loading={query.isLoading} wrapLines
            empty={<Empty>No {capability || "capability"} instances are registered in this group. Available architecture does not imply a deployed resource.</Empty>}
            columnDefinitions={[
              { id: "workspace", header: "Use case", cell: workspaceCell },
              { id: "instance", header: "Instance", cell: item => <button className="operations-instance-link" type="button" onClick={() => selection.select(item)}><ResourceIcon capability={item.capability} provider={item.provider} /><span>{item.label}<small>{item.resource_ref}</small></span></button> },
              { id: "capability", header: "Capability", cell: item => item.capability },
              { id: "status", header: "Recorded state", cell: item => <><ReadableStatus value={item.status} /><small className="operations-subtext">{item.instance_kind.replaceAll("-", " ")}</small></> },
              { id: "version", header: "Version", cell: item => displayUnknown(item.version) },
            ]} />
          {!!capability && <div className="operations-capability-guide"><AigpLink aigp={capability}>Inspect capability contracts and integrations</AigpLink></div>}
        </Panel> : <Panel open title="Instances" chip={<Chip>no group selected</Chip>} summary="Select an architecture group to see its instances."><Empty>Select an architecture group to see its instances. No runtime group is selected automatically.</Empty></Panel>}
        <Panel open title="Instances, configuration and lineage" chip={<Chip tone="info">{`${fleet.length} deployments`}</Chip>} summary="Every registered deployment with its lineage."><ExpandableSection headerText="Registered deployment inventory"><FleetHealth embedded suppliedRows={fleet} loading={portfolio.isLoading}
          workspaceForRow={row => { const owned = fleet.find(item => item === row)?.workspace;
            return owned ? { safeRef: owned.safeRef, label: dashboardWorkspaceLabel(owned) } : undefined; }}
          renderWithinWorkspace={(row, details) => { const workspace = fleet.find(item => item === row)?.workspace;
            const snapshot = portfolio.snapshots.find(item => item.workspace.safeRef === workspace?.safeRef);
            return snapshot ? <WorkspaceInsight snapshot={snapshot} portfolio={portfolio}>{details}</WorkspaceInsight> : <Empty>Details are not available here: select this instance from its own use case.</Empty>; }} /></ExpandableSection></Panel>
          <Panel open title="Infrastructure by use case" chip={<Chip tone="info">{`${portfolio.snapshots.length} use cases`}</Chip>} summary="The infrastructure readings of each use case.">{perWorkspace(<EnterpriseInfrastructure />)}</Panel></BoxSection></div>
        {selection.selected && inspector(selection.selected, true)}
      </div> : null },
      { id: "activities", label: "Activities", content: on("activities") ? <BoxSection title="Activities"><Panel open title="Activities" chip={<Chip tone="info">{`${portfolio.snapshots.length} use cases`}</Chip>} summary="Recent work, waiting handoffs, and where to act on them.">{perWorkspace(activitiesContent)}</Panel></BoxSection> : null },
    ].find(tab => tab.id === selectedDashboard.id)?.content}</BoxedPage>}</>}
    {!!selection.requestedRef && !selection.selected && !query.isLoading && !query.error && <Alert type="warning">This resource is not available in the selected use cases, or its reference is ambiguous. Select an instance from its authorized workspace.</Alert>}
  </SpaceBetween></div>;
}

// The Observability page for readers with fleet:read or execute:read.
export function Observability({ embedded = false }: { embedded?: boolean } = {}) {
  const scope = useScope(), fleetRead = usePermission("fleet:read"), executeRead = usePermission("execute:read"), { principal } = useContext(UseCasesContext);
  const canRead = fleetRead || executeRead;
  const query = useOperations(canRead), location = useLocation(), navigate = useNavigate();
  const instances = query.data?.groups.flatMap(group => group.instances) ?? [];
  const selection = useResourceSelection(instances);
  const allocatedScope = { applicationRef: scope.authorityApplicationRef ?? scope.applicationRef, environmentRef: scope.environmentRef };
  const bookmarkParameters = new URLSearchParams(location.search);
  const allocatedBookmark = bookmarkParameters.get("application") === allocatedScope.applicationRef
    && bookmarkParameters.get("environment") === allocatedScope.environmentRef;
  const bookmarked = useQuery({
    queryKey: ["operation-resource", allocatedScope.applicationRef, allocatedScope.environmentRef, selection.requestedRef, "allocated",
      JSON.stringify([principal?.subject, principal?.actions, principal?.scope_refs, principal?.action_scope_refs])],
    queryFn: () => api.operationResource(selection.requestedRef, allocatedScope.applicationRef, allocatedScope.environmentRef),
    enabled: canRead && allocatedBookmark && Boolean(selection.requestedRef && allocatedScope.applicationRef && allocatedScope.environmentRef)
      && !selection.selected && !query.isLoading && !query.error,
    refetchInterval: 15_000,
  });
  const selected = selection.selected ?? (allocatedBookmark ? bookmarked.data?.instance : undefined);
  const [filter, setFilter] = useState("");
  const filtered = instances.filter(instance => [instance.label, instance.capability, instance.resource_ref].join(" ").toLowerCase().includes(filter.trim().toLowerCase()));
  return <div className="operations-surface"><SpaceBetween size="l">
    {!embedded && <Header variant="h1" description="Follow persisted events and evidence for one authorized resource at a time. Native traces and logs show their adapter availability.">Observability</Header>}
    <ErrorMessage error={query.error} retry={() => { void query.refetch(); }} />
    {!selection.selected && allocatedBookmark && <ErrorMessage error={bookmarked.error} retry={() => { void bookmarked.refetch(); }} />}
    <div className="observability-band">
      <FormField label="Find a resource"><Input value={filter} onChange={({ detail }) => setFilter(detail.value)} placeholder="Name, capability or reference" /></FormField>
      <dl aria-label="Observability scope">
        <div><dt>Showing</dt><dd>{query.isLoading ? "Loading" : `${filtered.length} of ${instances.length} resources`}</dd></div>
        <div><dt>Access</dt><dd><span className="observability-badge">view only</span></dd></div>
      </dl>
    </div>
    <div className="observability-workspace">
      <section aria-label="Observed resources" className="observability-resources">
        <h2>Resources</h2>
        <div className="observability-resource-list">{filtered.map(instance => <button type="button" key={instance.resource_ref} aria-pressed={instance === selection.selected} onClick={() => selection.select(instance.resource_ref)}>
          <ResourceIcon capability={instance.capability} provider={instance.provider} /><span><strong>{instance.label}</strong><small>{instance.capability} · {instance.instance_kind.replaceAll("-", " ")}</small></span><ReadableStatus value={instance.status} />
        </button>)}</div>
        {!filtered.length && <Empty>{query.isLoading ? "Loading authorized resources…" : "No authorized resources match your search."}</Empty>}
      </section>
      {selected ? <OperationsInspector key={selected.resource_ref} instance={selected} allocatedScope={allocatedScope}
        onClose={() => navigate({ pathname: location.pathname, search: resourceSearch(location.search, ""), hash: location.hash })} /> :
        <Container header={<Header variant="h2">Select a resource</Header>}><Empty>{bookmarked.isFetching ? "Loading this exact scoped resource…" : selection.requestedRef ? "This resource is not available in the selected scope. Choose an authorized resource." : "Choose an instance to inspect events, traces, logs, evidence and lineage."}</Empty></Container>}
    </div>
  </SpaceBetween></div>;
}

function HumanDecision({ item, onFinished }: { item: HumanReviewItem; onFinished: (result: HumanDecisionResult) => void }) {
  const session = useSession(), scope = useScope(), now = useNow();
  const canDecide = usePermission("hitl:decide"), queryClient = useQueryClient(), mounted = useRef(false);
  useEffect(() => { mounted.current = true; return () => { mounted.current = false; }; }, []);
  const [decision, setDecision] = useState("approve"), [reason, setReason] = useState("");
  const [payload, setPayload] = useState(""), [editing, setEditing] = useState(false), [needsRefresh, setNeedsRefresh] = useState(false);
  const expired = item.expired || Boolean(item.review.expires_at && Date.parse(item.review.expires_at) <= now);
  const configured = item.resolution_status === "available";
  const object = { expected_digest: item.digest, decision, reason };
  const text = editing ? payload : JSON.stringify(object, null, 2);
  let parsed: { expected_digest: string; decision: "approve" | "reject" | "escalate"; reason: string } | undefined;
  let validation = "";
  try {
    const value = JSON.parse(text);
    if (!value || typeof value !== "object" || Array.isArray(value) || Object.keys(value).some(key => !["expected_digest", "decision", "reason"].includes(key))
      || value.expected_digest !== item.digest || !["approve", "reject", "escalate"].includes(value.decision)
      || typeof value.reason !== "string" || !value.reason.trim() || value.reason.length > 1000) {
      validation = "Keep the current review digest, choose approve, reject or escalate, and enter a reason of 1–1000 characters.";
    } else parsed = value;
  } catch { validation = "Enter a valid JSON decision object."; }
  const action = useMutation({ mutationFn: (origin: { body: NonNullable<typeof parsed>; isCurrentSession: () => boolean; applicationRef: string; environmentRef: string }) => {
    if (!origin.isCurrentSession() || origin.applicationRef !== scope.applicationRef || origin.environmentRef !== scope.environmentRef)
      throw new Error("Your workspace or session changed. Review this decision again.");
    return api.decideHumanReview(item.review.review_ref, origin.body);
  }, onSuccess: async (result, origin) => {
    if (mounted.current && origin.isCurrentSession()) onFinished(result);
    await Promise.all([queryClient.invalidateQueries({ queryKey: ["human-reviews"] }), queryClient.invalidateQueries({ queryKey: ["operations-dashboard"] })]);
  }, onError: error => { if (error instanceof api.ApiError && error.status === 409) setNeedsRefresh(true); } });
  return <SpaceBetween size="m">
    <Header variant="h2">{item.review.task_type}</Header><ReadableStatus value={expired ? "expired" : item.review.state} />
    <dl className="operations-facts"><div><dt>Assigned reviewer</dt><dd>{displayUnknown(item.review.assigned_to_ref)}</dd></div><div><dt>Created</dt><dd>{time(item.review.created_at)}</dd></div><div><dt>Expires</dt><dd>{time(item.review.expires_at)}</dd></div></dl>
    <Lineage refs={[{ label: "Review", value: item.review.review_ref }, { label: "Payload", value: item.review.payload_ref }, { label: "Review content", value: item.digest, friendly: "Current review content" }]} />
    {!configured && <Alert type="info">The application has no human decision resolver connected. This review stays pending until its adopter connects the resolution boundary.</Alert>}
    {needsRefresh && <Alert type="warning">This review changed. Close it and refresh the queue before preparing another decision.</Alert>}
    {!canDecide && <Box color="text-body-secondary">Your role can inspect this review. A reviewer with the human decision permission must apply a decision.</Box>}
    <div className="human-decision-fields">
      <FormField label="Decision"><Select disabled={action.isPending || editing} selectedOption={{ value: decision, label: decision === "approve" ? "Approve" : decision === "reject" ? "Reject" : "Escalate" }}
        options={[{ value: "approve", label: "Approve" }, { value: "reject", label: "Reject" }, { value: "escalate", label: "Escalate" }]} onChange={({ detail }) => setDecision(detail.selectedOption.value!)} /></FormField>
      <FormField label="Decision reason"><Textarea disabled={action.isPending || editing} value={reason} onChange={({ detail }) => setReason(detail.value)} rows={3} placeholder="Explain the human decision." /></FormField>
    </div>
    <ExpandableSection headerText="Review editable decision payload">
      <FormField label="Human decision JSON" errorText={validation}><Textarea value={text} rows={8} disabled={action.isPending} onChange={({ detail }) => { setEditing(true); setPayload(detail.value); }} /></FormField>
      {editing && <Button disabled={action.isPending} onClick={() => { setEditing(false); setPayload(""); }}>Return to visual decision</Button>}
    </ExpandableSection>
    <ErrorMessage error={action.error} />
    <Button variant="primary" loading={action.isPending} disabled={!parsed || !canDecide || !item.can_decide || expired || !configured || needsRefresh || action.isPending}
      onClick={() => { if (parsed) action.mutate({ body: parsed, isCurrentSession: session.isCurrentSession, applicationRef: scope.applicationRef, environmentRef: scope.environmentRef }); }}>Apply human decision</Button>
    <ExpandableSection headerText="Review lineage references"><Lineage refs={item.lineage_refs.map((value, index) => ({ label: `Reference ${index + 1}`, value }))} /></ExpandableSection>
  </SpaceBetween>;
}

// The human review queue for the scope, refreshed every 15 s, with the decision panel.
export function HumanReviewPlane() {
  const { applicationRef, environmentRef } = useScope();
  const query = useQuery({ queryKey: ["human-reviews", applicationRef, environmentRef], queryFn: () => api.humanReviews(applicationRef, environmentRef), refetchInterval: 15_000 });
  const [selectedRef, setSelectedRef] = useState(""), [view, setView] = useState("pending");
  const [completed, setCompleted] = useState<HumanDecisionResult | undefined>();
  const now = useNow();
  const items = query.data ?? [];
  const selected = items.find(item => item.review.review_ref === selectedRef);
  const filtered = items.filter(item => view === "escalations" ? item.escalation : !item.escalation);
  return <div className="operations-surface"><SpaceBetween size="l">
    <Header variant="h1" description="Inspect scoped human decisions and escalations. Apply a decision only against the reviewed current record."
      actions={<Button loading={query.isFetching} onClick={() => { setSelectedRef(""); setCompleted(undefined); void query.refetch(); }}>Refresh review queue</Button>}>Human review</Header>
    <Alert type="info" header="Disabled for now">Frontend ready, backend not implemented: no queue is sourced and nothing creates reviews yet, so this list stays empty.</Alert>
    <ErrorMessage error={query.error} retry={() => { void query.refetch(); }} />
    {completed && <Alert type="success">Human decision recorded: {completed.decision} · {completed.state}.<Ref value={completed.decision_ref} /><Ref value={completed.authorization_decision_ref} /></Alert>}
    <BoxedPage>
    <Summary><KpiStrip label="Human review summary"><Kpi label="Pending" value={items.filter(item => !item.escalation).length} />
      <Kpi label="Escalations" value={items.filter(item => item.escalation).length} tone={items.some(item => item.escalation) ? "warn" : "ok"} /></KpiStrip></Summary>
    <Tabs activeTabId={view} i18nStrings={{ scrollLeftAriaLabel: "Show previous human review queues", scrollRightAriaLabel: "Show next human review queues" }} onChange={({ detail }) => { setView(detail.activeTabId); setSelectedRef(""); }} tabs={[
      { id: "pending", label: `Pending (${items.filter(item => !item.escalation).length})`, content: null },
      { id: "escalations", label: `Escalations (${items.filter(item => item.escalation).length})`, content: null },
    ]} />
    <div className={`operations-layout ${selected ? "has-inspector" : ""}`}>
      <BoxSection title="Queue" note="existing reviews first"><Panel title={<Title>{view === "escalations" ? "Escalation queue" : "Waiting for human input"}</Title>}
        chip={<Chip tone={filtered.length ? "warn" : "ok"}>{`${filtered.length} waiting`}</Chip>} summary="Open a review to see the record and decide.">
        <Table items={filtered} trackBy={item => item.review.review_ref} loading={query.isLoading} wrapLines
          empty={<Empty>No {view === "escalations" ? "escalations" : "pending human reviews"} are recorded in this scope.</Empty>}
          columnDefinitions={[
            { id: "review", header: "Review", cell: item => <button type="button" className="operations-text-link" onClick={() => setSelectedRef(item.review.review_ref)}>{item.review.task_type}<small className="operations-subtext">{item.review.review_ref}</small></button> },
            { id: "state", header: "State", minWidth: 110, cell: item => <ReadableStatus value={item.expired ? "expired" : item.review.state} /> },
            { id: "owner", header: "Assigned to", cell: item => displayUnknown(item.review.assigned_to_ref) },
            { id: "time", header: "Created", cell: item => time(item.review.created_at) },
            { id: "waiting", header: "Waiting", cell: item => waitingText(item.review.created_at, now) },
            { id: "source", header: "Source", cell: item => <Ref value={item.review.payload_ref ?? item.review.scope_ref} /> },
            { id: "resolution", header: "Resolution boundary", cell: item => item.resolution_status === "available" ? "Connected" : "Not connected" },
          ]} />
      </Panel></BoxSection>
      {selected && <aside className="operations-inspector" aria-label="Human review inspector"><Button onClick={() => setSelectedRef("")}>Close review</Button>
        <HumanDecision key={`${selected.review.review_ref}:${selected.digest}`} item={selected} onFinished={result => { setCompleted(result); setSelectedRef(""); }} /></aside>}
    </div>
    <BoxSection title="Automatic pauses"><Panel title="Automatic pauses" chip={<Chip tone="info">resumed by Control</Chip>} summary="Use cases the platform paused for policy violations or the monthly budget.">
      <AutomaticPauses /></Panel></BoxSection>
    </BoxedPage>
  </SpaceBetween></div>;
}
