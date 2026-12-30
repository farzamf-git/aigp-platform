// Controller sections (plan WP CON-4, gaps 17 and 58; roadmap 2.B): History of control-set versions, Universal and
// Spoke controls, Registry records and Candidate reviews. Every write goes through the CTL routes, which re-check the role.
import { HashValue, WithHashes, actorLabel } from "./HashValue";
import { useContext, useState } from "react";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { Alert, Box, Button, FormField, Header, Input, KeyValuePairs, Modal, SegmentedControl, Select, SpaceBetween, StatusIndicator, Table, Tabs } from "@cloudscape-design/components";
import * as api from "./api";
import * as controller from "./controllerApi";
import type * as Wire from "./contracts.generated";
import { Empty, ErrorMessage, Ref, usePermission, useScope } from "./ui";
import { ControlLayers, Note } from "./ControlLayers";
import { useNavigate } from "react-router-dom";
import { AgentPanel } from "./AgentPanel";
import { routeSource } from "./agentRun";
import * as execute from "./executeApi";
import * as native from "./nativeApi";
import { AuditHistory, CedarDiffView, Enforce, LiveSettings, NativeRead, SubmittedBy, useNativeSettings } from "./NativeViews";
import { UseCasesContext, useSessionPermission } from "./UseCases";
import { AssistantProposalReview } from "./AssistantReview";
import { SettingsReadBack } from "./ExecuteWorkspace";
import { CandidateRoute } from "./ModelRoutePicker";
import { recordedTime } from "./operationsModel";
import { RecentList } from "./RecentList";
import { BoxedPage, BoxSection, Chip, DetailPanel, Kpi, KpiStrip, Panel, RowActions, Summary } from "./Boxes";

// A box title that stays a heading (specs and screen readers find each section by its heading).
const Title = ({ children }: { children: string }) => <h2 className="aigp-panel-heading">{children}</h2>;

// The Controller sections, one per menu entry.
export type ControllerView = "overview" | "universal" | "spoke-list" | "spokes" | "registry" | "reviews";

// History: the hub's control-set events, and the selected use case's verified audit hash chain; rollback re-runs v<N-1> of the settings.
function History({ scope: application }: { scope: string }) {
  // The audit chain is keyed on the use case's native ref (use-case:<id>), not its application scope (live W5c: 0 records).
  const scope = application.replace(/^application:/, "use-case:");
  const entries = useQuery({ queryKey: ["execute-onboarding"], queryFn: execute.onboardingEntries, enabled: Boolean(scope) });
  const entry = entries.data?.status === "available" ? entries.data.data.find(item => item.use_case_ref === scope) : undefined;
  const hub = useQuery({ queryKey: ["control-events", "hub"], queryFn: () => controller.controlEvents("hub") });  // same read as HubEvents
  const useCase = scope && scope !== "hub";
  return <BoxedPage>
    <Summary><KpiStrip label="History summary"><Kpi label="Hub control-set events" value={hub.data ? hub.data.length : "—"} />
      <Kpi label="Use case audit chain" value={useCase ? "selected" : "none selected"} tone={useCase ? "ok" : undefined} /></KpiStrip></Summary>
    <BoxSection title="Events" note="newest first">
      <Panel title={<Title>Hub</Title>} chip={<Chip tone="info">{hub.data ? `${hub.data.length} events` : "reading"}</Chip>} summary="Every hub control-set save, newest first."><HubEvents /></Panel>
      {useCase && <Panel title={<h2 className="aigp-panel-heading">Use case <Ref value={scope} /></h2>} chip={<Chip tone="ok">verified chain</Chip>}
        summary="Every save, approval and run of this use case's settings."><AuditHistory scopeRef={scope} rollbackFrom={entry?.allowed.version} /></Panel>}
    </BoxSection>
  </BoxedPage>;
}

// The hub's control-set events (the hub has no native audit chain); a list of events, not a verified hash chain.
export function HubEvents() {
  const events = useQuery({ queryKey: ["control-events", "hub"], queryFn: () => controller.controlEvents("hub") });
  const items = [...(events.data ?? [])].sort((a, b) => b.observed_at.localeCompare(a.observed_at));
  return <SpaceBetween size="s"><ErrorMessage error={events.error} retry={() => { void events.refetch(); }} />
    <RecentList items={items} label="control-set events" onRefresh={() => { void events.refetch(); }} refreshing={events.isFetching} refreshedAt={events.dataUpdatedAt}>{visible =>
      <Table wrapLines items={[...visible]} trackBy="event_ref" loading={events.isLoading} ariaLabels={{ tableLabel: "Hub control-set events" }}
        header={<Box variant="h3">Control-set events ({items.length}), newest first</Box>} empty={<Empty>No control-set event yet.</Empty>} columnDefinitions={[
        { id: "action", header: "Action", cell: item => item.action },
        { id: "profile", header: "Control set", cell: item => <Ref value={item.profile_ref} /> },
        { id: "actor", header: "By", cell: item => <HashValue value={item.actor_ref} friendly={actorLabel(item.actor_ref)} /> },
        { id: "when", header: "Recorded", cell: item => recordedTime(item.observed_at) },
        { id: "event", header: "Event", cell: item => <Ref value={item.event_ref} /> },
      ]} />}</RecentList></SpaceBetween>;
}

