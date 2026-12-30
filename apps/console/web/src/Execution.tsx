// Execute plane screens: release views, fleet health and deployment lineage, plus the release tab search helpers.
import { HashValue } from "./HashValue";
import { useState, type ReactNode } from "react";
import { useQuery } from "@tanstack/react-query";
import { Link as RouterLink, useLocation, useNavigate } from "react-router-dom";
import { Alert, Box, Button, Container, ExpandableSection, Header, SpaceBetween, Table, Tabs } from "@cloudscape-design/components";
import * as api from "./api";
import { Empty, ErrorMessage, JobDetail, Ref, Status, useScope } from "./ui";
import { AigpLink } from "./PlatformExplorer";
import { sourceLinkedDeployments, recordedTime } from "./operationsModel";
import "./ExecutionVisual.css";
import { BoxedPage, BoxSection, Chip, Kpi, KpiStrip, Panel, Summary } from "./Boxes";

// The Releases tab from ?view= (agents, else platform; 2.K removed Capabilities), and the search string that selects one.
export function releaseTab(search: string) {
  const view = new URLSearchParams(search).get("view");
  return view === "agents" ? view : "platform";
}
export function releaseTabSearch(search: string, view: string) {
  const params = new URLSearchParams(search);
  params.set("view", view);
  return params.toString();
}

function VisualMark({ kind }: { kind: "agent" | "target" | "control" | "check" | "route" | "package" | "observation" }) {
  const paths = {
    agent: "M8 4h8v4H8zM5 11h14v9H5zM9 15h.01M15 15h.01M12 8v3M2 14h3M19 14h3",
    target: "M3 4h18v12H3zM8 20h8M12 16v4M7 8h10M7 12h6",
    control: "M12 2 21 6v6c0 5-9 10-9 10S3 17 3 12V6zM8 12l3 3 5-6",
    check: "m5 12 4 4L19 6",
    route: "M3 12h17m-5-5 5 5-5 5",
    package: "m12 2 9 5v10l-9 5-9-5V7zM3 7l9 5 9-5M12 12v10M7 4l10 6",
    observation: "M3 12s3-7 9-7 9 7 9 7-3 7-9 7-9-7-9-7M12 9a3 3 0 1 0 0 6 3 3 0 0 0 0-6",
  };
  return <svg className="execution-mark" aria-hidden="true" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="1.65" strokeLinecap="round" strokeLinejoin="round"><path d={paths[kind]} /></svg>;
}

function shortReference(value?: string | null) {
  if (!value) return "Not recorded";
  const name = value.includes(":") ? value.slice(value.lastIndexOf(":") + 1) : value;
  return name.length > 36 ? `${name.slice(0, 20)}…${name.slice(-10)}` : name;
}
function CompactReference({ value }: { value?: string | null }) {
  return <span className="compact-reference" title={value ?? undefined}>{shortReference(value)}</span>;
}

function Facts({ items, label }: { items: { label: string; value: ReactNode }[]; label: string }) {
  return <dl className="execution-facts" aria-label={label}>{items.map(item =>
    <div key={item.label}><dt>{item.label}</dt><dd>{item.value}</dd></div>)}</dl>;
}

function CertifiedTopology({ snapshot }: { snapshot: api.AgenticSystem }) {
  return <div className="certified-topology">
    <div className="topology-heading"><VisualMark kind="route" /><div><strong>Certified system topology</strong><span>Configured connections · read only</span></div></div>
    <div className="topology-nodes">
      <section aria-label="Configured entry boundaries"><h4>Entry boundaries</h4>{snapshot.entry_boundaries.length ? snapshot.entry_boundaries.map(ref => <div className="topology-node" key={ref}><VisualMark kind="target" /><Ref value={ref} /></div>) : <span>No entry boundary in the snapshot</span>}</section>
      <section aria-label="Configured agents"><h4>Agents</h4>{snapshot.agents.map(agent => <div className="topology-node" key={agent.agent_ref}><VisualMark kind="agent" /><div><Ref value={agent.agent_ref} /><span>Runtime <CompactReference value={agent.runtime_requirement_ref} /></span></div></div>)}</section>
      <section aria-label="Configured output contracts"><h4>Output contracts</h4>{snapshot.output_contract_refs.length ? snapshot.output_contract_refs.map(ref => <div className="topology-node" key={ref}><VisualMark kind="control" /><Ref value={ref} /></div>) : <span>No system output contract in the snapshot</span>}</section>
    </div>
    <ExpandableSection headerText={`Inspect ${snapshot.edges.length} configured connections`}>
      {snapshot.edges.length ? <ul className="topology-edges">{snapshot.edges.map(edge => <li key={edge.edge_ref}><Ref value={edge.source_ref} /><div><VisualMark kind="route" /><span>{edge.operation}</span></div><Ref value={edge.target_ref} /></li>)}</ul> : <Empty>No connections are recorded in this certified snapshot.</Empty>}
    </ExpandableSection>
  </div>;
}

