// Dashboard charts over enterprise insights (overview, FinOps and runtime modes) and the daily activity of the native
// use cases from the daily rollup, with the dataviz palette.
import { useMemo, useState } from "react";
import { useQueries, useQuery } from "@tanstack/react-query";
import { Alert, Badge, BarChart, Box, Container, ExpandableSection, FormField, Header, Select, SpaceBetween, Table, Tabs } from "@cloudscape-design/components";
import type * as Wire from "./contracts.generated";
import type { EnterpriseInsights, OperationsDashboard } from "./contracts.generated";
import * as execute from "./executeApi";
import * as native from "./nativeApi";
import { Empty, Ref, useNow } from "./ui";
import { financialClass, financialClassDescription } from "./enterpriseInsightsModel";
import { consumerHealthView, dailyCostCharts, type ChartExclusion } from "./dashboardChartsModel";
import "./DashboardCharts.css";

// dataviz categorical slots 1 to 8 in fixed order (validated light; plane colours stay navigation cues, not data).
// Slots 3 to 5 sit below 3:1 on white, so every chart keeps its table view.
// shortcut: a 9th series reuses slot 1; fold extras into "Other" if a chart ever carries more than 8.
export const colors = ["#539fe5", "#eb6834", "#1baf7a", "#eda100", "#e87ba4", "#69c46d", "#b48bf7", "#e34948"];
const time = (value: string) => new Date(value).toISOString().replace("T", " ").replace(".000Z", " UTC");
export const chartStrings = {
  filterLabel: "Visible series", filterPlaceholder: "Select a series", filterSelectedAriaLabel: "selected",
  legendAriaLabel: "Measured series", detailPopoverDismissAriaLabel: "Close chart details",
  chartAriaRoleDescription: "interactive chart", xAxisAriaRoleDescription: "time axis", yAxisAriaRoleDescription: "value axis",
};
function Exclusions({ items }: { items: ChartExclusion[] }) {
  return items.length ? <ExpandableSection headerText={`Evidence outside this chart (${items.length})`}>
    <div className="dashboard-chart-table dashboard-chart-table-excluded">
    <Table items={items} wrapLines ariaLabels={{ tableLabel: "Excluded chart evidence" }} columnDefinitions={[
      { id: "reference", header: "Evidence", minWidth: 250, width: 250, cell: item => <Ref value={item.reference} /> },
      { id: "reason", header: "Why it is not plotted", minWidth: 420, cell: item => item.reason },
    ]} />
    </div>
  </ExpandableSection> : null;
}
function EmptyChart({ children }: { children: string }) {
  return <Box padding="l" color="text-body-secondary">{children}</Box>;
}
function CostTrend({ insights, now, labels, loading }: { insights: EnterpriseInsights[]; now: number; labels: Record<string, string>; loading: boolean }) {
  const model = useMemo(() => dailyCostCharts(insights, now, labels), [insights, now, labels]);
  const [selectedKey, setSelectedKey] = useState("");
  const selected = model.groups.find(group => group.key === selectedKey) ?? model.groups[0];
  const dates = [...new Set(selected?.series.flatMap(series => series.points.map(point => point.day)) ?? [])].sort();
  const rows = selected?.series.flatMap(series => series.points.map(point => ({ ...point, workspace: series.label }))) ?? [];
  const historicalCount = rows.reduce((count, row) => count + row.evidence.filter(item => item.freshness === "historical").length, 0);
  const costLabel = (group: NonNullable<typeof selected>) => `${financialClass(group.kind)} · ${group.currency}`
    + (group.billingClass ? ` · ${group.billingClass}` : "") + (group.evidenceClass ? ` · ${group.evidenceClass}` : "");
  const series = selected?.series.map((item, index) => ({
    title: item.label, type: "bar" as const, color: colors[index % colors.length],
    data: item.points.filter(point => point.plotAmount !== null).map(point => ({ x: point.day, y: point.plotAmount! })),
    valueFormatter: (_value: number, day: string) => {
      const point = item.points.find(point => point.day === day);
      return `${point?.exactAmount ?? "No amount observed"} ${selected.currency}`
        + (point?.evidence.some(row => row.freshness === "historical") ? " · includes historical observations" : "");
    },
  })).filter(item => item.data.length) ?? [];
  // No ledger rows: the Estimated cost table (v2 daily rollup) is the cost reading, so this box stays away.
  if (!loading && !rows.length) return null;
  return <Container header={<Header variant="h2" description="Cost per UTC day from the cost ledger. Usage, reservations and settled bills are shown apart; a missing day is not zero.">Cost over days</Header>}>
    <SpaceBetween size="m">
      {selected && <Alert type="info">{financialClassDescription(selected.kind)}</Alert>}
      {insights.some(item => item.finops.truncated) && <Alert type="info">At least one cost query is bounded. This chart shows returned events; it is not a complete daily invoice or account total.</Alert>}
      {!!historicalCount && <Alert type="info"><Badge color="grey">Historical</Badge>{" "}{historicalCount} retained observations have expired or stale freshness. Their original amounts remain recorded history; they do not establish current spend, budget, health or admission.</Alert>}
      <FormField label="Cost class and currency"><Select ariaLabel="Chart cost class and currency"
        selectedOption={selected ? { value: selected.key, label: costLabel(selected) } : null}
        options={model.groups.map(group => ({ value: group.key, label: costLabel(group) }))}
        onChange={({ detail }) => setSelectedKey(detail.selectedOption.value!)} disabled={!model.groups.length}
        placeholder="No additive daily cost evidence" /></FormField>
      <BarChart<string> ariaLabel="Cost over days" ariaDescription="Separate use-case amounts for the selected accounting class and currency; exact values and provenance appear in the table."
        series={series} xDomain={dates} xScaleType="categorical" xTitle="UTC day" yTitle={selected?.currency ?? "Recorded amount"}
        height={260} hideFilter statusType={loading ? "loading" : "finished"} loadingText="Loading authorized cost observations"
        i18nStrings={chartStrings} yTickFormatter={value => value.toLocaleString("en", { maximumSignificantDigits: 6 })}
        empty={<EmptyChart>{rows.length
          ? "Exact daily amounts are available in the table. Their precision exceeds the chart number representation, so they are not rounded into plotted costs."
          : "No daily cost readings yet: no FinOps ledger with dated, attributed usage is connected. Ask the platform team to connect one. No reading does not mean zero cost."}</EmptyChart>}
        noMatch={<EmptyChart>No daily observations match the chart selection.</EmptyChart>} />
      {!!rows.length && <ExpandableSection headerText="Exact daily amounts and source observations">
        <div className="dashboard-chart-table dashboard-chart-table-cost">
        <Table items={rows} wrapLines ariaLabels={{ tableLabel: "Exact daily cost observations" }} columnDefinitions={[
          { id: "workspace", header: "Use case / environment", minWidth: 170, width: 170, cell: item => item.workspace },
          { id: "day", header: "UTC day", minWidth: 130, width: 130, cell: item => item.day },
          { id: "amount", header: "Exact recorded amount", minWidth: 180, width: 180, cell: item => <>{item.exactAmount} {selected?.currency}{item.plotAmount === null && <small className="dashboard-chart-note">Table only: exceeds accurate chart number precision</small>}</> },
          { id: "coverage", header: "Coverage", minWidth: 130, width: 130, cell: item => item.coverage.join(", ") },
          { id: "source", header: "Source / event observations and freshness", minWidth: 360, cell: item => <>{item.sources.map(source => <Ref key={source} value={source} />)}
            {item.observations.map(ref => <Ref key={ref} value={ref} />)}
            <Badge color={item.evidence.some(row => row.freshness === "historical") ? "grey" : "blue"}>
              {item.evidence.some(row => row.freshness === "historical") ? "Historical" : "Current freshness"}</Badge>
          </> },
        ]} />
        </div>
      </ExpandableSection>}
      {!!rows.length && <ExpandableSection headerText="Observation freshness and provenance">
        <div className="dashboard-chart-table dashboard-chart-table-runtime">
          <Table items={rows.flatMap(row => row.evidence.map(evidence => ({ ...evidence, workspace: row.workspace, day: row.day })))}
            wrapLines ariaLabels={{ tableLabel: "Cost observation freshness" }} columnDefinitions={[
              { id: "workspace", header: "Use case / UTC day", minWidth: 200, cell: row => <>{row.workspace}<small className="dashboard-chart-note">{row.day}</small></> },
              { id: "freshness", header: "Freshness / source status", minWidth: 160, cell: row => <><Badge color={row.freshness === "historical" ? "grey" : "blue"}>{row.freshness === "historical" ? "Historical" : "Current freshness"}</Badge><small className="dashboard-chart-note">{row.status}</small></> },
              { id: "dates", header: "Observed / valid until (UTC)", minWidth: 280, cell: row => <>{time(row.observedAt)}<small className="dashboard-chart-note">{time(row.expiresAt)}</small></> },
              { id: "class", header: "Billing / evidence class", minWidth: 220, cell: row => <>{row.billingClass ?? "Not recorded"}<small className="dashboard-chart-note">{row.evidenceClass ?? "Not recorded"}</small></> },
              { id: "source", header: "Source / observation", minWidth: 320, cell: row => <><Ref value={row.source} /><Ref value={row.reference} /></> },
            ]} />
        </div>
      </ExpandableSection>}
      <Exclusions items={model.excluded} />
    </SpaceBetween>
  </Container>;
}
const activityTabs = {
  invocations: { label: "Invocations", unit: "Count per UTC day", description: "InvokeAgentRuntime calls the Runtime recorded in CloudWatch (AWS/Bedrock-AgentCore Invocations)." },
  errors: { label: "Errors", unit: "Count per UTC day", description: "Errors the Runtime recorded in CloudWatch (AWS/Bedrock-AgentCore Errors)." },
  latency: { label: "Latency", unit: "Milliseconds", description: "Runtime latency p50 and p90 for the UTC day (AWS/Bedrock-AgentCore Latency). The average is in the table." },
  requests: { label: "Requests", unit: "Count per UTC day", description: "AgentCore.Runtime.Invoke spans of the Runtime in aws/spans (CloudWatch Transaction Search)." },
} as const;
type ActivityTab = keyof typeof activityTabs;
type ActivityRow = Wire.ActivityDay & { useCaseRef: string };
const shown = (value: number | string | null | undefined) => value === null || value === undefined ? "Unknown" : String(value);
const millis = (value: string | null | undefined) => value === null || value === undefined ? "Unknown" : Number(value).toFixed(0);