// Catalogue (A26): one row per record the caller may see. A use case's stack owns its record, so Edit and Remove open
// Build for that use case; hub records (AIGP's own) are added, edited and removed here, in the stage registries.
function Catalogue() {
  const rows = useQuery({ queryKey: ["native-catalogue"], queryFn: native.catalogue });
  const hub = useQuery({ queryKey: ["hub-records"], queryFn: native.hubRecords });
  const spokes = useQuery({ queryKey: ["spokes"], queryFn: controller.spokes });
  const { scopes, onSelect } = useContext(UseCasesContext), navigate = useNavigate(), client = useQueryClient();
  const canWrite = usePermission("control:write");
  const [tab, setTab] = useState("hub"), [spoke, setSpoke] = useState(""), [open, setOpen] = useState<native.CatalogueRow>();
  const [form, setForm] = useState<native.HubRecordRequest>(), [removing, setRemoving] = useState<native.CatalogueRow>();
  const hubData = hub.data?.status === "available" && Array.isArray(hub.data.data?.records) ? hub.data.data : undefined;  // a malformed reply is no data
  const useCaseRows = rows.data?.status === "available" ? rows.data.data : [], hubRows = hubData?.records ?? [];
  const shown = tab === "hub" ? [...hubRows, ...useCaseRows] : useCaseRows.filter(item => spoke && item.spoke === spoke);
  const refresh = () => client.invalidateQueries({ queryKey: ["hub-records"] });
  const save = useMutation({ mutationFn: native.saveHubRecord, onSuccess: () => { setForm(undefined); void refresh(); } });
  const remove = useMutation({ mutationFn: (row: native.CatalogueRow) => native.removeHubRecord(row.stage!, row.record_id!),
    onSuccess: () => { setRemoving(undefined); void refresh(); } });
  const toBuild = (useCase: string) => {
    const target = scopes.find(item => item.safe_ref === useCase.replace(/^use-case:/, "application:"));
    if (target) onSelect(target.safe_ref);
    navigate("/build");
  };
  const newForm = (): native.HubRecordRequest => ({ stage: hubData?.stages[0] ?? "", name: hubData?.name_prefix ?? "", record_type: "CUSTOM", display_name: "", description: "",
    metadata: Object.fromEntries((hubData?.required_metadata ?? []).map(key => [key, ""])) });
  const editForm = (row: native.CatalogueRow): native.HubRecordRequest => {
    const metadata = (row.record.customMetadata ?? {}) as Record<string, string>;
    return { stage: row.stage!, record_id: row.record_id, name: row.name ?? "", record_type: row.record_type ?? "CUSTOM",
      display_name: String(row.record.displayName ?? ""), description: String(row.record.description ?? ""),
      metadata: Object.fromEntries(Object.entries({ ...Object.fromEntries((hubData?.required_metadata ?? []).map(key => [key, ""])), ...metadata }).filter(([key]) => key !== "use_case")) };
  };
  const spokeOptions = (spokes.data ?? []).map(item => ({ value: item.scope_ref, label: item.display_name ? `${item.display_name} (${item.scope_ref})` : item.scope_ref }));
  const label = (item: native.CatalogueRow) => item.name ?? item.use_case;
  const table = <Table wrapLines items={shown} trackBy={item => `${item.use_case}:${item.stage ?? ""}:${item.name}`} loading={rows.isLoading || hub.isLoading} onRowClick={({ detail }) => setOpen(detail.item)}
    ariaLabels={{ tableLabel: "Catalogue records" }} header={<Header variant="h3" counter={`(${shown.length})`}
      actions={tab === "hub" && <Button disabled={!hubData || !canWrite} onClick={() => { save.reset(); setForm(newForm()); }}>Add a record</Button>}>Records</Header>}
    empty={<Empty>{tab === "spoke" && !spoke ? "Pick a spoke." : "No record you may see."}</Empty>} columnDefinitions={[
      { id: "name", header: "Record", cell: item => <Button variant="inline-link" ariaLabel={`View ${label(item)}`} onClick={() => setOpen(item)}>{item.name ?? "unreadable"}</Button> },
      { id: "type", header: "Type", cell: item => item.record_type ?? "Unknown" },
      { id: "usecase", header: "Use case", cell: item => item.hub ? "AIGP (hub)" : <Ref value={item.use_case} /> },
      { id: "spoke", header: "Spoke", cell: item => item.hub ? "hub" : item.spoke ? <Ref value={item.spoke} /> : "none" },
      { id: "status", header: "Status", cell: item => item.status ?? String(item.record.error ?? "Unknown") },
      { id: "updated", header: "Updated", cell: item => item.updated_at ? recordedTime(item.updated_at) : "Unknown" },
      { id: "actions", header: "Actions", cell: item => item.hub
        ? <RowActions label={`Actions of ${label(item)}`} actions={[
          { icon: "edit", text: `Edit ${label(item)}`, disabledReason: canWrite ? undefined : "Needs the control:write grant", onClick: () => { save.reset(); setForm(editForm(item)); } },
          { icon: "remove", text: `Remove ${label(item)}`, disabledReason: canWrite ? undefined : "Needs the control:write grant", onClick: () => { remove.reset(); setRemoving(item); } }]} />
        : <RowActions label={`Actions of ${label(item)}`} actions={[
          { icon: "edit", text: `Edit ${label(item)} in Build`, onClick: () => toBuild(item.use_case) },
          { icon: "remove", text: `Remove ${label(item)} in Build`, onClick: () => toBuild(item.use_case) }]} /> },
    ]} />;
  const set = (patch: Partial<native.HubRecordRequest>) => setForm(previous => previous && { ...previous, ...patch });
  return <BoxedPage>
    <Summary><KpiStrip label="Catalogue summary"><Kpi label="Records" value={rows.data?.status === "available" ? hubRows.length + useCaseRows.length : "—"} />
      <Kpi label="Hub records" value={hubData ? hubRows.length : "—"} /><Kpi label="Use case records" value={rows.data?.status === "available" ? useCaseRows.length : "—"} /></KpiStrip></Summary>
    <BoxSection title="Records" note="one row per record; click a row to see the whole record">
      <Panel title={<Title>Records</Title>} chip={<Chip tone="info">{`${shown.length} you may see`}</Chip>}
        summary={tab === "hub" ? "AIGP's own records, plus every record you may see." : "Only records of this spoke's use cases."}>
        <SpaceBetween size="m">
          <ErrorMessage error={rows.error ?? hub.error} retry={() => { void rows.refetch(); void hub.refetch(); }} />
          {rows.data?.status === "unavailable" && <Alert type="info">{rows.data.reason}</Alert>}
          {hub.data?.status === "unavailable" && <Alert type="info">Hub records: {hub.data.reason}</Alert>}
          <Tabs activeTabId={tab} onChange={({ detail }) => setTab(detail.activeTabId)} tabs={[
            { id: "hub", label: "Hub", content: table },
            { id: "spoke", label: "Spoke", content: <SpaceBetween size="s"><FormField label="Spoke"><Select ariaLabel="Spoke" placeholder="Pick a spoke"
              selectedOption={spokeOptions.find(item => item.value === spoke) ?? null} options={spokeOptions} onChange={({ detail }) => setSpoke(detail.selectedOption.value ?? "")} /></FormField>{table}</SpaceBetween> },
          ]} />
        </SpaceBetween>
      </Panel>
    </BoxSection>
    {open && <RecordPanel row={open} onClose={() => setOpen(undefined)} />}
    <Modal visible={Boolean(form)} onDismiss={() => setForm(undefined)} header={form?.record_id ? `Edit ${form.name}` : "Add a hub record"}
      footer={<Box float="right"><SpaceBetween direction="horizontal" size="xs"><Button variant="link" onClick={() => setForm(undefined)}>Cancel</Button>
        <Button variant="primary" loading={save.isPending} disabled={!form?.stage || !form.name || !form.description} onClick={() => form && save.mutate(form)}>{form?.record_id ? "Save record" : "Create record"}</Button></SpaceBetween></Box>}>
      {form && <SpaceBetween size="s">
        <Box variant="small" color="text-body-secondary">The record must meet the hub record design{hubData?.name_prefix ? `: a name starting with ${hubData.name_prefix}` : ""}{hubData?.required_fields.length ? `, ${hubData.required_fields.join(", ")} set` : ""} and every required metadata key. The Console writes CUSTOM records.</Box>
        {save.error && <ErrorMessage error={save.error} />}
        <FormField label="Stage registry"><Select ariaLabel="Stage registry" disabled={Boolean(form.record_id)} selectedOption={{ value: form.stage, label: form.stage }}
          options={(hubData?.stages ?? []).map(value => ({ value, label: value }))} onChange={({ detail }) => set({ stage: detail.selectedOption.value ?? "" })} /></FormField>
        <FormField label="Name"><Input ariaLabel="Record name" value={form.name} onChange={({ detail }) => set({ name: detail.value })} /></FormField>
        <FormField label="Record type"><Select ariaLabel="Record type" selectedOption={{ value: form.record_type, label: form.record_type }}
          options={(hubData?.kinds ?? []).map(value => ({ value, label: value, disabled: value !== "CUSTOM" }))} onChange={({ detail }) => set({ record_type: detail.selectedOption.value ?? "CUSTOM" })} /></FormField>
        <FormField label="Display name"><Input ariaLabel="Display name" value={form.display_name ?? ""} onChange={({ detail }) => set({ display_name: detail.value })} /></FormField>
        <FormField label="Description"><Input ariaLabel="Description" value={form.description} onChange={({ detail }) => set({ description: detail.value })} /></FormField>
        {Object.entries(form.metadata).map(([key, value]) => <FormField key={key} label={`Metadata: ${key}`}><Input ariaLabel={`Metadata ${key}`} value={value}
          onChange={({ detail }) => set({ metadata: { ...form.metadata, [key]: detail.value } })} /></FormField>)}
      </SpaceBetween>}
    </Modal>
    <Modal visible={Boolean(removing)} onDismiss={() => setRemoving(undefined)} header={`Remove ${removing?.name ?? ""}?`}
      footer={<Box float="right"><SpaceBetween direction="horizontal" size="xs"><Button variant="link" onClick={() => setRemoving(undefined)}>Cancel</Button>
        <Button variant="primary" loading={remove.isPending} onClick={() => removing && remove.mutate(removing)}>Remove record</Button></SpaceBetween></Box>}>
      <SpaceBetween size="s"><Box>This deletes the hub record from the {removing?.stage} Agent Registry.</Box>{remove.error && <ErrorMessage error={remove.error} />}</SpaceBetween>
    </Modal>
  </BoxedPage>;
}