type FleetWorkspace = { safeRef: string; label: string };
type FleetHealthProps = {
  embedded?: boolean;
  suppliedRows?: api.FleetDeployment[];
  loading?: boolean;
  workspaceForRow?: (row: api.FleetDeployment) => FleetWorkspace | undefined;
  renderWithinWorkspace?: (row: api.FleetDeployment, details: ReactNode) => ReactNode;
};
function fleetRowKey(row: api.FleetDeployment, workspaceForRow?: FleetHealthProps["workspaceForRow"]) {
  return JSON.stringify([workspaceForRow?.(row)?.safeRef ?? row.application_ref, row.environment, row.deployment_ref]);
}
function FleetOverview({ rows, workspaceForRow }: { rows: api.FleetDeployment[]; workspaceForRow?: FleetHealthProps["workspaceForRow"] }) {
  const [selectedRef, setSelectedRef] = useState("");
  const selected = rows.find(item => fleetRowKey(item, workspaceForRow) === selectedRef) ?? rows[0];
  if (!selected) return null;
  return <section className="fleet-visual" aria-label="Fleet deployment overview">
    <div className="fleet-selector"><div className="fleet-selector-heading"><VisualMark kind="target" /><strong>Registered deployments</strong></div>
      {rows.map(item => <button type="button" key={fleetRowKey(item, workspaceForRow)}
        title={item.deployment_ref} data-deployment-ref={item.deployment_ref}
        className={item === selected ? "selected" : ""} aria-pressed={item === selected} onClick={() => setSelectedRef(fleetRowKey(item, workspaceForRow))}>
        {workspaceForRow && <span>{workspaceForRow(item)?.label ?? "Workspace unavailable"}</span>}
        <strong><CompactReference value={item.system_ref} /></strong><span><CompactReference value={item.target_ref} /></span><Status value={item.runtime_status} />
      </button>)}
    </div>
    <div className="fleet-inspection">
      <div className="fleet-inspection-heading"><h2><CompactReference value={selected.system_ref} /></h2><span>{workspaceForRow && <>{workspaceForRow(selected)?.label ?? "Workspace unavailable"} · </>}Verified {recordedTime(selected.verified_at)}</span></div>
      <Facts label="Deployment at a glance" items={[
        { label: "Where", value: <><CompactReference value={selected.environment} /><span>{selected.provider} · <CompactReference value={selected.target_ref} /></span></> },
        { label: "Who", value: <><CompactReference value={selected.runtime_owner_ref} /><span>Deployed by <CompactReference value={selected.deployed_by_ref} /></span></> },
        { label: "Version", value: <>{selected.setup_snapshot ? `System ${selected.setup_snapshot.version}` : "No certified system snapshot recorded"}<span>Release <CompactReference value={selected.release_id} /></span></> },
      ]} />
      <div className="fleet-observation">
        <VisualMark kind="observation" /><div><strong>Latest runtime evidence</strong><span>Telemetry: {selected.telemetry_status}</span></div><Status value={selected.runtime_status} />
      </div>
      <Facts label="Observation provenance" items={[
        { label: "Runtime inventory", value: selected.runtime_observation_ref ? <><CompactReference value={selected.runtime_source} /><span>{selected.runtime_observed_at ? recordedTime(selected.runtime_observed_at) : "No observation timestamp recorded"}</span></> : "No runtime observation" },
        { label: "Deployment health", value: <><Status value={selected.health_status} /><span>{selected.freshness_seconds != null ? `${selected.freshness_seconds}s since observation` : "No health observation timestamp recorded"}</span></> },
        { label: "Inventory valid until", value: selected.runtime_expires_at ? recordedTime(selected.runtime_expires_at) : "No validity window recorded" },
      ]} />
      {selected.setup_snapshot ? <CertifiedTopology snapshot={selected.setup_snapshot} /> : <Empty>Certified topology is unavailable for this historical deployment.</Empty>}
      <div className="execution-related"><AigpLink aigp="agentcore_runtime">Runtime inventory boundary</AigpLink><AigpLink aigp="observability">Observability contracts</AigpLink></div>
    </div>
  </section>;
}

