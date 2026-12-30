// Dashboard Overview and Blocked requests (owner-approved redesign, 30 Dec): one card per section with one figure, one
// small chart and its freshness, and the Blocked requests section. Reads only the routes the Dashboard already reads
// (native onboarding, daily activity, cost estimate, native metrics); a figure it has not read says so, never a guess.
import type { ReactNode } from "react";
import { useInfiniteQuery, useQueries, useQuery } from "@tanstack/react-query";
import { BarChart, Box, Button, Container, Header, LineChart, SpaceBetween, Table } from "@cloudscape-design/components";
import type * as Wire from "./contracts.generated";
import * as execute from "./executeApi";
import * as native from "./nativeApi";
import * as observer from "./observerApi";
import { RECENT_PAGE, RecentList } from "./RecentList";
import { dollars, recordedTime } from "./operationsModel";
import { policyLabel } from "./NativeViews";
import { chartStrings, colors } from "./DashboardCharts";
import { Kpi, KpiStrip, Panel, Chip } from "./Boxes";
import { Empty } from "./ui";

type Choice = { id: string; label: string; description: string };
type Bar = { label: string; count: number };
// What OperationsDashboard has already read for the Health, Models and Inventory cards; undefined = not read.
export type OverviewFacts = { attention?: number; healthCounts: [string, number][]; bindings?: Bar[]; groups?: Bar[] };
// A figure: a number, still loading, not readable (Unknown), or not read on this page (Open to load).
type Figure = number | "loading" | "unknown" | "open";
const figureText = (value: Figure, money = false) => typeof value !== "number" ? { loading: "Loading", unknown: "Unknown", open: "Open to load" }[value]
  : money ? dollars(value) : value.toLocaleString("en-US");
const available = <T,>(read?: execute.Read<T>) => read?.status === "available" ? read.data : undefined;

// The native use cases in the Dashboard's scope, and their daily activity, cost estimate and 24 h policy metrics.
export function useNativeFigures(inScope: (useCaseRef: string) => boolean) {
  const plans = useQuery({ queryKey: ["native-onboarding"], queryFn: native.onboardingPlans, refetchInterval: 30_000 });
  const refs = (available(plans.data) ?? []).map(plan => plan.approval.use_case_ref).filter(inScope);
  const activity = useQueries({ queries: refs.map(ref => ({ queryKey: ["execute-activity-daily", ref], queryFn: () => execute.activityDaily(ref) })) });
  const cost = useQueries({ queries: refs.map(ref => ({ queryKey: ["execute-cost-estimate", ref], queryFn: () => execute.costEstimate(ref) })) });
  const metrics = useQueries({ queries: refs.map(ref => ({ queryKey: ["native-metrics", ref], queryFn: () => native.metrics(ref), refetchInterval: 60_000 })) });
  const days = activity.map(read => [...(available(read.data)?.days ?? [])].sort((a, b) => a.day.localeCompare(b.day)));
  const metric = metrics.map(read => { const data = available(read.data); return data?.status === "available" ? data : undefined; });
  // One total over the use cases: loading while any read is pending, Unknown when any use case has no reading.
  const total = (reads: { isPending: boolean }[], values: (number | null | undefined)[]): Figure =>
    plans.isPending || reads.some(read => read.isPending) ? "loading" : !refs.length || values.some(value => value == null) ? "unknown"
      : values.reduce<number>((sum, value) => sum + (value ?? 0), 0);
  const sum = (values?: Record<string, number> | null) => values ? Object.values(values).reduce((a, b) => a + b, 0) : null;
  const latest = days.map(list => list.at(-1));
  const yesterday = cost.map(read => available(read.data)?.periods.find(period => period.period === "yesterday"));
  const mtd = cost.map(read => available(read.data)?.periods.find(period => period.period === "mtd"));
  const usd = (period?: Wire.CostEstimatePeriod) => period?.status === "estimated" && period.total_usd !== null ? Number(period.total_usd) : null;
  return { refs, days, metric,
    requestsYesterday: total(activity, latest.map(day => day?.requests)),
    guardrailYesterday: total(activity, latest.map(day => sum(day?.guardrail_blocks))),
    costYesterday: total(cost, yesterday.map(usd)), costMtd: total(cost, mtd.map(usd)), costByUseCase: yesterday.map(usd),
    blocked24h: total(metrics, metric.map(item => item?.deny_decisions)),
    kinds: blockedKinds(refs, metric, latest), latestDay: latest.map(day => day?.day).filter(Boolean).sort().at(-1) };
}
type NativeFigures = ReturnType<typeof useNativeFigures>;

