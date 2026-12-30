// Native enforcement views shared by Control and Execute: live Policy, rate limits and targets; the rendered Cedar diff;
// Enforce (run the stored settings change, then read back); the audit hash chain; the pause
// forbid with its pending state; native Check it's live; and AgentCore policy-decision and throttle metrics. A route
// whose lane has not landed shows its reason; nothing is sample or zero.
import { Component, useEffect, useState, type ReactNode } from "react";
import { useInfiniteQuery, useMutation, useMutationState, useQuery, useQueryClient } from "@tanstack/react-query";
import { Alert, Badge, Box, Button, ExpandableSection, FormField, Header, Input, SpaceBetween, StatusIndicator, Table, type StatusIndicatorProps, type TableProps } from "@cloudscape-design/components";
import type * as Wire from "./contracts.generated";
import type { Read } from "./executeApi";
import { useSessionPermission } from "./UseCases";
import * as native from "./nativeApi";
import { AgentPanel } from "./AgentPanel";
import { routeSource } from "./agentRun";
import { Empty, ErrorMessage, Ref, useNow, usePermission } from "./ui";
import { HashValue, WithHashes, actorLabel } from "./HashValue";
import { DetailPanel } from "./Boxes";
import { RECENT_PAGE, RecentList } from "./RecentList";
import { recordedTime } from "./operationsModel";

const OUTCOME: Record<Wire.LiveCheckOutcome, StatusIndicatorProps.Type> = { PASS: "success", FAIL: "error", UNKNOWN: "warning" };
const POLICY: Record<Wire.PolicyStatus, StatusIndicatorProps.Type> = {
  ACTIVE: "success", CREATING: "in-progress", UPDATING: "in-progress", DELETING: "in-progress",
  CREATE_FAILED: "error", UPDATE_FAILED: "error", DELETE_FAILED: "error",
};
// The same checks in two or three words, for the one-line summary.
const NATIVE_CHECK_SHORT: Record<Wire.NativeLiveCheckKind, string> = {
  "stack-digest-match": "stack digest", "gateway-enforced": "Gateway enforcement", "policies-active-and-equal": "policies",
  "rate-limits-equal": "rate limits", "target-ready": "Gateway target", "runtime-on-approved-version": "runtime version",
  "hub-security": "hub security", "cost-measured": "cost", "telemetry-seen": "telemetry", "registry-record": "registry record",
  "route-cap-enforced": "route cap", "budget-in-effect": "budget in effect", "retention-in-effect": "log retention",
};
export const NATIVE_CHECK: Record<Wire.NativeLiveCheckKind, string> = {
  "stack-digest-match": "The stack carries the approved template digest",
  "gateway-enforced": "Gateway has its authorizer and the policy engine attached in ENFORCE",
  "policies-active-and-equal": "Every policy is ACTIVE and equal to the approved artifact",
  "rate-limits-equal": "Rate limits equal the approved artifact",
  "target-ready": "Gateway target is READY",
  "runtime-on-approved-version": "Runtime runs the approved stack version",
  "hub-security": "Hub Security holds (encryption, denied IAM actions)",
  "cost-measured": "Cost is measured (an estimate at list price)",
  "telemetry-seen": "Traces and metrics arrive",
  "registry-record": "The stack registry record exists (DRAFT, PENDING_APPROVAL or APPROVED; a present DRAFT passes)",
  "route-cap-enforced": "A call above max_tokens on the use case's model route is denied",
  "budget-in-effect": "A monthly budget is in effect; the automatic pause holds the use case to it",
  "retention-in-effect": "The stack keeps logs at least as long as the retention in effect",
};

// Loading, error, the route's unavailable reason, or the data.
export function NativeRead<T>({ query, what, children }: { query: { data?: Read<T>; error: unknown; isLoading: boolean; refetch: () => unknown }; what: string; children: (data: T) => ReactNode }) {
  if (query.error) return <ErrorMessage error={query.error} retry={() => { void query.refetch(); }} />;
  if (query.isLoading || !query.data) return <StatusIndicator type="loading">Loading {what}</StatusIndicator>;
  if (query.data.status === "unavailable") return <Alert type="info" header={`${what} unavailable`}>{query.data.reason} No values are shown.</Alert>;
  const data = query.data.data;
  // The callback runs inside the boundary (a child component), so its own field reads are caught too.
  return <ReadBoundary what={what}><Rendered render={() => children(data)} /></ReadBoundary>;
}

const Rendered = ({ render }: { render: () => ReactNode }) => <>{render()}</>;
// A reply of the wrong shape fails this one panel, never the whole Console (no values are shown for it).
export class ReadBoundary extends Component<{ what: string; children: ReactNode }, { error: Error | null }> {
  state = { error: null as Error | null };
  static getDerivedStateFromError(error: Error) { return { error }; }
  render() {
    return this.state.error ? <Alert type="error" header={`${this.props.what} unreadable`}>The reply does not have the expected shape ({this.state.error.message}). No values are shown.</Alert>
      : this.props.children;
  }
}
// Hashes, digests and raw records a reader needs only to audit or debug: collapsed under one heading.
export const TechnicalDetails = ({ children }: { children: ReactNode }) => <ExpandableSection headerText="Technical details" variant="footer">{children}</ExpandableSection>;
const reasons = (items: readonly string[]) => items.length ? items.join("; ") : "—";
const when = (value: string) => recordedTime(value);

