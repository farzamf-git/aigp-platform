// Observability (Execute persona; route /observability, /observer redirects here): a filter row, then Traces and Logs
// of every use case the reader may see, latest 5 each with Refresh and Show more, and links out to the AWS consoles.
// A ?resource= bookmark (from the Dashboard) also opens that resource's events and evidence below.
import { useState } from "react";
import { useInfiniteQuery, useQuery } from "@tanstack/react-query";
import { useLocation } from "react-router-dom";
import { Alert, Box, FormField, Header, Link, Select, SpaceBetween, Table, Tabs, Toggle } from "@cloudscape-design/components";
import { BoxedPage, BoxSection, Chip, Panel, Summary as BoxSummary } from "./Boxes";
import * as observer from "./observerApi";
import type { PlatformLogEvent } from "./contracts.generated";
import { Empty, ErrorMessage } from "./ui";
import { dollars, recordedTime } from "./operationsModel";
import { Observability } from "./OperationsDashboard";
import { RECENT_PAGE, RecentList } from "./RecentList";

const all = { label: "All", value: "" };
const WINDOWS = [1, 6, 24].map(hours => ({ label: `Last ${hours} hour${hours === 1 ? "" : "s"}`, value: String(hours) }));
const ms = (value: number | null | undefined) => value === null || value === undefined ? "unknown" : `${value} ms`;
// An X-Ray trace ID from a W3C trace ID (32 hex), as the API's trace link builds it; any other value stays as it is.
const xrayId = (trace: string) => /^[0-9a-f]{32}$/i.test(trace) ? `1-${trace.slice(0, 8)}-${trace.slice(8)}` : trace;

// The CloudWatch console base (Region from the API's own links) and the links built on it; none without a Region.
function consoleLinks(links: observer.NativeLink[]) {
  const base = links.find(link => link.kind === "logs-insights")?.url.split("#")[0];
  if (!base) return null;
  return {
    trace: (trace: string) => `${base}#xray:traces/${xrayId(trace)}`,
    // CloudWatch double-encodes the log group name and writes % as $.
    logGroup: (group: string) => `${base}#logsV2:log-groups/log-group/${encodeURIComponent(encodeURIComponent(group)).replaceAll("%", "$")}`,
    more: [...links.filter(link => link.kind !== "metrics"), { kind: "xray-traces", label: "X-Ray trace map", url: `${base}#xray:service-map/map` },
      // shortcut: assumes the console template's /cloudwatch/ path; a custom template without it gets no CloudTrail link.
      ...(base.includes("/cloudwatch/") ? [{ kind: "metrics", label: "CloudTrail events", url: `${base.replace("/cloudwatch/", "/cloudtrail/")}#/events` }] : [])],
  };
}
type Trace = { id: string; at: string; spans: PlatformLogEvent[] };
// Span events grouped by trace, newest trace first; each trace's spans in time order.
function tracesOf(events: PlatformLogEvent[]): Trace[] {
  const byId = new Map<string, PlatformLogEvent[]>();
  events.filter(item => item.source === "span" && item.trace_id).forEach(item => byId.set(item.trace_id!, [...(byId.get(item.trace_id!) ?? []), item]));
  return [...byId].map(([id, spans]) => ({ id, spans: spans.sort((a, b) => a.timestamp.localeCompare(b.timestamp)),
    at: spans.map(span => span.timestamp).sort().at(-1)! })).sort((a, b) => b.at.localeCompare(a.at));
}