// A deployment's lineage refs as an ordered strip.
export function Lineage({ refs }: { refs: { label: string; value?: string | null; friendly?: string }[] }) {
  return <ol className="lineage-strip" aria-label="Deployment lineage">{refs.map(item =>
    <li key={item.label}><span>{item.label}</span>{item.friendly ? <HashValue value={item.value} friendly={item.friendly} /> : <Ref value={item.value} />}</li>)}</ol>;
}

function FleetDetails({ item, jobEvidenceAllowed = true }: { item: api.FleetDeployment; jobEvidenceAllowed?: boolean }) {
  const [expanded, setExpanded] = useState(false);
  return <ExpandableSection headerText="Inspect setup and lineage" expanded={expanded} onChange={({ detail }) => setExpanded(detail.expanded)}>
    <SpaceBetween size="m">
      <Lineage refs={[{ label: "Source", value: item.source_revision, friendly: "Source revision" }, { label: "Controls", value: item.control_profile_ref },
        { label: "Candidate", value: item.candidate_ref }, { label: "Review", value: item.review_ref },
        { label: "Verification", value: item.evidence_refs.at(-1) }]} />
      <div className="agent-list" aria-label="Deployed agents">{item.agent_refs.map(ref => <Ref key={ref} value={ref} />)}</div>
      {item.delivery_setup_snapshot ? <ExpandableSection headerText="Certified delivery choices">
        <SpaceBetween size="m"><Facts label="Original workload delivery" items={[
          { label: "Use case", value: item.delivery_setup_snapshot.use_case },
          { label: "Accountable owner", value: <Ref value={item.delivery_setup_snapshot.owner_ref} /> },
          { label: "SDK selection", value: <Ref value={item.delivery_setup_snapshot.sdk_ref} /> },
          { label: "Runtime selection", value: <Ref value={item.delivery_setup_snapshot.runtime_ref} /> },
          { label: "Orchestration", value: <Ref value={item.delivery_setup_snapshot.orchestration_ref} /> },
          { label: "Workload identity", value: <Ref value={item.delivery_setup_snapshot.identity_ref} /> },
        ]} /><p>These choices belong to the certified release. Current runtime activity and provider observations retain their separate evidence.</p>
          <pre>{JSON.stringify(item.delivery_setup_snapshot, null, 2)}</pre></SpaceBetween>
      </ExpandableSection> : <Box color="text-body-secondary">Original delivery choices are unavailable for this historical release.</Box>}
      {item.runtime_observation_ref && <ExpandableSection headerText="Runtime observation">
        <SpaceBetween size="s">
          <Lineage refs={[{ label: "Observation", value: item.runtime_observation_ref }, { label: "Owner", value: item.runtime_owner_ref },
            { label: "Location", value: item.runtime_location_ref }, { label: "Source", value: item.runtime_source }]} />
          <Box>Observed {item.runtime_observed_at ? recordedTime(item.runtime_observed_at) : "timestamp not recorded"}; valid until {item.runtime_expires_at ? recordedTime(item.runtime_expires_at) : "validity window not recorded"}.</Box>
          <div aria-label="Runtime evidence">{item.runtime_evidence_refs.map(ref => <Ref key={ref} value={ref} />)}</div>
        </SpaceBetween>
      </ExpandableSection>}
      {item.setup_snapshot ? <ExpandableSection headerText="Certified configuration"><pre>{JSON.stringify(item.setup_snapshot, null, 2)}</pre></ExpandableSection> :
        <Box color="text-body-secondary">The original configuration snapshot is unavailable for this historical deployment.</Box>}
      {expanded && item.lineage_refs.find(ref => ref.startsWith("job:")) && (jobEvidenceAllowed
        ? <JobDetail jobRef={item.lineage_refs.find(ref => ref.startsWith("job:"))!} />
        : <Box color="text-body-secondary">An exact use-case workspace is required to inspect execution job evidence.</Box>)}
    </SpaceBetween>
  </ExpandableSection>;
}