export const useNativeSettings = (useCaseRef: string) => useQuery({ queryKey: ["native-settings", useCaseRef], queryFn: () => native.nativeSettings(useCaseRef), enabled: Boolean(useCaseRef) });
export const useSettingsChanges = (useCaseRef: string) => useQuery({ queryKey: ["native-settings-changes", useCaseRef], queryFn: () => native.settingsChanges(useCaseRef), enabled: Boolean(useCaseRef) });

// What is live on the Gateway and its policy engine for one use case.
export function LiveSettingsTables({ live }: { live: Wire.NativeSettingsRead }) {
  if (live.status === "unavailable") return <Alert type="info" header="Live settings unavailable">{live.reason} No values are shown.</Alert>;
  return <SpaceBetween size="m">
    <Table variant="embedded" wrapLines items={live.policies} trackBy="policy_id" ariaLabels={{ tableLabel: "Live Cedar policies" }}
      header={<Header3 count={live.policies.length}>Cedar policies</Header3>} empty={<Empty>No policy is live for this use case.</Empty>} columnDefinitions={[
        { id: "name", header: "Policy", cell: item => <code>{item.name}</code> },
        { id: "status", header: "Status", cell: item => <StatusIndicator type={POLICY[item.status]}>{item.status}</StatusIndicator> },
        { id: "mode", header: "Enforcement", cell: item => item.enforcement_mode },
        { id: "reasons", header: "Status reasons", cell: item => reasons(item.status_reasons) },
        { id: "digest", header: "Definition digest", cell: item => <HashValue value={item.definition_digest} friendly="Policy text" /> },
      ]} />
    <DetailPanel label="Gateway and policy engine" items={[
      { label: "Gateway", value: <Ref value={live.gateway_ref} /> },
      { label: "Engine mode", value: live.engine_mode ? <Badge color={live.engine_mode === "ENFORCE" ? "green" : "grey"}>{live.engine_mode}</Badge> : "Unknown" },
      { label: "Observed", value: when(live.observed_at) },
    ]} />
    <Table variant="embedded" wrapLines items={live.rate_limits} trackBy="rate_limit_id" ariaLabels={{ tableLabel: "Live rate limits" }}
      header={<Header3 count={live.rate_limits.length}>Rate limits (traffic shaping, fail open)</Header3>} empty={<Empty>No rate limit is live.</Empty>} columnDefinitions={[
        { id: "name", header: "Rate limit", cell: item => <code>{item.name}</code> },
        { id: "keys", header: "Keyed on", cell: item => item.dimension_keys.join(", ") },
        { id: "entries", header: "Entries", cell: item => item.entries.map(entry => `${entry.values.join("/")}: ${entry.limit} ${entry.metric} per ${entry.period_seconds} s`).join("; ") },
        { id: "status", header: "Status", cell: item => `${item.status}${item.status_reasons.length ? ` (${reasons(item.status_reasons)})` : ""}` },
      ]} />
    <Table variant="embedded" wrapLines items={live.gateway_targets} trackBy="target_id" ariaLabels={{ tableLabel: "Live Gateway targets" }}
      header={<Header3 count={live.gateway_targets.length}>Gateway targets</Header3>} empty={<Empty>No Gateway target is live.</Empty>} columnDefinitions={[
        { id: "name", header: "Target", cell: item => <code>{item.name}</code> },
        { id: "status", header: "Status", cell: item => <StatusIndicator type={item.status === "READY" ? "success" : "warning"}>{item.status}</StatusIndicator> },
        { id: "reasons", header: "Status reasons", cell: item => reasons(item.status_reasons) },
      ]} />
  </SpaceBetween>;
}
const Header3 = ({ count, children }: { count: number; children: ReactNode }) => <Box variant="h4">{children} ({count})</Box>;

export function LiveSettings({ useCaseRef }: { useCaseRef: string }) {
  const live = useNativeSettings(useCaseRef);
  if (!useCaseRef) return <Box color="text-body-secondary">Choose a use case to see what is live on the Gateway.</Box>;
  return <NativeRead query={live} what="Live settings">{data => <LiveSettingsTables live={data} />}</NativeRead>;
}

// Enforce = run the newest stored settings change, then read the live state back. Effective only on read-back.
export function Enforce({ useCaseRef }: { useCaseRef: string }) {
  const client = useQueryClient(), canActivate = useSessionPermission("control:activate");  // server authorizes
  const changes = useSettingsChanges(useCaseRef);
  const run = useMutation({ mutationFn: (digest: string) => native.runSettings({ use_case_ref: useCaseRef, settings_artifact_digest: digest }),
    onSettled: () => { void client.invalidateQueries({ queryKey: ["native-settings", useCaseRef] }); void client.invalidateQueries({ queryKey: ["native-audit"] }); } });
  if (!useCaseRef) return null;
  return <NativeRead query={changes} what="Settings changes">{items => {
    const head = items[0];
    if (!head) return <Box color="text-body-secondary">No settings change is stored for this use case.</Box>;
    return <SpaceBetween size="s">
      <Box><HashValue value={head.digest} friendly="Newest settings change" />: {head.cedar_policies.length} Cedar policies, {head.guardrail_rules.length} guardrail rules, {head.rate_limits.length} rate limits, target <code>{head.gateway_target?.name ?? "none"}</code>.</Box>
      <div><Button variant="primary" disabled={!canActivate || run.isPending} loading={run.isPending} onClick={() => run.mutate(head.digest)}>Enforce (apply and read back)</Button></div>
      <ErrorMessage error={run.error} />
      {run.data && <SettingsResult result={run.data} />}
    </SpaceBetween>;
  }}</NativeRead>;
}