// Daily activity of each use case from the 02:00 UTC rollup (one point per UTC day, no live reads); a day with no
// record or no datapoint is Unknown and is not plotted, never 0.
export function DailyActivity({ useCaseRefs }: { useCaseRefs: string[] }) {
  const reads = useQueries({ queries: useCaseRefs.map(ref => ({ queryKey: ["execute-activity-daily", ref], queryFn: () => execute.activityDaily(ref) })) });
  const [tab, setTab] = useState<ActivityTab>("invocations");
  const loaded = reads.flatMap((read, index) => read.data?.status === "available" ? [{ useCaseRef: useCaseRefs[index], data: read.data.data }] : []);
  const failed = reads.flatMap((read, index) => read.error ? [`${useCaseRefs[index]}: ${String(read.error)}`]
    : read.data?.status === "unavailable" ? [`${useCaseRefs[index]}: ${read.data.reason}`] : []);
  const rows: ActivityRow[] = loaded.flatMap(item => item.data.days.map(day => ({ ...day, useCaseRef: item.useCaseRef })));
  const domain = [...new Set(rows.map(row => row.day))].sort();
  const labels = loaded.map(item => item.data.label).filter((label): label is string => !!label).sort();
  const points = (ref: string, pick: (row: ActivityRow) => number | string | null | undefined) => rows
    .filter(row => row.useCaseRef === ref && pick(row) !== null && pick(row) !== undefined).map(row => ({ x: row.day, y: Number(pick(row)) }));
  const series = (tab === "latency"
    ? loaded.flatMap((item, index) => [
      { type: "bar" as const, title: `${item.useCaseRef} · p50`, color: colors[(2 * index) % colors.length], data: points(item.useCaseRef, row => row.latency_p50_ms) },
      { type: "bar" as const, title: `${item.useCaseRef} · p90`, color: colors[(2 * index + 1) % colors.length], data: points(item.useCaseRef, row => row.latency_p90_ms) }])
    : loaded.map((item, index) => ({ type: "bar" as const, title: item.useCaseRef, color: colors[index % colors.length], data: points(item.useCaseRef, row => row[tab]) })))
    .filter(item => item.data.length);
  const info = activityTabs[tab];
  return <Container header={<Header variant="h2" description={`${info.description} ${labels.at(-1) ?? "No daily rollup record yet."}`}>{info.label} per day</Header>}>
    <SpaceBetween size="m">
      <Tabs activeTabId={tab} onChange={({ detail }) => setTab(detail.activeTabId as ActivityTab)}
        tabs={Object.entries(activityTabs).map(([id, value]) => ({ id, label: value.label }))}
        i18nStrings={{ scrollLeftAriaLabel: "Show previous activity metrics", scrollRightAriaLabel: "Show next activity metrics" }} />
      {!!failed.length && <Alert type="warning">Daily activity could not be read for: {failed.join("; ")}</Alert>}
      <BarChart<string> ariaLabel={`${info.label} per day`} series={series} xDomain={domain} xScaleType="categorical"
        xTitle="UTC day" yTitle={info.unit} height={260} hideFilter i18nStrings={chartStrings}
        statusType={reads.some(read => read.isLoading) ? "loading" : "finished"} loadingText="Loading the daily rollup"
        empty={<EmptyChart>{useCaseRefs.length ? "No recorded day has a reading for this metric. A day without a rollup record or without a datapoint is Unknown, not zero." : "No use case runs on native enforcement."}</EmptyChart>}
        noMatch={<EmptyChart>No recorded days match this selection.</EmptyChart>} />
      <ExpandableSection headerText={`Daily values (${rows.length})`}>
        <div className="dashboard-chart-table dashboard-chart-table-runtime"><Table items={rows} wrapLines ariaLabels={{ tableLabel: "Daily activity" }} columnDefinitions={[
          { id: "use", header: "Use case", minWidth: 180, cell: row => row.useCaseRef },
          { id: "day", header: "UTC day", minWidth: 120, cell: row => row.day },
          { id: "invocations", header: "Invocations", cell: row => shown(row.invocations) },
          { id: "errors", header: "Errors", cell: row => shown(row.errors) },
          { id: "latency", header: "Latency p50 / p90 / avg (ms)", minWidth: 200, cell: row => [row.latency_p50_ms, row.latency_p90_ms, row.latency_avg_ms].map(millis).join(" / ") },
          { id: "requests", header: "Requests", cell: row => shown(row.requests) },
        ]} empty={<Empty>No daily rollup record yet.</Empty>} /></div>
      </ExpandableSection>
    </SpaceBetween>
  </Container>;
}