// Blocked requests by kind and use case. Policy rows are read generically: a new kind the API returns (for example
// "tool", phase 2) shows as its own row without a UI change. A use case without a reading stays Unknown, never 0.
export function blockedKinds(refs: string[], metric: (Wire.NativeMetricsRead | undefined)[], latest: (Wire.ActivityDay | undefined)[]) {
  const rows = new Map<string, { kind: string; freshness: string; counts: (number | null)[] }>();
  const add = (kind: string, freshness: string, index: number, count: number | null) => {
    const row = rows.get(kind) ?? { kind, freshness, counts: refs.map(() => null) };
    row.counts[index] = count === null ? row.counts[index] : (row.counts[index] ?? 0) + count; rows.set(kind, row);
  };
  refs.forEach((_, index) => {
    const read = metric[index];
    for (const block of read?.policy_blocks ?? []) {
      if (block.kind === "not_evaluated") continue;  // a fault, never a block
      const kind: string = block.kind;  // wider than today's enum: a kind added later (phase 2 "tool") shows by its name
      const label = kind === "blocked" ? policyLabel(block.label) : `${kind[0].toUpperCase()}${kind.slice(1)}`;
      add(label.toLowerCase().includes("guardrail") ? "Guardrail" : label, "24 h · live", index, block.count);
    }
    if (read) add("Model access (default deny)", "24 h · live", index, read.no_determining_policies);
    const refusals = latest[index]?.request_refusals;
    if (refusals) add("Request size (413)", "daily", index, Object.values(refusals).reduce((a, b) => a + b, 0));
  });
  return [...rows.values()];
}

function MiniBars({ label, bars, horizontal = false }: { label: string; bars: Bar[]; horizontal?: boolean }) {
  return bars.length ? <BarChart ariaLabel={label} hideFilter hideLegend horizontalBars={horizontal} height={horizontal ? 24 * bars.length + 20 : 110}
    xScaleType="categorical" i18nStrings={chartStrings} xDomain={bars.map(bar => bar.label)}
    series={[{ type: "bar", title: label, color: colors[0], data: bars.map(bar => ({ x: bar.label, y: bar.count })) }]} />
    : <Box color="text-body-secondary">No reading yet.</Box>;
}
function Legend({ refs }: { refs: string[] }) {
  return <div className="dashboard-legend">{refs.map((ref, index) => <span key={ref}><span className="dashboard-dot" style={{ background: colors[index % colors.length] }} />{ref}</span>)}</div>;
}
// Blocked by kind as grouped columns, one colour per use case (the legend names them).
function KindChart({ figures, height = 140 }: { figures: NativeFigures; height?: number }) {
  return figures.kinds.length ? <><BarChart ariaLabel="Blocked by kind" hideFilter hideLegend height={height} xScaleType="categorical" i18nStrings={chartStrings}
    xDomain={figures.kinds.map(row => row.kind)} series={figures.refs.map((ref, index) => ({ type: "bar" as const, title: ref, color: colors[index % colors.length],
      data: figures.kinds.flatMap(row => row.counts[index] === null ? [] : [{ x: row.kind, y: row.counts[index]! }]) }))} />
    <Legend refs={figures.refs} /></> : <Box color="text-body-secondary">No blocked-request reading yet.</Box>;
}