// The Observability screen.
export function ObserverPlatform() {
  const [lob, setLob] = useState(""), [useCase, setUseCase] = useState(""), [hours, setHours] = useState("1");
  const [tab, setTab] = useState("traces"), [open, setOpen] = useState(""), [blockedOnly, setBlockedOnly] = useState(false);
  const resource = new URLSearchParams(useLocation().search).get("resource");
  const view = useQuery({ queryKey: ["observer-platform", lob, useCase], queryFn: () => observer.platformView({ lob, useCase }), refetchInterval: 30_000 });
  const logs = useInfiniteQuery({ queryKey: ["platform-logs", hours, useCase, blockedOnly], retry: false, initialPageParam: "",
    queryFn: ({ pageParam }) => observer.platformLogs({ hours: Number(hours), useCase, cursor: pageParam, limit: RECENT_PAGE, blockedOnly }),
    getNextPageParam: page => page.next_cursor ?? undefined });
  const rows = view.data?.rows ?? [];
  const events = [...(logs.data?.pages.flatMap(page => page.events ?? []) ?? [])].sort((a, b) => b.timestamp.localeCompare(a.timestamp));
  const traces = tracesOf(events), lines = blockedOnly ? events : events.filter(item => item.source !== "span");
  const aws = consoleLinks(view.data?.links ?? []);
  const paging = { hasMore: logs.hasNextPage, onMore: () => { void logs.fetchNextPage(); }, loadingMore: logs.isFetchingNextPage,
    onRefresh: () => { void logs.refetch(); }, refreshing: logs.isFetching && !logs.isFetchingNextPage, refreshedAt: logs.dataUpdatedAt };
  const awsLink = (url: string, label: string) => <Link href={url} external>{label}</Link>;
  return <div className="operations-surface"><SpaceBetween size="l">
    <Header variant="h1" description="Traces and logs for the use cases you may see. Latest 5 in each; Refresh and Show more. Prompts and payloads stay in CloudWatch.">Observability</Header>
    <ErrorMessage error={view.error} retry={() => { void view.refetch(); }} />
    <BoxedPage>
    <BoxSummary><SpaceBetween size="m"><SpaceBetween direction="horizontal" size="m">
      <FormField label="Line of business"><Select selectedOption={lob ? { label: lob, value: lob } : all}
        options={[all, ...(view.data?.lobs ?? []).map(value => ({ label: value, value }))]} onChange={({ detail }) => setLob(detail.selectedOption.value ?? "")} /></FormField>
      <FormField label="Use case"><Select selectedOption={useCase ? { label: rows.find(row => row.application_ref === useCase)?.display_name ?? useCase, value: useCase } : all}
        options={[all, ...rows.map(row => ({ label: row.display_name, value: row.application_ref }))]} onChange={({ detail }) => setUseCase(detail.selectedOption.value ?? "")} /></FormField>
      <FormField label="Period"><Select selectedOption={WINDOWS.find(item => item.value === hours) ?? WINDOWS[0]} options={WINDOWS} ariaLabel="Time window"
        onChange={({ detail }) => setHours(detail.selectedOption.value ?? "1")} /></FormField>
    </SpaceBetween>
    {view.data && (aws ? <SpaceBetween direction="horizontal" size="m">{aws.more.map(link => <span key={link.label}>{awsLink(link.url, link.label)}</span>)}</SpaceBetween>
      : <Box variant="small">{view.data.links_reason}</Box>)}
    {view.data?.truncated && <Alert type="info">More use cases match. Narrow the filters to see them.</Alert>}
    {logs.data?.pages.some(page => page.truncated) && <Alert type="info">The window holds more traces than one query reads. Pick a shorter period or one use case.</Alert>}
    </SpaceBetween></BoxSummary>
    <ErrorMessage error={logs.error} retry={() => { void logs.refetch(); }} />
    <Tabs activeTabId={tab} onChange={({ detail }) => setTab(detail.activeTabId)} i18nStrings={{ scrollLeftAriaLabel: "Show previous views", scrollRightAriaLabel: "Show next views" }} tabs={[
      { id: "traces", label: "Traces", content: <BoxSection title="Traces"><Panel title={<h2 className="aigp-panel-heading">Traces</h2>} chip={<Chip tone="info">latest 5</Chip>} summary="Newest first. Click a trace for its spans.">
        <RecentList items={traces} label="traces" {...paging}>{visible => <Table items={[...visible]} trackBy="id" loading={logs.isLoading} loadingText="Querying Logs Insights" wrapLines
          ariaLabels={{ tableLabel: "Traces" }} empty={<Empty>No traces in this period.</Empty>} columnDefinitions={[
            { id: "trace", header: "Trace", cell: item => <Link onFollow={event => { event.preventDefault(); setOpen(open === item.id ? "" : item.id); }} href="#">{item.id}</Link> },
            { id: "time", header: "When", cell: item => recordedTime(item.at) },
            { id: "spans", header: "Spans", cell: item => item.spans.length },
            { id: "duration", header: "Duration", cell: item => ms(Math.max(...item.spans.map(span => span.duration_ms ?? 0)) || null) },
            { id: "result", header: "Result", cell: item => [...new Set(item.spans.map(span => span.status).filter(Boolean))].join(", ") || "none recorded" },
            { id: "aws", header: "Open in AWS", cell: item => aws ? awsLink(aws.trace(item.id), "X-Ray trace") : "No Region set" },
          ]} />}</RecentList>
        {traces.filter(item => item.id === open).map(item => <Table key={item.id} items={item.spans} wrapLines header={<Header variant="h3">Spans of {item.id}</Header>}
          trackBy={span => `${span.timestamp}:${span.span_id ?? span.name ?? ""}`} ariaLabels={{ tableLabel: `Spans of ${item.id}` }} columnDefinitions={[
            { id: "span", header: "Span", cell: span => <>{span.name ?? "unnamed"}<small className="operations-subtext">{span.span_id ?? "no span ID"}</small></> },
            { id: "parent", header: "Parent span", cell: () => "Not in this read" },
            { id: "duration", header: "Duration", cell: span => ms(span.duration_ms) },
            { id: "payload", header: "Payload", cell: span => [span.status, span.outcome, span.cost_usd === null ? null : dollars(span.cost_usd)].filter(Boolean).join(" · ") || "none recorded" },
            { id: "time", header: "Started", cell: span => recordedTime(span.timestamp) },
          ]} />)}
      </Panel></BoxSection> },
      { id: "logs", label: "Logs", content: <BoxSection title="Logs"><Panel title={<h2 className="aigp-panel-heading">Logs</h2>} chip={<Chip tone="info">latest 5</Chip>} summary="Newest first: Gateway, Runtime, interceptor and invocation lines from CloudWatch Logs.">
        <Toggle checked={blockedOnly} onChange={({ detail }) => setBlockedOnly(detail.checked)}>Blocked only (model access, guardrail, tool; pick a use case to see the caller)</Toggle>
        <RecentList items={lines} label="log lines" {...paging}>{visible => <Table items={[...visible]} loading={logs.isLoading} loadingText="Querying Logs Insights" wrapLines
          trackBy={item => `${item.timestamp}:${item.log_group}:${item.request_id ?? item.name ?? ""}`} ariaLabels={{ tableLabel: "Log lines" }}
          empty={<Empty>No log lines in this period.</Empty>} columnDefinitions={[
            { id: "time", header: "Time", cell: item => recordedTime(item.timestamp) },
            { id: "source", header: "Source", cell: item => item.source },
            { id: "message", header: "Message", cell: item => [item.name ?? "unnamed", item.status, item.outcome].filter(Boolean).join(" · ") },
            ...(blockedOnly ? [{ id: "caller", header: "Caller", cell: (item: PlatformLogEvent) => item.caller ?? "Pick a use case" }] : []),
            { id: "trace", header: "Trace", cell: item => item.trace_id ?? "none" },
            { id: "aws", header: "Open in AWS", cell: item => aws ? awsLink(aws.logGroup(item.log_group), "Log group") : "No Region set" },
          ]} />}</RecentList>
      </Panel></BoxSection> },
    ]} />
    {resource && <BoxSection title="Resource" note="the resource the Dashboard opened"><Panel title={<h2 className="aigp-panel-heading">Resource events and evidence</h2>} chip={<Chip tone="info">one resource</Chip>}
      summary="Persisted events, bounded trace spans, redacted logs and evidence for one authorized resource."><Observability embedded /></Panel></BoxSection>}
    </BoxedPage>
  </SpaceBetween></div>;
}