// The side panel with the whole record: every field and its custom metadata, as GetRegistryRecord returned it.
function RecordPanel({ row, onClose }: { row: native.CatalogueRow; onClose: () => void }) {
  const [mode, setMode] = useState("kv");
  const { customMetadata, ...fields } = row.record as Record<string, unknown> & { customMetadata?: Record<string, unknown> };
  const pairs = (value: Record<string, unknown>) => Object.entries(value).map(([label, item]) => ({ label, value: typeof item === "string" ? item : JSON.stringify(item) }));
  return <aside className="catalogue-record-panel" role="dialog" aria-label={`Record ${row.name ?? row.use_case}`}>
    <SpaceBetween size="m">
      <Header variant="h2" description="The whole record: all fields and custom metadata." actions={<Button onClick={onClose}>Close</Button>}>{row.name ?? row.use_case}</Header>
      <SegmentedControl label="Record view" selectedId={mode} onChange={({ detail }) => setMode(detail.selectedId)} options={[{ id: "kv", text: "Key-value" }, { id: "json", text: "JSON" }]} />
      {mode === "kv" ? <SpaceBetween size="s"><KeyValuePairs columns={1} items={pairs(fields)} />
        <Box variant="h4">Custom metadata</Box>{customMetadata ? <KeyValuePairs columns={1} items={pairs(customMetadata)} /> : <Empty>No custom metadata.</Empty>}</SpaceBetween>
        : <Box variant="code"><pre style={{ margin: 0, whiteSpace: "pre-wrap" }}>{JSON.stringify(row.record, null, 2)}</pre></Box>}
    </SpaceBetween>
  </aside>;
}