function SectionCard({ choice, freshness, figure, caption, onOpen, children, wide }: {
  choice: Choice; freshness: string; figure: ReactNode; caption: string; onOpen: () => void; children?: ReactNode; wide?: boolean;
}) {
  return <div className={`dashboard-card${wide ? " wide" : ""}`}><Container fitHeight header={<Header variant="h2"
    actions={<SpaceBetween direction="horizontal" size="xs" alignItems="center"><Chip tone="info">{freshness}</Chip>
      <Button variant="icon" iconName="angle-right" ariaLabel={`Open ${choice.label}`} onClick={onOpen} /></SpaceBetween>}>{choice.label}</Header>}>
    <div className="dashboard-card-figure"><strong>{figure}</strong> <span>{caption}</span></div>
    {children}
  </Container></div>;
}

// The Overview: the four headline figures, then one card per section the reader may open.
export function DashboardOverview({ choices, facts, figures, onOpen }: { choices: Choice[]; facts: OverviewFacts; figures: NativeFigures; onOpen: (id: string) => void }) {
  const card = (id: string) => choices.find(choice => choice.id === id);
  const usage = figures.refs.map((ref, index) => ({ type: "line" as const, title: ref, color: colors[index % colors.length],
    data: figures.days[index].flatMap(day => day.requests === null ? [] : [{ x: day.day, y: day.requests }]) }));
  const guardrail = figures.days.flatMap(list => list).reduce((map, day) => map.set(day.day, (map.get(day.day) ?? 0)
    + Object.values(day.guardrail_blocks ?? {}).reduce((a, b) => a + b, 0)), new Map<string, number>());
  const cards: [string, ReactNode][] = [
    ["health", <SectionCard key="health" choice={card("health")!} freshness="snapshot" onOpen={() => onOpen("health")}
      figure={figureText(facts.attention ?? "loading")} caption="deployments need attention">
      <MiniBars label="Component health" horizontal bars={facts.healthCounts.map(([status, count]) => ({ label: status.replaceAll("_", " "), count }))} /></SectionCard>],
    ["usecases", <SectionCard key="usecases" wide choice={card("usecases")!} freshness="daily" onOpen={() => onOpen("usecases")}
      figure={figureText(figures.requestsYesterday)} caption={`requests yesterday${figures.latestDay ? ` (${figures.latestDay})` : ""}`}>
      {usage.some(item => item.data.length) ? <><LineChart ariaLabel="Requests per day" hideFilter hideLegend height={110} xScaleType="categorical"
        i18nStrings={chartStrings} series={usage} /><Legend refs={figures.refs} /></> : <Box color="text-body-secondary">No daily reading yet.</Box>}</SectionCard>],
    ["finops", <SectionCard key="finops" choice={card("finops")!} freshness="daily · list price" onOpen={() => onOpen("finops")}
      figure={figureText(figures.costYesterday, true)} caption="estimated yesterday, list price">
      <MiniBars label="Estimated cost yesterday (USD)" bars={figures.refs.flatMap((ref, index) => figures.costByUseCase[index] == null ? [] : [{ label: ref, count: figures.costByUseCase[index]! }])} /></SectionCard>],
    ["blocked", <SectionCard key="blocked" wide choice={card("blocked")!} freshness="24 h · live" onOpen={() => onOpen("blocked")}
      figure={figureText(figures.blocked24h)} caption="requests denied in the last 24 h"><KindChart figures={figures} /></SectionCard>],
    ["controls", <SectionCard key="controls" choice={card("controls")!} freshness="daily" onOpen={() => onOpen("controls")}
      figure={figureText(figures.guardrailYesterday)} caption="guardrail blocks yesterday">
      <MiniBars label="Guardrail blocks per day" bars={[...guardrail].sort(([a], [b]) => a.localeCompare(b)).map(([label, count]) => ({ label, count }))} /></SectionCard>],
    ["models", <SectionCard key="models" choice={card("models")!} freshness="snapshot" onOpen={() => onOpen("models")}
      figure={figureText(facts.bindings ? facts.bindings.reduce((a, b) => a + b.count, 0) : "open")} caption="model bindings">
      {facts.bindings && <MiniBars label="Model bindings per use case" horizontal bars={facts.bindings} />}</SectionCard>],
    ["fleet", <SectionCard key="fleet" choice={card("fleet")!} freshness="snapshot" onOpen={() => onOpen("fleet")}
      figure={figureText(facts.groups ? facts.groups.reduce((a, b) => a + b.count, 0) : "open")} caption="instances">
      {facts.groups && <MiniBars label="Instances per group" horizontal bars={facts.groups} />}</SectionCard>],
    ["activities", <SectionCard key="activities" wide choice={card("activities")!} freshness="latest 5" onOpen={() => onOpen("activities")}
      figure={figureText("open")} caption="recent work and waiting handoffs" />],
  ];
  return <SpaceBetween size="l">
    <KpiStrip label="Overview headline figures">
      <Kpi label="Deployments needing attention" value={figureText(facts.attention ?? "loading")} tone={facts.attention ? "warn" : facts.attention === 0 ? "ok" : undefined} />
      <Kpi label="Requests yesterday" value={figureText(figures.requestsYesterday)} />
      <Kpi label="Estimated cost yesterday" value={figureText(figures.costYesterday, true)} />
      <Kpi label="Blocked requests (24 h)" value={figureText(figures.blocked24h)} tone={typeof figures.blocked24h === "number" && figures.blocked24h ? "warn" : undefined} />
    </KpiStrip>
    <div className="dashboard-cards">{cards.filter(([id]) => card(id)).map(([, node]) => node)}</div>
  </SpaceBetween>;
}