export function SettingsResult({ result }: { result: Wire.SettingsSaveResult }) {
  return result.outcome === "effective"
    ? <Alert type="success" header="Effective">Every policy, rate limit and target read back as applied. <HashValue value={result.audit_digest} friendly="Audit record" />.</Alert>
    : <Alert type="error" header="Not effective">{result.reasons.join("; ")} <HashValue value={result.audit_digest} friendly="Audit record" />.</Alert>;
}

// The rendered Cedar of a settings change, diffed against live by name and definition digest.
export function CedarDiffView({ artifact, live }: { artifact: Wire.SettingsChangeArtifact; live: Wire.NativeSettingsRead | null }) {
  const [rows, setRows] = useState<native.CedarDiffRow[] | null>(null);
  useEffect(() => {
    let current = true;
    if (live && live.status === "available") void native.cedarDiff(artifact, live).then(next => { if (current) setRows(next); });
    return () => { current = false; };
  }, [artifact, live]);
  const color = { added: "green", changed: "blue", removed: "red", unchanged: "grey" } as const;
  return <SpaceBetween size="s">
    {!live || live.status !== "available" ? <Alert type="info" header="Diff against live unavailable">{live?.reason ?? "The live settings read is unavailable."} The rendered Cedar is shown without a diff.</Alert> : null}
    <Table variant="embedded" wrapLines ariaLabels={{ tableLabel: "Rendered Cedar diff" }} trackBy="name"
      items={rows ?? [...artifact.cedar_policies, ...artifact.guardrail_rules].map(spec => ({ name: spec.name, change: "unchanged" as const, definition: spec.definition, live_status: null }))}
      columnDefinitions={[
        { id: "name", header: "Policy", cell: item => <code>{item.name}</code> },
        { id: "change", header: "Against live", cell: item => rows ? <Badge color={color[item.change]}>{item.change}</Badge> : "not compared" },
        { id: "live", header: "Live status", cell: item => item.live_status ?? "not live" },
        { id: "cedar", header: "Cedar", cell: item => item.definition ? <ExpandableSection headerText="Rendered Cedar"><pre className="universal-code">{item.definition}</pre></ExpandableSection> : "removed" },
      ]} empty={<Empty>This settings change holds no Cedar.</Empty>} />
  </SpaceBetween>;
}