// Candidate reviews (A32): one row per use case with a pending record or a submitted candidate, its record changes and
// its build checks together, and one Approve (off until every check is met). A new use case's record is approved in the
// same write as its candidate; a later record version with no new build is approved on its own.
function CandidateReviews() {
  const records = useQuery({ queryKey: ["use-case-records"], queryFn: api.useCaseRecords });
  const rows = records.data ?? [], approvedIds = new Set(rows.filter(item => item.status === "approved").map(item => item.use_case.id));
  const refs = [...new Set(rows.filter(item => item.status === "pending" || approvedIds.has(item.use_case.id)).map(item => item.use_case.use_case_ref))];
  // The newest native approval per use case (the onboarding read): a candidate whose settings digest it names is approved.
  const plans = useQuery({ queryKey: ["native-onboarding"], queryFn: native.onboardingPlans, retry: false });
  const approvalOf = (ref: string) => plans.data?.status === "available" ? plans.data.data.find(item => item.approval.use_case_ref === ref)?.approval : undefined;
  const [open, setOpen] = useState("");
  const pending = rows.filter(item => item.status === "pending").length;
  return <SpaceBetween size="l">
    <Summary><KpiStrip label="Candidate reviews summary">
      <Kpi label="Use cases" value={records.isLoading ? "…" : refs.length} />
      <Kpi label="Pending records" value={records.isLoading ? "…" : pending} tone={pending ? "warn" : undefined} />
    </KpiStrip></Summary>
    <BoxSection title="Current">
      <Panel title={<Title>Waiting for approval</Title>} tone="act" chip={<Chip tone={refs.length ? "info" : "ok"}>{`${refs.length} use case${refs.length === 1 ? "" : "s"}`}</Chip>}
        summary="One row per use case. Approve once: the record and the build are approved together.">
        <SpaceBetween size="s"><ErrorMessage error={records.error} />
          {records.isLoading ? <StatusIndicator type="loading">Reading</StatusIndicator> : !refs.length ? <Empty>No use case is waiting for approval.</Empty>
          // A native table, so the opened checks sit inside their row, as in the control tables.
          : <table className="control-table review-table" aria-label="Use cases waiting for approval"><thead><tr>
              <th scope="col">Use case</th><th scope="col">Spoke</th><th scope="col">What changed</th><th scope="col">Actions</th></tr></thead>
            <tbody>{refs.map(ref => [<tr key={ref} className={open === ref ? "review-open" : undefined}>
              <td><Ref value={ref} /></td><td><Ref value={rows.find(item => item.use_case.use_case_ref === ref)?.use_case.spoke_ref ?? "none"} /></td>
              <td><WhatChanged useCaseRef={ref} records={rows} approval={approvalOf(ref)} /></td>
              <td><Button variant="inline-link" ariaLabel={`Open checks of ${ref}`} ariaExpanded={open === ref} onClick={() => setOpen(open === ref ? "" : ref)}>{open === ref ? "Close checks ▴" : "Open checks ▾"}</Button></td></tr>,
              open === ref && <tr key={`${ref}-checks`} className="review-open review-detail"><td colSpan={4}><SpaceBetween size="m">
                <RecordChanges useCaseRef={ref} records={rows} /><ReviewDetail useCaseRef={ref} records={rows} approval={approvalOf(ref)} /></SpaceBetween></td></tr>])}</tbody></table>}
        </SpaceBetween></Panel>
    </BoxSection>
    <Note title="Moved:">Controls in action (Pause, Drain, Disable tool, Resume, Roll back) now lives in Execute &gt; Controls in action. Resume stays Controller-only there.</Note>
  </SpaceBetween>;
}