// The Cost section's headline figures; the section's boxes follow.
export function CostHeadline({ figures }: { figures: NativeFigures }) {
  return <KpiStrip label="Cost headline figures">
    <Kpi label="Estimated cost yesterday" value={figureText(figures.costYesterday, true)} />
    <Kpi label="Month to date, estimated" value={figureText(figures.costMtd, true)} />
  </KpiStrip>;
}

// The kind of one blocked log row: its outcome, and for a policy block the policy's kind (guardrail, max_tokens, tool).
export function blockedRowKind(event: Wire.PlatformLogEvent) {
  const policy = event.name?.includes(": ") ? event.name.slice(event.name.indexOf(": ") + 2) : null;
  const kind = event.outcome === "default_deny" ? "Model access (default deny)" : event.outcome === "refused" ? "Refused"
    : event.source === "tool" || policy?.toLowerCase().includes("tool") ? "Tool"
    : policy?.toLowerCase().includes("guardrail") ? "Guardrail" : policy?.includes("max_tokens") ? "max_tokens cap" : "Policy block";
  return { kind, policy: policy ?? event.name ?? "Not named" };
}

// Recent blocked requests: the Observability log read with blocked_only, newest first, latest 5 with Refresh and Show
// more. The caller comes back only when exactly one use case is in scope.
export function RecentBlockedRequests({ useCase }: { useCase?: string }) {
  const logs = useInfiniteQuery({ queryKey: ["platform-logs", "24", useCase ?? "", true], retry: false, initialPageParam: "",
    queryFn: ({ pageParam }) => observer.platformLogs({ hours: 24, useCase, cursor: pageParam, limit: RECENT_PAGE, blockedOnly: true }),
    getNextPageParam: page => page.next_cursor ?? undefined });
  const events = [...(logs.data?.pages.flatMap(page => page.events ?? []) ?? [])].sort((a, b) => b.timestamp.localeCompare(a.timestamp));
  return <Panel open title="Recent blocked requests" chip={<Chip tone="info">latest 5 · live</Chip>} summary="The Gateway's blocked, default deny and refused outcomes, newest first.">
    <RecentList items={events} label="blocked requests" hasMore={logs.hasNextPage} onMore={() => { void logs.fetchNextPage(); }} loadingMore={logs.isFetchingNextPage}
      onRefresh={() => { void logs.refetch(); }} refreshing={logs.isFetching && !logs.isFetchingNextPage} refreshedAt={logs.dataUpdatedAt}>{visible =>
      <Table items={[...visible]} loading={logs.isLoading} loadingText="Querying Logs Insights" variant="embedded" wrapLines ariaLabels={{ tableLabel: "Recent blocked requests" }}
        trackBy={item => `${item.timestamp}:${item.log_group}:${item.request_id ?? item.name ?? ""}`}
        empty={<Empty>{logs.error ? `The blocked-request read failed: ${logs.error instanceof Error ? logs.error.message : "unknown error"}` : "No blocked request in the last 24 hours."}</Empty>}
        columnDefinitions={[
          { id: "time", header: "Time", cell: item => recordedTime(item.timestamp) },
          { id: "use", header: "Use case", cell: () => useCase ?? "Pick a use case" },
          { id: "kind", header: "Kind", cell: item => blockedRowKind(item).kind },
          { id: "policy", header: "Policy", cell: item => blockedRowKind(item).policy },
          { id: "caller", header: "Caller", cell: item => item.caller ?? "Pick a use case" },
        ]} />}</RecentList>
  </Panel>;
}