// History: the audit hash chain of a scope with its verification; rollback re-runs the v<N-1> settings artifact.
export function AuditHistory({ scopeRef, rollbackFrom }: { scopeRef: string; rollbackFrom?: number }) {
  const client = useQueryClient(), canRollBack = usePermission("execute:resilience");
  // Pages of 5 records, newest first; the next page is the records before the oldest one read (sequences start at 0).
  const pages = useInfiniteQuery({ queryKey: ["native-audit", scopeRef], enabled: Boolean(scopeRef), initialPageParam: undefined as number | undefined,
    queryFn: ({ pageParam }) => native.auditChain(scopeRef, { limit: RECENT_PAGE, before: pageParam }),
    getNextPageParam: page => page.status === "available" && page.data.records[0]?.sequence ? page.data.records[0].sequence : undefined });
  const chain = { data: pages.data?.pages[0], error: pages.error, isLoading: pages.isLoading, refetch: pages.refetch };
  const records = pages.data?.pages.flatMap(page => page.status === "available" ? [...page.data.records].reverse() : []) ?? [];
  const verify = useQuery({ queryKey: ["native-audit-verify", scopeRef], queryFn: () => native.verifyAuditChain(scopeRef), enabled: Boolean(scopeRef) });
  const [reason, setReason] = useState("");
  const rollback = useMutation({ mutationFn: (from: number) => native.rollback({ use_case_ref: scopeRef, from_version: from, to_version: from - 1, reason: reason.trim() }),
    onSettled: () => { void client.invalidateQueries({ queryKey: ["native-audit", scopeRef] }); void client.invalidateQueries({ queryKey: ["native-settings", scopeRef] }); } });
  return <SpaceBetween size="m">
    <NativeRead query={verify} what="Audit chain verification">{result => <StatusIndicator type={OUTCOME[result.outcome]}>
      {result.outcome === "PASS" ? <>{`Chain verified, ${result.records_checked} records`} <HashValue value={result.head_digest} friendly="head" /></> : `${result.outcome}: ${result.reason}${result.first_broken_sequence !== null ? ` (first broken record ${result.first_broken_sequence})` : ""}`}
      {` · ${result.algorithm}, ${result.mode} mode`}</StatusIndicator>}</NativeRead>
    <NativeRead query={chain} what="Audit chain">{data => <RecentList items={records} label="audit records" total={data.records.length ? data.records.at(-1)!.sequence + 1 : 0}
      hasMore={pages.hasNextPage} onMore={() => { void pages.fetchNextPage(); }} loadingMore={pages.isFetchingNextPage}
      onRefresh={() => { void pages.refetch(); }} refreshing={pages.isFetching && !pages.isFetchingNextPage} refreshedAt={pages.dataUpdatedAt}>{visible =>
      <Table wrapLines items={[...visible]} trackBy="record_digest" ariaLabels={{ tableLabel: "Audit chain" }}
      header={<Box variant="h3">Audit chain ({data.records.length ? data.records.at(-1)!.sequence + 1 : 0}), newest first</Box>} empty={<Empty>No audit record yet.</Empty>} columnDefinitions={[
        { id: "sequence", header: "#", cell: item => item.sequence },
        { id: "action", header: "Action", cell: item => item.action },
        { id: "subject", header: "Subject", cell: item => <Ref value={item.subject_ref} /> },
        { id: "actor", header: "By", cell: item => <HashValue value={item.actor_ref} friendly={actorLabel(item.actor_ref)} /> },
        { id: "when", header: "Recorded", cell: item => when(item.recorded_at) },
        { id: "digest", header: "Record digest", cell: item => <HashValue value={item.record_digest} friendly={`Audit record #${item.sequence}`} /> },
        { id: "previous", header: "Previous", cell: item => item.previous_digest ? <HashValue value={item.previous_digest} friendly={`Audit record #${item.sequence - 1}`} /> : "none (first record)" },
      ]} />}</RecentList>}</NativeRead>
    {rollbackFrom !== undefined && rollbackFrom >= 2 && <SpaceBetween size="xs">
      <Box variant="h4">Roll back settings to v{rollbackFrom - 1}</Box>
      <FormField label="Reason" description="Required."><Input ariaLabel="Settings rollback reason" value={reason} onChange={({ detail }) => setReason(detail.value)} /></FormField>
      <div><Button disabled={!canRollBack || !reason.trim() || rollback.isPending} loading={rollback.isPending} onClick={() => rollback.mutate(rollbackFrom)}>Roll back to v{rollbackFrom - 1}</Button></div>
      <ErrorMessage error={rollback.error} />
      {rollback.data && <SettingsResult result={rollback.data} />}
    </SpaceBetween>}
  </SpaceBetween>;
}

// The pause forbid: paused only once the forbid reads back ACTIVE; until then a requested change is pending.
export function PauseForbid({ useCaseRef, requested }: { useCaseRef: string; requested: boolean }) {
  const state = useQuery({ queryKey: ["native-pause", useCaseRef], queryFn: () => native.pauseState(useCaseRef), enabled: Boolean(useCaseRef),
    refetchInterval: requested ? 5_000 : 60_000 });
  if (state.data?.status === "unavailable") return <Box color="text-body-secondary">{requested ? "Pending: " : ""}pause state unavailable ({state.data.reason})</Box>;
  const data = state.data?.status === "available" ? state.data.data : undefined, view = native.pauseView(data, requested);
  const type = { paused: "stopped", pending: "pending", running: "success", unknown: "warning" } as const;
  const label = { paused: `Paused (forbid ${data?.forbid_policy_name} ACTIVE)`, pending: "Pending: waiting for the forbid to read back ACTIVE", running: "Running", unknown: `Unknown${data?.reason ? `: ${data.reason}` : ""}` };
  return <StatusIndicator type={type[view]}>{label[view]}</StatusIndicator>;
}

// Native Check it's live: every row against the approved artifacts; UNKNOWN is a fail. A failed row gets triage advice.
// A changed runKey runs it (Execute and verify); while only telemetry is UNKNOWN it re-runs every 60 s for up to 30 min.
// One long step while it runs: its name and elapsed time, "checked N times, next in Xs" for a polling step, and the
// detail (stack resources, newest event) in an expander. Ticks every second.
export type PollProgress = { started: number; checks?: number; nextAt?: number | null };
const clock = (ms: number) => { const s = Math.max(0, Math.round(ms / 1000)); return s < 60 ? `${s} s` : `${Math.floor(s / 60)} min ${s % 60} s`; };
export function StepProgress({ label, poll, children, open = false }: { label: string; poll: PollProgress; children?: ReactNode; open?: boolean }) {
  const now = useNow();
  const checked = poll.checks ? `checked ${poll.checks} ${poll.checks === 1 ? "time" : "times"}${poll.nextAt ? `, next in ${Math.max(0, Math.ceil((poll.nextAt - now) / 1000))}s` : ""}` : "";
  return <div aria-label={`Progress ${label}`}><SpaceBetween size="xxs">
    <StatusIndicator type="in-progress">{label}: {clock(now - poll.started)} elapsed</StatusIndicator>
    {checked && <Box variant="small" color="text-body-secondary">{checked}</Box>}
    {children && <ExpandableSection headerText="Details" variant="footer" defaultExpanded={open}>{children}</ExpandableSection>}
  </SpaceBetween></div>;
}