function ConsumerHealth({ insights, now, labels }: { insights: EnterpriseInsights[]; now: number; labels: Record<string, string> }) {
  const model = useMemo(() => consumerHealthView(insights, now, labels), [insights, now, labels]);
  return <Container header={<Header variant="h2" counter={`(${model.current.length} current)`}
    description="Latest readings for each resource and release. Stale, test and canary readings are shown apart; ready or registered does not mean healthy.">Application health</Header>}>
    <SpaceBetween size="m">
      <Box><Badge color="green">{model.healthy} healthy observations</Badge>{" "}<Badge color={model.attention ? "red" : "grey"}>{model.attention} need attention</Badge></Box>
      <div className="dashboard-chart-table dashboard-chart-table-runtime"><Table items={model.rows} wrapLines ariaLabels={{ tableLabel: "Application health observations" }}
        empty={<Empty>No explicit application health observations are available. Missing health evidence is not healthy.</Empty>} columnDefinitions={[
          { id: "workspace", header: "Use case / resource", minWidth: 240, cell: row => <>{row.label}<Ref value={row.resourceRef} /></> },
          { id: "health", header: "Reported health", minWidth: 180, cell: row => <Badge color={row.status !== "current" ? "grey" : row.reportedHealth === "healthy" ? "green" : row.reportedHealth === "unhealthy" ? "red" : "blue"}>{row.reportedHealth} · {row.status}</Badge> },
          { id: "reason", header: "Reason / evidence class", minWidth: 240, cell: row => <>{row.reasonCode}<small className="dashboard-chart-note">{row.billingClass} · {row.evidenceClass}{row.truncated ? " · partial query" : ""}</small></> },
          { id: "time", header: "Observed / valid until", minWidth: 220, cell: row => <>{time(row.observedAt)}<small className="dashboard-chart-note">{time(row.expiresAt)}</small></> },
          { id: "source", header: "Source / release / observation", minWidth: 240, cell: row => <><Ref value={row.source} />{row.releaseRef && <Ref value={row.releaseRef} />}<Ref value={row.reference} /></> },  // no release (a native use case): nothing, not "Unavailable"
        ]} /></div>
    </SpaceBetween>
  </Container>;
}