// Fleet health table for the selected scope, or for rows the caller supplies.
export function FleetHealth({ embedded = false, suppliedRows, loading = false, workspaceForRow, renderWithinWorkspace }: FleetHealthProps) {
  const { applicationRef, environmentRef } = useScope();
  const supplied = suppliedRows !== undefined;
  const query = useQuery({ queryKey: ["fleet"], queryFn: api.fleet, refetchInterval: supplied ? false : 30_000, enabled: !supplied });
  const rows = suppliedRows ?? query.data?.filter(item => item.application_ref === applicationRef && item.environment === environmentRef) ?? [];
  const pending = supplied ? loading : query.isLoading;
  return <div className="execution-visual-surface"><SpaceBetween size="l">
    <Header variant={embedded ? "h2" : "h1"} description="Inspect registered systems, their configured topology, and the latest observation.">Fleet health</Header>
    {!supplied && <ErrorMessage error={query.error} retry={() => { void query.refetch(); }} />}
    {pending && <Box color="text-body-secondary">Loading registered deployments and observations…</Box>}
    <FleetOverview rows={rows} workspaceForRow={workspaceForRow} />
    <ExpandableSection headerText="How to interpret runtime and health evidence">
      <Alert type="info">A verified deployment records what was installed. Current runtime state and telemetry require fresh adopter observations. Missing or expired evidence is labelled by its source and recovery step. The topology shows certified configuration.</Alert>
    </ExpandableSection>
    <Table trackBy={item => fleetRowKey(item, workspaceForRow)} items={rows} loading={pending} wrapLines
      header={<Header variant="h2" counter={`(${rows.length})`}>Current deployments</Header>}
      empty={<Empty>No verified deployments are registered in this environment. Execute a certified candidate to establish deployment evidence.</Empty>}
      columnDefinitions={[
        ...(workspaceForRow ? [{ id: "workspace", header: "Use case / environment", cell: (item: api.FleetDeployment) => workspaceForRow(item)?.label ?? "Workspace unavailable" }] : []),
        { id: "system", header: "System / agents", cell: item => <><Ref value={item.system_ref} /><div>{item.agent_refs.length ? item.agent_refs.join(", ") : "Agent snapshot unavailable"}</div></> },
        { id: "where", header: "Where", cell: item => <><Ref value={item.environment} /><div>{item.provider}</div><Ref value={item.target_ref} />{item.runtime_location_ref && <Ref value={item.runtime_location_ref} />}</> },
        { id: "version", header: "Version / release / source", cell: item => <>{item.setup_snapshot ? <div>System version {item.setup_snapshot.version}</div> : <div>No certified system snapshot recorded</div>}<Ref value={item.release_id} /><HashValue value={item.source_revision} friendly="Source revision" /></> },
        { id: "who", header: "Owner / deployed by", cell: item => <>{item.runtime_owner_ref && <div>Runtime owner <Ref value={item.runtime_owner_ref} /></div>}<div>Deployed by <Ref value={item.deployed_by_ref} /></div></> },
        { id: "runtime", header: "Runtime", cell: item => <><Status value={item.runtime_status} /><div>Telemetry: {item.telemetry_status}</div></> },
        { id: "health", header: "Deployment health evidence", cell: item => <><Status value={item.health_status} /><div>{item.health_observed_at ? recordedTime(item.health_observed_at) : "No current observation"}</div>{item.freshness_seconds != null && <div>{item.freshness_seconds}s since observation</div>}</> },
        { id: "lineage", header: "Setup / lineage", cell: item => renderWithinWorkspace
          ? renderWithinWorkspace(item, <FleetDetails item={item} />) : <FleetDetails item={item} jobEvidenceAllowed={!supplied} /> },
      ]} />
  </SpaceBetween></div>;
}