// Plain names for the resource types a use-case stack holds; any other type shows the last part of its name.
const RESOURCE_NAME: Record<string, string> = {
  "AWS::Bedrock::KnowledgeBase": "Knowledge base", "AWS::Bedrock::DataSource": "Knowledge base data source",
  "AWS::Bedrock::Guardrail": "Guardrail", "AWS::BedrockAgentCore::Runtime": "Agent Runtime",
  "AWS::BedrockAgentCore::RuntimeEndpoint": "Agent Runtime endpoint", "AWS::BedrockAgentCore::Memory": "Agent memory",
  "AWS::BedrockAgentCore::GatewayTarget": "Gateway target", "AWS::IAM::Role": "IAM role", "AWS::IAM::Policy": "IAM policy",
  "AWS::IAM::ManagedPolicy": "IAM policy", "AWS::Lambda::Function": "Lambda function", "AWS::S3::Bucket": "S3 bucket",
  "AWS::S3::BucketPolicy": "S3 bucket policy", "AWS::KMS::Key": "Encryption key", "AWS::KMS::Alias": "Encryption key alias",
  "AWS::Logs::LogGroup": "Log group", "AWS::SSM::Parameter": "Parameter", "AWS::SQS::Queue": "Queue",
  "AWS::DynamoDB::Table": "Table", "AWS::RDS::DBInstance": "Database", "AWS::OpenSearchServerless::Collection": "Vector collection",
  "AWS::OpenSearchServerless::SecurityPolicy": "Vector collection security policy",
  "AWS::OpenSearchServerless::AccessPolicy": "Vector collection access policy",
  "AWS::S3Vectors::VectorBucket": "Vector bucket", "AWS::S3Vectors::Index": "Vector index",
};
// Friendly names of the deploy view's groups (the AWS service namespace of a type); any other shows its AWS name.
export const GROUP_NAME: Record<string, string> = { IAM: "Security", KMS: "Security", Bedrock: "Knowledge", S3Vectors: "Knowledge",
  OpenSearchServerless: "Knowledge", BedrockAgentCore: "Agent", Logs: "Logs and traces", Custom: "Custom" };
// shortcut: typical times from past deploys, not a read; update when the stack gains other slow resources.
export const USUALLY: Record<string, string> = { "AWS::Bedrock::KnowledgeBase": "10 to 15 min", "AWS::BedrockAgentCore::Runtime": "2 min" };
export const resourceName = (type: string, logicalId: string) =>
  RESOURCE_NAME[type] ?? (type ? type.split("::").at(-1)!.replace(/([a-z])([A-Z])/g, "$1 $2") : logicalId);
export type ResourceState = "done" | "running" | "waiting" | "failed";
export type ResourceRow = { logicalId: string; type: string; name: string; state: ResourceState; reason: string | null };

// One row per change-set resource (plus any in progress the change set does not list). The read names only the
// resources in progress and the newest event, so a resource seen running earlier counts as done; the rest wait.
// betweenReads: resources the server counts as done that no read saw (they finished inside one poll interval).
export function resourceRows(changes: string[], progress: Wire.StackProgress | null, seen: ReadonlySet<string>, stackDone: boolean) {
  const listed = changes.map(item => { const [, logicalId = "", type = ""] = item.split(" "); return { logicalId, type }; });
  for (const id of progress?.in_progress ?? []) if (!listed.some(item => item.logicalId === id)) listed.push({ logicalId: id, type: "" });
  const event = progress?.latest_event;
  const rows: ResourceRow[] = listed.map(({ logicalId, type }) => {
    const latest = event?.logical_id === logicalId ? event : null;
    const state: ResourceState = stackDone ? "done" : progress?.in_progress.includes(logicalId) ? "running"
      : latest && /FAILED$/.test(latest.status) ? "failed"
      : (latest && /_COMPLETE$/.test(latest.status) && !/ROLLBACK/.test(latest.status)) || seen.has(logicalId) ? "done" : "waiting";
    return { logicalId, type, name: resourceName(type, logicalId), state, reason: state === "failed" ? latest?.reason ?? null : null };
  });
  const done = rows.filter(row => row.state === "done").length;
  return { rows, betweenReads: progress && !stackDone ? Math.max(0, Math.min(progress.resources_complete - done, rows.filter(row => row.state === "waiting").length)) : 0 };
}