const newestCandidate = (useCaseRef: string) => ({ queryKey: ["native-candidates", useCaseRef], queryFn: () => native.candidates(useCaseRef), enabled: Boolean(useCaseRef) });
// True when the newest approval names the candidate's settings digest: that build is approved, not waiting.
const approvedHead = (head: { settings_artifact: { digest: string } } | undefined, approval?: Wire.NativeApproval) =>
  Boolean(head && approval && approval.settings_artifact_digest === head.settings_artifact.digest);
function Approved({ approval }: { approval: Wire.NativeApproval }) {
  return <StatusIndicator type="success">Approved v{approval.version} by {approval.approved_by_name ?? actorLabel(approval.approved_by_ref)}, {recordedTime(approval.approved_at)}</StatusIndicator>;
}
function WhatChanged({ useCaseRef, records, approval }: { useCaseRef: string; records: Wire.UseCaseRecord[]; approval?: Wire.NativeApproval }) {
  const candidates = useQuery(newestCandidate(useCaseRef));
  const record = records.filter(item => item.use_case.use_case_ref === useCaseRef && item.status === "pending").at(-1);
  const head = candidates.data?.status === "available" ? candidates.data.data[0] : undefined, approved = approvedHead(head, approval);
  const parts = [record && `Record v${record.version}`, head && !approved && "a new build"].filter(Boolean);
  return <>{parts.length ? parts.join(" and ") : candidates.isLoading ? "Reading" : approved && approval ? <Approved approval={approval} /> : "Nothing waiting"}</>;
}

// The opened row's panel: the pending record's changes, under the use-case table.
function RecordChanges({ useCaseRef, records }: { useCaseRef: string; records: Wire.UseCaseRecord[] }) {
  const record = records.filter(item => item.use_case.use_case_ref === useCaseRef && item.status === "pending").at(-1);
  if (!record) return null;
  return <DetailPanel label={`Record changes of ${useCaseRef}`} items={[
    { label: "Name", value: record.use_case.display_name }, { label: "Spoke", value: <Ref value={record.use_case.spoke_ref ?? "none"} /> },
    { label: "Groups", value: [...new Set([...record.grants.application, ...record.grants.environment])].join(", ") || "none" },
    { label: "Drafted by", value: <HashValue value={record.prepared_by} friendly={record.prepared_by_name ?? actorLabel(record.prepared_by)} /> }]} />;
}

// One use case's build checks, with its one Approve.
function ReviewDetail({ useCaseRef, records, approval }: { useCaseRef: string; records: Wire.UseCaseRecord[]; approval?: Wire.NativeApproval }) {
  const subject = useContext(UseCasesContext).principal?.subject, [reason, setReason] = useState("");
  const client = useQueryClient(), canActivate = useSessionPermission("control:activate");
  const candidates = useQuery(newestCandidate(useCaseRef));
  const approvedIds = new Set(records.filter(item => item.status === "approved").map(item => item.use_case.id));
  const record = records.filter(item => item.use_case.use_case_ref === useCaseRef && item.status === "pending").at(-1);
  const hasBuild = candidates.data?.status === "available" && candidates.data.data.length > 0;
  // A record version with no new build (an approved use case) is approved on its own.
  const approveRecord = useMutation({ mutationFn: api.approveUseCase, onSettled: () => {
    void client.invalidateQueries({ queryKey: ["use-case-records"] }); void client.invalidateQueries({ queryKey: ["scopes"] }); } });
  return <section aria-label={`Checks of ${useCaseRef}`}>
    <SpaceBetween size="m">
      <Box variant="small" color="text-body-secondary">{record ? `Record v${record.version}. ` : "Build only. "}Each check is met, missing or unknown. Unknown is never a pass; Approve stays off until every check is met.</Box>
      {candidates.isLoading ? <StatusIndicator type="loading">Reading the build</StatusIndicator> : hasBuild || !record || !approvedIds.has(record.use_case.id)
        ? <SettingsChangeReview useCaseRef={useCaseRef} subject={subject} reason={reason} onReason={setReason} approval={approval} />
        : <SpaceBetween size="xs"><Box>No new build: only the record changed.</Box><ErrorMessage error={approveRecord.error} />
          <div><Button variant="primary" disabled={!canActivate || approveRecord.isPending} ariaLabel={`Approve ${useCaseRef} v${record.version}`} onClick={() => approveRecord.mutate(record)}>Approve</Button></div>
          {approveRecord.data && <Alert type="success">Approved {approveRecord.data.use_case.use_case_ref} v{approveRecord.data.version}.</Alert>}</SpaceBetween>}
      <AgentPanel agent="evidence_review" purpose="Reads the candidate's checks and says what to look at before approving."
        inputKey={JSON.stringify(["native", useCaseRef])}
        source={routeSource("/v1/control/releases/evidence-review", { persona: "control", scope_ref: useCaseRef.replace(/^use-case:/, "application:"),
          question: `Review the native candidate of ${useCaseRef}: both artifacts and their check rows.` })} />
    </SpaceBetween>
  </section>;
}