// Releases page: published SDK releases and the scope's agent releases.
export function Releases() {
  const { applicationRef, environmentRef } = useScope();
  const location = useLocation(), navigate = useNavigate();
  const sdk = useQuery({ queryKey: ["releases"], queryFn: api.publishedReleases });
  const agents = useQuery({ queryKey: ["agent-releases"], queryFn: api.agentReleases });
  const rows = agents.data?.filter(item => item.application_ref === applicationRef && item.environment === environmentRef) ?? [];
  const [selectedDeploymentRef, setSelectedDeploymentRef] = useState("");
  const selectedDeployment = rows.find(item => item.deployment_ref === selectedDeploymentRef);
  return <div className="execution-visual-surface"><SpaceBetween size="l"><Header variant="h1" description="Inspect platform packages, deployed agent systems, and platform capabilities.">Releases</Header>
    <BoxedPage>
    <Summary><KpiStrip label="Releases summary"><Kpi label="AIGP platform releases" value={sdk.data ? sdk.data.length : "—"} />
      <Kpi label="Agent releases here" value={agents.data ? rows.length : "—"} /><Kpi label="Current deployments" value={agents.data ? rows.filter(item => item.deployment_status === "current").length : "—"} /></KpiStrip></Summary>
    <Tabs activeTabId={releaseTab(location.search)} onChange={({ detail }) => {
      navigate({ pathname: location.pathname, search: releaseTabSearch(location.search, detail.activeTabId), hash: location.hash }, { replace: true });
    }} i18nStrings={{ scrollLeftAriaLabel: "Show previous release views", scrollRightAriaLabel: "Show next release views" }} tabs={[
      { id: "platform", label: "AIGP platform", content: <SpaceBetween size="l">
        <ErrorMessage error={sdk.error} retry={() => { void sdk.refetch(); }} />
        {!sdk.isLoading && !sdk.error && !sdk.data?.length && <Empty>No SDK releases are published for this adopter.</Empty>}
        {!!sdk.data?.length && <BoxSection title="Platform releases" note="newest as published">{sdk.data.map(item => <Panel key={item.version} title={<h2 className="aigp-panel-heading">AIGP {item.version}</h2>}
          chip={<Chip tone="ok">signed</Chip>} summary={`${item.distributions.length} packages: ${item.distributions.join(", ")}`}>
          <SpaceBetween size="m">
            <div className="platform-package-set" aria-label={`AIGP ${item.version} package set`}>{item.distributions.map(name =>
              <div className="platform-package" key={name}><VisualMark kind="package" /><div><strong>{name === "aigp-runtime" ? "Core runtime" : name === "aigp-delivery" ? "Delivery" : name === "aigp-testing" ? "Testing" : "Package"}</strong><code>{name}</code><span>Version {item.version}</span></div></div>)}</div>
            <Lineage refs={[{ label: "Version", value: item.version }, { label: "Source", value: item.source_revision, friendly: "Source revision" },
              { label: "Signature", value: item.signature_ref, friendly: "Signed" }]} />
            <div className="package-install"><strong>Install the pinned package set</strong><pre>{`uv add ${item.distributions.map(name => `${name}==${item.version}`).join(" ")}`}</pre><Ref value={item.registry} /></div>
            <ExpandableSection headerText="Registry access and release evidence"><SpaceBetween size="s">
              <p>Install from your organization's private package registry with its reader role. Browser sign-in does not grant package download credentials.</p>
              {item.evidence_refs.length ? item.evidence_refs.map(ref => <Ref value={ref} key={ref} />) : <Box color="text-body-secondary">No additional release evidence references are registered.</Box>}
            </SpaceBetween></ExpandableSection>
            <ExpandableSection headerText="Registered deployments with this source revision">
              <SpaceBetween size="s">
                {sourceLinkedDeployments(item.source_revision, rows).map(row => <div key={row.deployment_ref}><Ref value={row.system_ref} /><Status value={row.deployment_status} /><Ref value={row.deployment_ref} /></div>)}
                {!sourceLinkedDeployments(item.source_revision, rows).length && <Empty>No registered deployment has this exact source revision. SDK package adoption requires an adopter's explicit version binding.</Empty>}
                <RouterLink to="/dashboard">Inspect currently registered systems</RouterLink>
              </SpaceBetween>
            </ExpandableSection>
            <div className="execution-related"><AigpLink aigp="core">Core contracts</AigpLink><AigpLink aigp="testing">Testing fixtures</AigpLink><AigpLink aigp="deployment">Adopter deployment ports</AigpLink></div>
          </SpaceBetween>
        </Panel>)}</BoxSection>}
      </SpaceBetween> },
      { id: "agents", label: "Deployed agents", content: <SpaceBetween size="l">
        <ErrorMessage error={agents.error} retry={() => { void agents.refetch(); }} />
        <Box variant="small" color="text-body-secondary">Verified is deployment evidence, not live status.</Box>
        {!!rows.length && <section className="agent-release-overview" aria-label="Agent release history overview">
          <div className="agent-release-heading"><VisualMark kind="agent" /><div><h2>Agent deployment history</h2><span>{rows.filter(item => item.deployment_status === "current").length} current · {rows.filter(item => item.deployment_status === "superseded").length} superseded</span></div></div>
          <ol className="agent-release-timeline">{rows.slice().sort((a, b) => Date.parse(b.verified_at) - Date.parse(a.verified_at)).map(item =>
            <li key={item.deployment_ref} data-current={item.deployment_status === "current"}>
              <span className="agent-release-node" aria-hidden="true"><VisualMark kind={item.deployment_status === "current" ? "check" : "package"} /></span>
              <div><button className="release-inspect-button" type="button" aria-pressed={selectedDeploymentRef === item.deployment_ref} onClick={() => setSelectedDeploymentRef(item.deployment_ref)}><CompactReference value={item.system_ref} /></button><span>Release <CompactReference value={item.release_id} /> · {item.setup_snapshot ? `system version ${item.setup_snapshot.version}` : "certified system snapshot not recorded"}</span></div>
              <div><Status value={item.deployment_status} /><time dateTime={item.verified_at}>{recordedTime(item.verified_at)}</time></div>
            </li>)}</ol>
          <div className="execution-related"><AigpLink aigp="cd">Promotion and lineage</AigpLink><AigpLink aigp="health">Verification contracts</AigpLink></div>
        </section>}
        {selectedDeployment && <Container header={<Header variant="h2" actions={<Button onClick={() => setSelectedDeploymentRef("")}>Close release details</Button>}>Selected agent release</Header>}>
          <Facts label="Selected release deployment" items={[
            { label: "System", value: <Ref value={selectedDeployment.system_ref} /> },
            { label: "Deployment", value: <Status value={selectedDeployment.deployment_status} /> },
            { label: "Runtime", value: <><Status value={selectedDeployment.runtime_status} /><span>Telemetry {selectedDeployment.telemetry_status}</span></> },
            { label: "Accountable owner", value: selectedDeployment.delivery_setup_snapshot?.owner_ref ?? "No certified delivery owner recorded" },
            { label: "Observed runtime owner", value: selectedDeployment.runtime_owner_ref ?? "No runtime owner observation recorded" },
            { label: "Use case", value: selectedDeployment.delivery_setup_snapshot?.use_case ?? "No certified use case recorded" },
            { label: "Certified SDK selection", value: <Ref value={selectedDeployment.delivery_setup_snapshot?.sdk_ref} /> },
            { label: "Environment", value: <Ref value={selectedDeployment.environment} /> },
            { label: "Release", value: <Ref value={selectedDeployment.release_id} /> },
          ]} />
          <FleetDetails item={selectedDeployment} />
        </Container>}
        <Panel title={<h2 className="aigp-panel-heading">Agent releases</h2>} chip={<Chip tone="info">{`${rows.length} verified`}</Chip>} summary="Every verified agent release in this environment, with its lineage.">
        <Table trackBy="deployment_ref" items={rows}
          loading={agents.isLoading} wrapLines empty={<Empty>No verified agent releases exist in this environment.</Empty>}
          columnDefinitions={[
            { id: "system", header: "System", cell: item => <><Ref value={item.system_ref} /><div>{item.agent_refs.join(", ") || "Snapshot unavailable"}</div></> },
            { id: "status", header: "Deployment", cell: item => <Status value={item.deployment_status} /> },
            { id: "version", header: "Version / release", cell: item => <>{item.setup_snapshot && <div>System version {item.setup_snapshot.version}</div>}<Ref value={item.release_id} /></> },
            { id: "source", header: "Source", cell: item => <HashValue value={item.source_revision} friendly="Source revision" /> },
            { id: "where", header: "Environment", cell: item => <Ref value={item.environment} /> },
            { id: "who", header: "Deployed by", cell: item => <Ref value={item.deployed_by_ref} /> },
            { id: "when", header: "Verified", cell: item => recordedTime(item.verified_at) },
            { id: "details", header: "Lineage", cell: item => <FleetDetails item={item} /> },
          ]} /></Panel>
      </SpaceBetween> },
    ]} />
    </BoxedPage>
  </SpaceBetween></div>;
}