export function NativeCheckLive({ useCaseRef, runKey = 0 }: { useCaseRef: string; runKey?: number }) {
  const canCheck = usePermission("execute:read"), client = useQueryClient();
  const [rerunUntil, setRerunUntil] = useState<number | null>(null);
  const [last, setLast] = useState<Wire.NativeLiveCheckResult | null>(null);  // kept while a re-run is pending
  const [runs, setRuns] = useState<{ started: number; checks: number; at: number } | null>(null);
  const counted = (result: Wire.NativeLiveCheckResult) => { setLast(result); setRuns(previous => ({ started: previous?.started ?? Date.now(), checks: (previous?.checks ?? 0) + 1, at: Date.now() })); };
  // A passing check records Onboarded: refresh the plans, so Onboarding and Controls in action read the same state.
  const check = useMutation({ mutationKey: checkLiveKey(useCaseRef), mutationFn: () => native.checkLive(useCaseRef), onSuccess: counted,
    onSettled: () => { void client.invalidateQueries({ queryKey: ["native-onboarding"] }); } });
  const { mutate } = check;
  useEffect(() => { if (runKey > 0) mutate(); }, [runKey, mutate]);
  const waiting = Boolean(last && native.waitingOnTelemetry(last));
  useEffect(() => {
    if (!waiting) { setRerunUntil(null); return; }
    const until = rerunUntil ?? Date.now() + native.TELEMETRY_RECHECK.forMs;
    if (rerunUntil === null) setRerunUntil(until);
    if (Date.now() >= until) return;
    const timer = setTimeout(() => mutate(), native.TELEMETRY_RECHECK.everyMs);
    return () => clearTimeout(timer);
  }, [waiting, last, rerunUntil, mutate]);
  return <SpaceBetween size="s">
    <div><Button disabled={!canCheck || check.isPending} loading={check.isPending} onClick={() => { setRerunUntil(null); setRuns(null); check.mutate(); }}>Check it's live (native)</Button></div>
    {check.isPending && !waiting && <StatusIndicator type="loading">Running Check it's live</StatusIndicator>}
    {waiting && rerunUntil !== null && runs && Date.now() < rerunUntil && <StepProgress label="Waiting for telemetry"
      poll={{ started: runs.started, checks: runs.checks, nextAt: check.isPending ? null : runs.at + native.TELEMETRY_RECHECK.everyMs }} />}
    {waiting && rerunUntil !== null && <Box variant="small" color="text-body-secondary">{Date.now() < rerunUntil
      ? `Only "Traces and metrics arrive" is UNKNOWN: re-checking every 60 s until ${new Date(rerunUntil).toLocaleTimeString()}. Ask the agent one question so telemetry exists.`
      : "Telemetry did not arrive within 30 min of re-checking. Ask the agent a question, then click Check it's live again."}</Box>}
    <ErrorMessage error={check.error} />
    {last && <NativeLiveRows result={last} />}
  </SpaceBetween>;
}

export const checkLiveKey = (useCaseRef: string) => ["native-check-live", useCaseRef];

// One plain status line per use case with one next action, from the plan and the newest Check it's live of this page.
// The latest Check it's live result of this plan's version, if this page ran one.
export function useLatestCheck(plan: Wire.NativeOnboardingPlan) {
  const results = useMutationState({ filters: { mutationKey: checkLiveKey(plan.approval.use_case_ref), status: "success" },
    select: mutation => mutation.state.data as Wire.NativeLiveCheckResult | undefined });
  const latest = results.at(-1);
  return latest?.approval.version === plan.approval.version ? latest : undefined;
}
// next: the Execute flow's current node, named in the line before any Check it's live result.
export function OnboardingStatus({ plan, next }: { plan: Wire.NativeOnboardingPlan; next?: string }) {
  const ref = plan.approval.use_case_ref, check = useLatestCheck(plan);
  return <StatusIndicator type={onboardingTone(plan, check)}><span aria-label={`Onboarding status ${ref}`}>{onboardingStatus(plan, check, next)}</span></StatusIndicator>;
}

// The colour of the status line: only an actual Check it's live result is green or red; before one it is info.
export function onboardingTone(plan: Wire.NativeOnboardingPlan, check?: Wire.NativeLiveCheckResult): StatusIndicatorProps.Type {
  // red only for a row that really FAILS; an UNKNOWN (pending) row is amber
  if (check) return check.rows.some(row => row.outcome === "FAIL") ? "error" : check.rows.some(row => row.outcome !== "PASS") ? "warning" : "success";
  return plan.onboarded_at ? "success" : "info";
}

export function onboardingStatus(plan: Wire.NativeOnboardingPlan, check?: Wire.NativeLiveCheckResult, next?: string): string {
  const open = check?.rows.filter(row => row.outcome !== "PASS") ?? [];
  const failed = open.filter(row => row.outcome === "FAIL");
  const names = (rows: Wire.NativeLiveCheckRow[]) => rows.map(row => NATIVE_CHECK_SHORT[row.kind]).join(", ");
  const checks = (count: number) => `${count} check${count === 1 ? "" : "s"}`;
  if (check && failed.length) return `Not live: ${checks(failed.length)} failed (${names(failed)}). Next: ${NATIVE_CHECK[failed[0].kind]}: ${failed[0].detail}`;
  if (check && !check.live && plan.onboarded_at) return `Onboarded · ${checks(open.length)} pending (${names(open)})`;
  if (check && !check.live) return `Not live yet: ${checks(open.length)} pending (${names(open)}). Next: ${open[0] ? `${NATIVE_CHECK[open[0].kind]}: ${open[0].detail}` : "run Check it's live again."}`;
  if (check && open.length) return `Live. ${NATIVE_CHECK[open[0].kind]} pending. Next: ${open[0].detail}`;
  if (check) return "Live. Every check passed. Optional: Try a question in Check it's live.";
  if (plan.onboarded_at) return `Onboarded on ${when(plan.onboarded_at)}. Next: run Check it's live to see the current state.`;
  return `Allowed to deploy. Next: ${next || "Deploy"}.`;
}

export function ApprovalDigests({ approval }: { approval: Wire.NativeApproval }) {
  return <DetailPanel label={`Approval v${approval.version}`} items={[
    { label: "Approved version", value: `v${approval.version}` },
    { label: "Approved by", value: `${approval.approved_by_name ?? "a Console user"} on ${when(approval.approved_at)}` },
    { label: "Stack", value: <code>{approval.stack_artifact.stack_name}</code> },
    { label: "Settings artifact", value: <HashValue value={approval.settings_artifact_digest} friendly={`Settings v${approval.version}`} /> },
    { label: "CloudFormation template", value: <HashValue value={approval.stack_artifact.template_digest} friendly={`Template of v${approval.version}`} /> },
    { label: "Audit record", value: <HashValue value={approval.audit_ref} friendly="Audit record" /> },
    { label: "Approver", value: <HashValue value={approval.approved_by_ref} friendly={approval.approved_by_name ?? actorLabel(approval.approved_by_ref)} /> },
  ]} />;
}

// The submitter as a person (name or email), with the raw actor ID behind its hash (no Technical details here).
export function SubmittedBy({ candidate }: { candidate: Wire.NativeCandidate }) {
  return <>submitted by <HashValue value={candidate.submitted_by_ref} friendly={candidate.submitted_by_name ?? actorLabel(candidate.submitted_by_ref)} /></>;
}

// Ask the agent's reply: the answer sentence, each cited source file with a short excerpt, the raw reply collapsed.
// The element labelled "Agent answer" carries the raw reply as JSON in data-json (read by the hosted journey).
// A use-case policy's friendly name from its id, part or the Gateway's truncated form (native_agentcore.policy_label).
export function policyLabel(policy: string): string {
  if (policy.includes("guard_in_prom")) return "Prompt attack guardrail";
  if (policy.includes("guard_in_cont")) return "Content filter guardrail";
  if (policy.includes("max_tokens")) return "max_tokens cap";
  if (/(^|_)models(_|-|$)/.test(policy)) return "Model permit";
  return policy;
}

// The agent's reply to a Gateway 403 on its model call (simple-rag kit #12): a policy outcome, not an error.
const DENIED: Record<string, (policy?: string) => string> = {
  blocked: policy => `Blocked by: ${policy ? policyLabel(policy) : "a policy (not named)"}`,
  guard_error: () => "Guardrail could not be evaluated",
  default_deny: () => "No policy allows this call",
  refused: () => "The model call was refused",
};

export function AgentAnswer({ answer }: { answer: Record<string, unknown> }) {
  const text = (value: unknown) => typeof value === "string" && value.trim() ? value : undefined;
  const denied = typeof answer.outcome === "string" ? DENIED[answer.outcome]?.(text(answer.policy)) : undefined;
  const sentence = denied ?? text(answer.answer) ?? text(answer.refusal) ?? text(answer.detail) ?? "The reply holds no answer text.";
  const sources = (Array.isArray(answer.citations) ? answer.citations : []).map((item: unknown) => {
    const record = item && typeof item === "object" ? item as Record<string, unknown> : {};
    const uri = text(item) ?? text(record.uri) ?? text(record.source) ?? text(record.location) ?? "";
    const excerpt = text(record.excerpt) ?? text(record.text) ?? text(record.snippet) ?? text(answer.fact);
    return { uri, file: uri.split("/").pop() || uri, excerpt: excerpt && excerpt.length > 200 ? `${excerpt.slice(0, 200)}...` : excerpt };
  }).filter(item => item.uri);
  return <div aria-label="Agent answer" data-json={JSON.stringify(answer)}>
    <SpaceBetween size="xs">
      <Box>{sentence}</Box>
      {sources.map(item => <Box key={item.uri} variant="small">Source: <code>{item.file}</code>{item.excerpt ? <> · "{item.excerpt}"</> : null}</Box>)}
      {text(answer.trace_id) && <Box variant="small" color="text-body-secondary">Trace <code>{text(answer.trace_id)}</code></Box>}
      <TechnicalDetails><pre aria-label="Agent answer JSON" className="deploy-command">{JSON.stringify(answer, null, 2)}</pre></TechnicalDetails>
    </SpaceBetween>
  </div>;
}

// The summary chip follows the row's own result: FAIL red, UNKNOWN amber.
const CHIP: Record<Wire.LiveCheckOutcome, { color: "red" | "severity-medium" | "green"; word: string }> = {
  FAIL: { color: "red", word: "failed" }, UNKNOWN: { color: "severity-medium", word: "unknown" }, PASS: { color: "green", word: "passed" },
};

export function NativeLiveRows({ result }: { result: Wire.NativeLiveCheckResult }) {
  const rows = result.rows;
  const failed = rows.filter(row => row.outcome !== "PASS"), passed = rows.filter(row => row.outcome === "PASS");
  const columns: TableProps.ColumnDefinition<Wire.NativeLiveCheckRow>[] = [
    { id: "check", header: "Check", cell: item => NATIVE_CHECK[item.kind] },
    { id: "outcome", header: "Result", cell: item => <StatusIndicator type={item.outcome === "PASS" || !item.expected ? OUTCOME[item.outcome] : "pending"}>{item.outcome}</StatusIndicator> },
    { id: "detail", header: "Detail", cell: item => <WithHashes text={item.detail} /> },
  ];
  return <SpaceBetween size="s">
    <SpaceBetween direction="horizontal" size="xs" alignItems="center">
      <Box variant="strong">{`${passed.length} of ${result.rows.length} passed`}</Box>
      {failed.map(row => <Badge key={row.kind} color={row.expected ? "severity-low" : CHIP[row.outcome].color}>{`${NATIVE_CHECK_SHORT[row.kind]} ${row.expected ? "pending" : CHIP[row.outcome].word}`}</Badge>)}
    </SpaceBetween>
    {result.live && result.cost_pending ? <Alert type="success" header="Cost pending">Live: every row passed against the approved artifacts, except cost: the hourly cost rollup has not priced this use case's usage yet. Run Check it's live again after its first traffic.</Alert>
      : result.live ? <Alert type="success">Live: every row passed against the approved artifacts.</Alert>
      : <Alert type={failed.some(row => row.outcome === "FAIL") ? "error" : "warning"}>Not live: {failed.length} row{failed.length === 1 ? "" : "s"} did not pass. UNKNOWN counts as a failure.</Alert>}
    <Table items={failed} trackBy="kind" variant="embedded" wrapLines ariaLabels={{ tableLabel: "Native Check it's live rows" }} columnDefinitions={columns}
      empty={<Empty>Every check passed.</Empty>} />
    {passed.length > 0 && <ExpandableSection headerText={`Passed checks (${passed.length})`}>
      <Table items={passed} trackBy="kind" variant="embedded" wrapLines ariaLabels={{ tableLabel: "Passed Check it's live rows" }} columnDefinitions={columns} /></ExpandableSection>}
    <ApprovalDigests approval={result.approval} />
    {failed.some(row => !row.expected) && <AgentPanel agent="observability_triage" purpose="Explains the failed rows and what to look at next."
      inputKey={JSON.stringify([result.use_case_ref, result.checked_at, failed.map(row => row.kind)])}
      source={routeSource("/v1/observer/triage", { persona: "health", scope_ref: result.use_case_ref,
        question: `Check it's live failed for ${result.use_case_ref}: ${failed.map(row => `${row.kind} ${row.outcome}: ${row.detail}`).join("; ")}` })} />}
    <Box variant="small">Checked {when(result.checked_at)} by <HashValue value={result.checked_by_ref} friendly={actorLabel(result.checked_by_ref)} />.</Box>
  </SpaceBetween>;
}

// Controls in action: AgentCore policy decisions and Gateway throttles from CloudWatch for one use case.
export function NativeMetrics({ useCaseRef }: { useCaseRef: string }) {
  const read = useQuery({ queryKey: ["native-metrics", useCaseRef], queryFn: () => native.metrics(useCaseRef), refetchInterval: 60_000, enabled: Boolean(useCaseRef) });
  return <NativeRead query={read} what="Requests allowed and denied">{data => data.status === "unavailable"
    ? <Alert type="info" header="Requests allowed and denied unavailable">{data.reason}</Alert>
    : <SpaceBetween size="s"><DetailPanel label={`Requests allowed and denied ${useCaseRef}`} items={[
      { label: "Requests allowed", value: String(data.allow_decisions) }, { label: "Requests denied", value: String(data.deny_decisions) },
      { label: "No determining policy", value: String(data.no_determining_policies) }, { label: "Throttles", value: String(data.throttles) },
    ]} /><BlockedByPolicy read={data} /></SpaceBetween>}</NativeRead>;
}

// Blocked by policy (24 h): the per-policy CloudWatch rows, plus default deny from the span count above.
export function BlockedByPolicy({ read }: { read: Wire.NativeMetricsRead }) {
  if (!read.policy_blocks) return <Alert type="info" header="Blocked by policy unavailable">{read.policy_blocks_reason ?? "No per-policy read."} Unknown, not zero.</Alert>;
  const rows = [...read.policy_blocks.map(row => ({ label: row.label, count: row.count, fault: row.kind === "not_evaluated" })),
    ...(read.no_determining_policies === null ? [] : [{ label: "No policy allows this call (default deny)", count: read.no_determining_policies, fault: false }])];
  return <Table items={rows} trackBy="label" variant="embedded" wrapLines ariaLabels={{ tableLabel: "Blocked by policy (24 h)" }}
    header={<Header variant="h3" description="AWS/Bedrock-AgentCore DenyDecisions, PolicyMismatch and MismatchErrors per policy on the active Gateway and engine. Counts are sums of per-minute datapoints, not requests. A could-not-be-evaluated row is a fault, never a block.">Blocked by policy (24 h)</Header>}
    empty={<Empty>No policy of this use case has a deny or mismatch metric in the last 24 hours.</Empty>}
    columnDefinitions={[{ id: "policy", header: "Policy", cell: item => item.fault ? <StatusIndicator type="warning">{item.label}</StatusIndicator> : item.label },
      { id: "count", header: "Count", cell: item => String(item.count) }]} />;
}