// Candidate reviews, settings part: the rendered Cedar diff against live, the checks of both
// artifacts and one approval that names both digests. The approver must not be the builder.
function SettingsChangeReview({ useCaseRef, subject, reason, onReason, approval }: { useCaseRef: string; subject?: string; reason: string; onReason?: (value: string) => void; approval?: Wire.NativeApproval }) {
  const candidates = useQuery({ queryKey: ["native-candidates", useCaseRef], queryFn: () => native.candidates(useCaseRef), enabled: Boolean(useCaseRef) });
  const live = useNativeSettings(useCaseRef), canActivate = useSessionPermission("control:activate");
  const liveRead = live.data?.status === "available" ? live.data.data : live.data ? null : undefined;
  const head = candidates.data?.status === "available" ? candidates.data.data[0] : undefined;
  const stackArtifact = head?.stack_artifact ?? null, own = Boolean(head && subject && head.submitted_by_ref === subject);
  const request = head ? { use_case_ref: useCaseRef, settings_artifact_digest: head.settings_artifact.digest, stack_artifact: stackArtifact } : null;
  const checks = useQuery({ queryKey: ["native-checks", useCaseRef, head?.settings_artifact.digest, stackArtifact?.template_digest], queryFn: () => native.candidateChecks(request!), enabled: Boolean(request), retry: false });
  // The approval names both digests: never sent without the candidate's stack artifact.
  // A new use case's record is approved in the same write: re-read the records and the scopes its groups now hold.
  const client = useQueryClient();
  const approve = useMutation({ mutationFn: () => native.approveCandidate({ ...request!, stack_artifact: stackArtifact!, reason: reason.trim() }),
    onSuccess: () => { for (const key of ["use-case-records", "scopes", "native-onboarding"]) void client.invalidateQueries({ queryKey: [key] }); } });
  const passed = checks.data?.status === "available" && checks.data.data.passed;
  const evidence = useQuery({ queryKey: ["native-evidence", useCaseRef, head?.settings_artifact.digest], queryFn: () => native.buildEvidence(useCaseRef, head!.settings_artifact.digest), enabled: Boolean(head), retry: false });
  return <SpaceBetween size="m">
    <NativeRead query={candidates} what="Candidate">{items => items[0]
      ? <SpaceBetween size="xs"><Box><HashValue value={items[0].settings_artifact.digest} friendly="Settings artifact" /> · <HashValue value={items[0].stack_artifact?.template_digest} friendly={items[0].stack_artifact ? "Template" : "Template: stack artifact missing"} /> · <SubmittedBy candidate={items[0]} /></Box>
        <CandidateRoute route={items[0].model_route} />
        <CedarDiffView artifact={items[0].settings_artifact} live={liveRead ?? null} /></SpaceBetween>
      : <Box color="text-body-secondary">No candidate is submitted for this use case.</Box>}</NativeRead>
    {request && <>
      <Box variant="h4">Evidence Build saved at submit</Box>
      <NativeRead query={evidence} what="Build evidence">{data => <BuildEvidence evidence={data} />}</NativeRead>
      <Box variant="h4">Control's own check</Box>
      <NativeRead query={checks} what="Candidate checks">{data => <CandidateCheckRows check={data} />}</NativeRead>
      {approval && approvedHead(head, approval) && !approve.data ? <Approved approval={approval} /> : <>
      {own && <Alert type="error">You submitted this candidate, so you cannot approve it.</Alert>}
      {!stackArtifact && <Alert type="warning" header="Approve is off">stack artifact missing: one approval must name both digests.</Alert>}
      {onReason && <FormField label="Reason" description="Required to approve."><Input ariaLabel="Native approval reason" value={reason} onChange={({ detail }) => onReason(detail.value)} /></FormField>}
      <div><Button variant="primary" disabled={!canActivate || own || !passed || !stackArtifact || !reason.trim() || approve.isPending} loading={approve.isPending}
        onClick={() => approve.mutate()}>Approve</Button></div></>}
      <ErrorMessage error={approve.error} />
      {approve.data?.status === "unavailable" && <Alert type="info" header="Approval unavailable">{approve.data.reason}</Alert>}
      {approve.data?.status === "available" && <Alert type="success" header={`Approved v${approve.data.data.version}`}>
        <HashValue value={approve.data.data.settings_artifact_digest} friendly={`Settings v${approve.data.data.version}`} /> and <HashValue value={approve.data.data.stack_artifact.template_digest} friendly={`Template of v${approve.data.data.version}`} />, <HashValue value={approve.data.data.audit_ref} friendly="Audit record" />.</Alert>}
    </>}
  </SpaceBetween>;
}