// The Blocked requests section: totals, blocked by kind and use case, and the recent blocked requests.
export function BlockedRequests({ figures, useCase }: { figures: NativeFigures; useCase?: string }) {
  const totals = figures.kinds.map(row => ({ kind: row.kind, total: row.counts.some(count => count === null) ? null : row.counts.reduce<number>((a, b) => a + (b ?? 0), 0) }));
  return <SpaceBetween size="l">
    <KpiStrip label="Blocked requests headline figures">
      <Kpi label="Blocked (24 h)" value={figureText(figures.blocked24h)} />
      {totals.slice(0, 3).map(row => <Kpi key={row.kind} label={row.kind} value={row.total === null ? "Unknown" : row.total.toLocaleString("en-US")} />)}
    </KpiStrip>
    <div className="dashboard-section-grid">
      <Panel open title="Blocked by kind" chip={<Chip tone="info">24 h · live</Chip>} summary="Requests the Gateway refused, by kind and use case.">
        <SpaceBetween size="m"><KindChart figures={figures} height={200} />
          <Table items={figures.kinds} trackBy="kind" variant="embedded" wrapLines ariaLabels={{ tableLabel: "Blocked by kind" }}
            empty={<Empty>{figures.refs.length ? "No blocked-request reading yet. No reading is Unknown, not zero." : "No use case runs on native enforcement in this scope."}</Empty>}
            columnDefinitions={[{ id: "kind", header: "Kind", cell: row => row.kind },
              ...figures.refs.map((ref, index) => ({ id: ref, header: <span><span className="dashboard-dot" style={{ background: colors[index % colors.length] }} />{ref}</span>,
                cell: (row: (typeof figures.kinds)[number]) => row.counts[index] === null ? "Unknown" : String(row.counts[index]) })),
              { id: "freshness", header: "Freshness", cell: row => row.freshness }]} />
          <Box variant="small" color="text-body-secondary">Guardrail and max_tokens cap: AgentCore DenyDecisions per policy (sums of per-minute datapoints, not requests).
            Model access: no policy allows the call (default deny). Request size: 413 refusals by the Gateway size check on the latest daily rollup{figures.latestDay ? ` (${figures.latestDay})` : ""}.</Box>
        </SpaceBetween></Panel>
      <RecentBlockedRequests useCase={useCase} />
    </div>
  </SpaceBetween>;
}