// One bar chart of the Controls tab, with its table-free empty state (a missing value is not plotted, never 0).
type Bars = { title: string; data: { x: string; y: number }[] }[];
function ControlChart({ title, description, series, unit, loading, empty, xTitle = "Use case" }: { title: string; description: string; series: Bars; unit: string;
  loading: boolean; empty: string; xTitle?: string }) {
  const shownSeries = series.map((item, index) => ({ type: "bar" as const, title: item.title, color: colors[index % colors.length], data: item.data })).filter(item => item.data.length);
  return <Container header={<Header variant="h2" description={description}>{title}</Header>}>
    <BarChart<string> ariaLabel={title} series={shownSeries} xDomain={[...new Set(series.flatMap(item => item.data.map(point => point.x)))].sort()} xScaleType="categorical"
      xTitle={xTitle} yTitle={unit} height={220} hideFilter i18nStrings={chartStrings} statusType={loading ? "loading" : "finished"} loadingText="Loading"
      empty={<EmptyChart>{empty}</EmptyChart>} noMatch={<EmptyChart>No values match this selection.</EmptyChart>} />
  </Container>;
}
const available = <T,>(read: { data?: execute.Read<T> }) => read.data?.status === "available" ? read.data.data : null;
const plot = (pairs: [string, number | string | null | undefined][]) => pairs.flatMap(([x, y]) => y === null || y === undefined || !Number.isFinite(Number(y)) ? [] : [{ x, y: Number(y) }]);