// The evidence record Build saved at submit: its check rows, the agent's why notes and the digests it names. Shown as
// saved; Control's own check is shown next to it, without a compare.
function BuildEvidence({ evidence }: { evidence: Wire.NativeBuildEvidence }) {
  return <SpaceBetween size="xs">
    <Box variant="small"><HashValue value={evidence.digest} friendly="Evidence record" /> · <HashValue value={evidence.settings_artifact_digest} friendly="Settings artifact" /> · <HashValue value={evidence.stack_template_digest} friendly="Template" /> · saved {recordedTime(evidence.recorded_at)} by <HashValue value={evidence.recorded_by_ref} friendly={actorLabel(evidence.recorded_by_ref)} /></Box>
    <Table variant="embedded" wrapLines items={evidence.rows} trackBy="name" ariaLabels={{ tableLabel: "Build evidence rows" }} empty={<Empty>No check row was saved.</Empty>} columnDefinitions={[
      { id: "name", header: "Check", cell: item => item.name },
      { id: "outcome", header: "Result", cell: item => <StatusIndicator type={CHECK_OUTCOME[item.outcome]}>{item.outcome}</StatusIndicator> },
      { id: "note", header: "Why (agent note)", cell: item => evidence.agent_notes.find(note => note.row === item.name)?.note ?? "" },
      { id: "detail", header: "Detail", cell: item => <WithHashes text={item.detail} /> },
    ]} />
  </SpaceBetween>;
}

const CHECK_OUTCOME = { PASS: "success", FAIL: "error", UNKNOWN: "warning" } as const;
// Each check row of both artifacts; UNKNOWN stays visible to the approver, a FAIL blocks the approval.
export function CandidateCheckRows({ check }: { check: native.NativeCandidateCheck }) {
  return <SpaceBetween size="xs">
    <StatusIndicator type={check.passed ? "success" : "error"}>{check.passed ? "No row fails" : "A row fails: the approval is blocked"}</StatusIndicator>
    <Box variant="small"><HashValue value={check.settings_artifact_digest} friendly="Settings artifact checked" /> · {check.stack_template_digest ? <HashValue value={check.stack_template_digest} friendly="Template checked" /> : "template not named"}</Box>
    <Table variant="embedded" wrapLines items={check.rows} trackBy="name" ariaLabels={{ tableLabel: "Candidate check rows" }} columnDefinitions={[
      { id: "artifact", header: "Artifact", cell: item => item.artifact },
      { id: "name", header: "Check", cell: item => item.name },
      { id: "outcome", header: "Result", cell: item => <StatusIndicator type={CHECK_OUTCOME[item.outcome]}>{item.outcome}</StatusIndicator> },
      { id: "detail", header: "Detail", cell: item => <WithHashes text={item.detail} /> },
    ]} />
  </SpaceBetween>;
}

// Spokes (A24): Existing spokes first and selected, then New spoke (the saga makes the scope and record).
function Spokes() {
  const client = useQueryClient(), canCreate = useSessionPermission("control:activate"), navigate = useNavigate();
  const spokes = useQuery({ queryKey: ["spokes"], queryFn: controller.spokes });
  const records = useQuery({ queryKey: ["use-case-records"], queryFn: api.useCaseRecords });
  const [form, setForm] = useState({ spoke_id: "", display_name: "", hub_scope_ref: "", owner_ref: "" }), [tab, setTab] = useState("existing");
  const settle = () => { void client.invalidateQueries({ queryKey: ["spokes"] }); void client.invalidateQueries({ queryKey: ["scopes"] }); };
  const create = useMutation({ mutationFn: () => controller.createSpoke(form), onSettled: settle });
  const remove = useMutation({ mutationFn: controller.deleteSpoke, onSettled: settle });
  const field = (key: keyof typeof form, label: string, description: string) => <FormField label={label} description={description}>
    <Input ariaLabel={`New spoke ${label}`} value={form[key]} onChange={({ detail }) => setForm(previous => ({ ...previous, [key]: detail.value }))} /></FormField>;
  const count = spokes.data?.length ?? 0;
  const useCases = (scopeRef: string) => [...new Set((records.data ?? []).filter(item => item.use_case.spoke_ref === scopeRef).map(item => item.use_case.id))];
  return <Tabs activeTabId={tab} onChange={({ detail }) => setTab(detail.activeTabId)} tabs={[
    { id: "existing", label: "Existing spokes", content: <Panel title={<Title>Existing spokes</Title>} chip={<Chip tone="info">{spokes.isLoading ? "Reading" : `${count} spoke${count === 1 ? "" : "s"}`}</Chip>}
      summary="Each spoke, its hub, its owner group and its use cases.">
      <SpaceBetween size="m">
        <ErrorMessage error={spokes.error ?? remove.error} />
        <Table variant="embedded" wrapLines items={spokes.data ?? []} trackBy="spoke_id" loading={spokes.isLoading} ariaLabels={{ tableLabel: "Spokes" }}
          empty={<Empty>No spoke yet.</Empty>} columnDefinitions={[
            { id: "name", header: "Spoke", cell: item => <b>{item.display_name}</b> },
            { id: "id", header: "Spoke ID", cell: item => <code>{item.scope_ref}</code> },
            { id: "hub", header: "Hub", cell: item => <code>{item.hub_scope_ref}</code> },
            { id: "owner", header: "Owner group", cell: item => item.group_name ?? item.owner_ref },
            { id: "usecases", header: "Use cases", cell: item => { const ids = useCases(item.scope_ref); return ids.length ? `${ids.length} (${ids.join(", ")})` : "none"; } },
            { id: "actions", header: "Actions", minWidth: 130, cell: item => <RowActions label={`Actions of ${item.spoke_id}`} actions={[
              { icon: "edit", text: `Edit ${item.spoke_id}`, disabledReason: "Edit is not built yet: there is no route that changes a spoke" },
              { icon: "remove", text: `Remove ${item.spoke_id}`, loading: remove.isPending, onClick: () => remove.mutate(item.spoke_id),
                disabledReason: !canCreate ? "Needs the control:activate grant" : useCases(item.scope_ref).length > 0 ? "Remove is off while the spoke has use cases"
                  : remove.isPending ? "A remove is running" : undefined },
              { icon: "angle-right", text: `Open controls of ${item.spoke_id}`, onClick: () => navigate(`/controller/spokes?spoke=${encodeURIComponent(item.scope_ref)}`) }]} /> },
          ]} />
        <Box variant="small" color="text-body-secondary">Edit is not built yet: there is no route that changes a spoke. Remove is off while a spoke has use cases.</Box>
      </SpaceBetween></Panel> },
    { id: "new", label: "New spoke", content: <Panel title={<Title>New spoke</Title>} chip={<Chip tone={create.data ? "ok" : "neutral"}>{create.data ? "Created" : "Add new"}</Chip>} summary="Spoke ID, display name, hub and owner group; the saga makes the scope and record.">
      <SpaceBetween size="m">
        <ErrorMessage error={create.error} />
        <SpaceBetween direction="horizontal" size="s">
          {field("spoke_id", "Spoke ID", "Lower case, e.g. team-a")}{field("display_name", "Display name", "Shown in the Console")}
          {field("hub_scope_ref", "Hub", "The hub it sits under, e.g. hub:demo")}{field("owner_ref", "Owner group", "Who owns it, e.g. owner:platform")}
        </SpaceBetween>
        <div><Button disabled={!canCreate || create.isPending || Object.values(form).some(value => !value.trim())} loading={create.isPending} onClick={() => create.mutate()}>Create spoke</Button></div>
        {create.data && <Alert type="success">Created {create.data.scope_ref}.</Alert>}
      </SpaceBetween></Panel> },
  ]} />;
}

// Universal and Spoke controls: what is live on the Gateway for the selected use case, and Enforce.
function LiveOnGateway({ scope }: { scope: string }) {
  const useCaseRef = scope.replace(/^application:/, "use-case:");  // native settings are keyed on the use-case ref
  const live = useNativeSettings(useCaseRef).data;  // same query as LiveSettings below: one read, shared cache
  const observed = live?.status === "available" && live.data.status === "available" ? `Live · read from AgentCore ${recordedTime(live.data.observed_at)}` : live ? "Live · AgentCore read unavailable" : "Live · reading AgentCore";
  // Shown inside Policies, Guardrails and Rate limits only (A7): one read, shared cache.
  return <div className="control-live"><SpaceBetween size="s">
    <div><b>Live on the Gateway</b> <Chip tone={live?.status === "available" && live.data.status === "available" ? "ok" : "warn"}>{observed}</Chip>
      <Box variant="span" color="text-body-secondary"> Read from AgentCore Policy and the Gateway; Enforce runs the newest stored settings change, then reads it back.</Box></div>
    {useCaseRef && <SettingsReadBack useCaseRef={useCaseRef} />}<LiveSettings useCaseRef={useCaseRef} /><Enforce useCaseRef={useCaseRef} /></SpaceBetween></div>;
}

const titles: Record<ControllerView, { title: string; description: string }> = {
  overview: { title: "History", description: "The audit hash chain: every save, approval and run, each record naming the one before it." },
  universal: { title: "Universal controls", description: "Hub-level controls that every use case inherits." },
  "spoke-list": { title: "Spokes", description: "The spokes that group use cases, and creating a new one. Spoke controls are on their own page." },
  spokes: { title: "Spoke controls", description: "The same controls as Universal controls, for one spoke: tighten only." },
  registry: { title: "Catalogue", description: "Every catalogue record across the use cases you can see." },
  reviews: { title: "Candidate reviews", description: "Every use case waiting for your approval: one row each, with its record changes and its build checks together." },
};
// The Controller screen for one section.
export function ControllerWorkspace({ view }: { view: ControllerView }) {
  const { applicationRef } = useScope();
  return <SpaceBetween size="l">
    <Header variant="h1" description={titles[view].description}>{titles[view].title}</Header>
    <AssistantProposalReview section="control" />
    {view === "overview" && <History scope={applicationRef} />}
    {view === "universal" && <BoxedPage><ControlLayers level="hub" live={<LiveOnGateway scope={applicationRef} />} /></BoxedPage>}
    {view === "spoke-list" && <BoxedPage><Spokes /></BoxedPage>}
    {view === "spokes" && <BoxedPage><ControlLayers level="spoke" live={<LiveOnGateway scope={applicationRef} />} /></BoxedPage>}
    {view === "registry" && <Catalogue />}
    {view === "reviews" && <BoxedPage><CandidateReviews /></BoxedPage>}
  </SpaceBetween>;
}