// Dashboard > Controls: one chart per control over the native use cases, from the reads Controls in action makes.
export function ControlCharts() {
  const plans = useQuery({ queryKey: ["native-onboarding"], queryFn: native.onboardingPlans, refetchInterval: 30_000 });
  const refs = plans.data?.status === "available" ? plans.data.data.map(plan => plan.approval.use_case_ref) : [];
  const many = <T,>(key: string, fn: (ref: string) => Promise<T>) => ({ queries: refs.map(ref => ({ queryKey: [key, ref], queryFn: () => fn(ref), retry: false })) });
  const rates = useQueries(many("execute-rate", execute.rateUsage)), metrics = useQueries(many("native-metrics", native.metrics));
  const costs = useQueries(many("execute-cost", execute.cost)), budgets = useQueries(many("execute-budget", execute.controlLayers));
  const records = useQueries(many("native-registry", native.registryRecord));
  const activity = useQueries(many("execute-activity-daily", execute.activityDaily)), delivery = useQueries(many("execute-delivery-daily", execute.deliveryDaily));
  const loading = plans.isLoading || [...rates, ...metrics, ...costs, ...budgets, ...records, ...activity, ...delivery].some(read => read.isLoading);
  // Daily counts by key summed over the use cases; a day whose rollup has no reading is Unknown and not plotted.
  const days = activity.flatMap(read => available(read)?.days ?? []);
  const perDay = (rows: [string, string, number][]): Bars => [...new Set(rows.map(row => row[0]))].sort().map(title => ({ title,
    data: [...new Set(rows.filter(row => row[0] === title).map(row => row[1]))].sort().map(x => ({ x,
      y: rows.filter(row => row[0] === title && row[1] === x).reduce((sum, row) => sum + row[2], 0) })) }));
  const counted = (pick: (day: Wire.ActivityDay) => Record<string, number> | null | undefined) =>
    perDay(days.flatMap(day => Object.entries(pick(day) ?? {}).map(([key, count]) => [key, day.day, count] as [string, string, number])));
  const known = (pick: (day: Wire.ActivityDay) => unknown) => new Set(days.filter(day => pick(day) != null).map(day => day.day)).size;
  const rollupAsOf = activity.map(read => available(read)?.label).filter((label): label is string => !!label).sort().at(-1) ?? "No daily rollup record yet.";
  const deliveryReads = delivery.map(available).filter((read): read is Wire.DeliveryDailyRead => !!read);
  const stages = [["submitted", "Submitted"], ["checks_met", "All checks met"], ["approved", "Approved"], ["deployed", "Deployed and live"]] as const;
  const builds = perDay(deliveryReads.flatMap(read => read.days.flatMap(day => stages.map(([key, title]) => [title, day.day, day[key]] as [string, string, number]))));
  const deliveryAsOf = deliveryReads[0] ? `As of ${time(deliveryReads[0].as_of)}.` : "";
  const rate = rates.map(available), metric = metrics.map(available).map(item => item?.status === "available" ? item : null);
  const mtd = costs.map(read => { const item = available(read)?.items[0]; return item?.status === "unavailable" ? null : item?.month_to_date; });
  const budget = budgets.map(read => { const layers = available(read); return layers ? execute.monthlyBudget(layers) : null; });
  const statuses = records.flatMap(read => { const record = available(read); return record ? [record.status ?? "Unknown"] : []; });
  const none = refs.length ? "No reading came back for these use cases." : "No use case runs on native enforcement.";
  return <SpaceBetween size="l">
    {plans.data?.status === "unavailable" && <Alert type="info">{plans.data.reason}</Alert>}
    <ControlChart title="Guardrails: blocked calls per day" unit="Count per UTC day" xTitle="UTC day" loading={loading}
      description={`Gateway policy denials a guardrail rule (aigp_usecase_<id>_guard_in_<check>) determined, by check, from the AgentCore Policy DenyDecisions metric. ${rollupAsOf}`}
      series={counted(day => day.guardrail_blocks)} empty={refs.length ? "No day has a guardrail reading yet. A day without a reading is Unknown, not zero." : none} />
    <ControlChart title="Rate limits: peak requests per minute against the limit" unit="Requests per minute" loading={loading} empty={none}
      description="The busiest minute of the last 15 against the live Gateway rate limit of the use case's caller client."
      series={[{ title: "Peak rpm", data: plot(refs.map((ref, index) => [ref, rate[index]?.rpm_used])) },
        { title: "Limit", data: plot(refs.map((ref, index) => [ref, rate[index]?.rpm_limit])) }]} />
    <ControlChart title="Requests allowed and denied (24 hours)" unit="Count" loading={loading} empty={none}
      description="Requests to each use case's target, one per request (its model call included): allowed when every AgentCore Policy decision allowed it, denied when one denied it; plus Gateway throttles. From the Gateway's spans (aws/spans)."
      series={[{ title: "Allow", data: plot(refs.map((ref, index) => [ref, metric[index]?.allow_decisions])) },
        { title: "Deny", data: plot(refs.map((ref, index) => [ref, metric[index]?.deny_decisions])) },
        { title: "Throttles", data: plot(refs.map((ref, index) => [ref, metric[index]?.throttles])) }]} />
    <ControlChart title="Blocked by policy (24 hours)" unit="Sum of per-minute counts" loading={loading} empty={none}
      description="AgentCore DenyDecisions per policy, and PolicyMismatch or MismatchErrors as could not be evaluated, on the active Gateway and engine (CloudWatch). Counts are sums of per-minute datapoints, not requests. A use case whose read failed is not plotted (unknown, not zero)."
      series={[...new Set(metric.flatMap(item => item?.policy_blocks?.map(row => row.label) ?? []))].sort().map(title => ({ title,
        data: plot(refs.map((ref, index) => [ref, metric[index]?.policy_blocks?.find(row => row.label === title)?.count])) }))} />
    <ControlChart title="Request limits: refusals per day" unit="Count per UTC day" xTitle="UTC day" loading={loading}
      description={`Calls the Gateway size check refused with 413, by limit (request bytes or the model request field), from its log. ${rollupAsOf}`}
      series={counted(day => day.request_refusals)} empty={!refs.length ? none : known(day => day.request_refusals)
        ? `No refusal on the ${known(day => day.request_refusals)} days with a reading.` : "No day has a request-limit reading yet. A day without a reading is Unknown, not zero."} />
    <ControlChart title="Budget: month to date against the monthly budget" unit="USD" loading={loading} empty={none}
      description="Month to date estimated at list price from the cost rollup, against the monthly budget in effect."
      series={[{ title: "Month to date", data: plot(refs.map((ref, index) => [ref, mtd[index]])) },
        { title: "Monthly budget", data: plot(refs.map((ref, index) => [ref, budget[index]])) }]} />
    <ControlChart title="Catalogue: records by status" unit="Records" xTitle="Status" loading={loading} empty={refs.length ? "No catalogue record your role may read came back." : none}
      description="The Agent Registry record each use case's approved stack owns, counted by status."
      series={[{ title: "Records", data: [...new Set(statuses)].map(status => ({ x: status, y: statuses.filter(item => item === status).length })) }]} />
    <ControlChart title="CI and CD: builds to deploys (14 days)" unit="Count per UTC day" xTitle="UTC day" loading={loading}
      description={`Candidates submitted, Submit evidence with every check met, approvals, and passing live checks, from the Console's own records. ${deliveryAsOf}`}
      series={builds} empty={refs.length ? "No delivery record came back for these use cases." : none} />
  </SpaceBetween>;
}

// Charts for the given insights in one mode; unknown values stay unknown.
export function DashboardCharts({ insights, mode = "overview", loading = false, workspaceLabels = {} }: {
  insights: EnterpriseInsights[];
  operations?: OperationsDashboard[];
  mode?: "overview" | "finops" | "runtime";
  loading?: boolean;
  workspaceLabels?: Record<string, string>;
}) {
  const now = useNow();
  return <div className={`dashboard-charts ${mode === "overview" ? "dashboard-charts-overview" : ""}`}>
    {mode !== "runtime" && <CostTrend insights={insights} now={now} labels={workspaceLabels} loading={loading} />}
    {mode !== "finops" && <ConsumerHealth insights={insights} now={now} labels={workspaceLabels} />}
    {!insights.length && !loading && <div className="dashboard-chart-note"><Empty>No authorized observations were returned for the selected use cases.</Empty></div>}
  </div>;
}
