// Execute screens: Controls in action (a Dashboard ?tab= page), Onboarding (Approval, then Deploy ending in Check
// it's live), Durable workflows "coming soon" and the automatic pauses on Human review. Every value comes from the
// API; a read the server does not offer yet shows its reason, never sample or zero values.
import { useContext, useEffect, useRef, useState, type ReactNode } from "react";
import { useIsMutating, useMutation, useQueries, useQuery, useQueryClient } from "@tanstack/react-query";
import { useLocation, useNavigate } from "react-router-dom";
import { Alert, Box, Button, Container, CopyToClipboard, ExpandableSection, FormField, Header, Icon, Input, Modal, Popover, ProgressBar, SpaceBetween, StatusIndicator, Table, type IconProps } from "@cloudscape-design/components";
import type * as Wire from "./contracts.generated";
import * as execute from "./executeApi";
import { personasOf } from "./navigation/personas";
import { Empty, ErrorMessage, Ref, Status, useNow, usePermission } from "./ui";
import { UseCasesContext, useSessionPermission } from "./UseCases";
import * as native from "./nativeApi";
import { AgentPanel } from "./AgentPanel";
import { DailyActivity } from "./DashboardCharts";
import { routeSource } from "./agentRun";
import { HashValue } from "./HashValue";
import { ApiError } from "./api";
import { AgentAnswer, ApprovalDigests, NativeCheckLive, NativeMetrics, NativeRead, OnboardingStatus, PauseForbid, useLatestCheck, StepProgress, checkLiveKey, resourceRows, useSettingsChanges, type PollProgress, type ResourceRow, type ResourceState } from "./NativeViews";
import { StepTiles, clock as tileClock, deployColumns, lambdaLogsUrl, stackEventsUrl, type Tile } from "./DeployTiles";
import "./ExecuteWorkspace.css";
import { BoxSection, BoxedPage, Chip, DetailPanel, Kpi, KpiStrip, Panel, RowActions, Summary } from "./Boxes";
import { dollars, recordedTime } from "./operationsModel";

const STATE: Record<Wire.OnboardingState, string> = { "allowed-to-deploy": "Allowed to deploy", "check-failed": "Check failed", onboarded: "Onboarded" };
const usd = (value: string | null) => dollars(value);

function Unavailable({ reason }: { reason: string }) {
  return <Alert type="info" header="Unavailable">{reason}</Alert>;
}

// Render a typed read: loading, error, the route's unavailable reason, or the data.
function ReadView<T>({ query, children }: { query: { data?: execute.Read<T>; error: unknown; isLoading: boolean; refetch: () => unknown }; children: (data: T) => ReactNode }) {
  if (query.error) return denied(query.error) ? <ReadError error={query.error} /> : <ErrorMessage error={query.error} retry={() => { void query.refetch(); }} />;
  if (query.isLoading || !query.data) return <Box color="text-body-secondary">Loading</Box>;
  return query.data.status === "unavailable" ? <Unavailable reason={query.data.reason} /> : <>{children(query.data.data)}</>;
}

// After the Console wrote the approved settings: the live read until every policy is ACTIVE and the rate limits are
// live (Effective), or a policy failed (Not effective, with its statusReasons as AWS gave them).
export function SettingsReadBack({ useCaseRef }: { useCaseRef: string }) {
  const live = useQuery({ queryKey: ["native-settings-readback", useCaseRef], queryFn: () => native.nativeSettings(useCaseRef), refetchInterval: 5_000 });
  const read = live.data?.status === "available" ? live.data.data : null;
  const ready = Boolean(read && read.status === "available" && read.policies.every(item => item.status === "ACTIVE") && read.rate_limits.length > 0);
  // Effective: A1 then A2 deploy one at a time and read back COMPLETE (Build and Control read the Console state).
  const published = useQuery({ queryKey: ["native-settings-publish", useCaseRef], queryFn: () => native.publishSettings(useCaseRef), enabled: ready, retry: false,
    refetchInterval: query => query.state.data?.complete ? false : 30_000 });
  if (live.data?.status === "unavailable") return <Alert type="info">{live.data.reason}</Alert>;
  if (!read || read.status !== "available") return <StatusIndicator type="loading">{read?.reason ?? "Reading the live policies"}</StatusIndicator>;
  const failed = read.policies.filter(item => /FAILED$/.test(item.status));
  if (failed.length) return <Alert type="error" header="Not effective">{failed.map(item => `${item.name} ${item.status}: ${item.status_reasons.join("; ")}`).join(" | ")}</Alert>;
  const documents = published.data ? `Effective settings ${published.data.effective ?? "not started"}, agent flags ${published.data.flags ?? "not started"}${published.data.complete ? " (both current)" : ""}.` : "";
  return ready ? <SpaceBetween size="xs"><Alert type="success" header="Effective">{read.policies.length} policies ACTIVE and {read.rate_limits.length} rate limits live, read back from AgentCore.</Alert>
    {published.error ? <ErrorMessage error={published.error} /> : <Box aria-label="Published settings documents">{documents || "Publishing the effective settings and agent flags"}</Box>}</SpaceBetween>
    : <StatusIndicator type="pending">Applied, waiting for ACTIVE: {read.policies.map(item => `${item.name} ${item.status}`).join(", ") || "no policy listed yet"}</StatusIndicator>;
}

// Execute and verify, after the Executor reviewed the change set: each step in order, stopping at the first failure
// with its reason. Execute is skipped when no change set is ready and the stack is already deployed (Verify).
export const VERIFY_STEPS = ["Execute change set", "Stack settles", "Run settings artifact", "Settings read back ACTIVE"] as const;
// A running polling step also carries its checks so far, the next check's time and (stack) the resource progress.
export type VerifyStep = { name: (typeof VERIFY_STEPS)[number]; state: "running" | "done" | "skipped" | "failed"; detail: string;
  checks?: number; nextAt?: number; progress?: Wire.StackProgress | null };
type VerifyCalls = { deployState: typeof native.deployState; executeChangeSet: typeof native.executeChangeSet;
  runSettings: typeof native.runSettings; nativeSettings: typeof native.nativeSettings; settingsChanges?: typeof native.settingsChanges; wait: (ms: number) => Promise<void> };
const realCalls: VerifyCalls = { deployState: native.deployState, executeChangeSet: native.executeChangeSet, runSettings: native.runSettings,
  nativeSettings: native.nativeSettings, settingsChanges: native.settingsChanges, wait: ms => new Promise(resolve => setTimeout(resolve, ms)) };
const inProgress = (state: Wire.StackDeployState) => /IN_PROGRESS$/.test(state.stack_status ?? "") || state.execution_status === "EXECUTE_IN_PROGRESS";
const deployed = (state: Wire.StackDeployState | null) => Boolean(state && /_COMPLETE$/.test(state.stack_status ?? "") && !/ROLLBACK/.test(state.stack_status ?? ""));
// The executed change set is still deploying (REVIEW_IN_PROGRESS is a change set nobody executed yet).
const executing = (state: Wire.StackDeployState) => state.execution_status === "EXECUTE_IN_PROGRESS" || (inProgress(state) && state.stack_status !== "REVIEW_IN_PROGRESS");

const executingNow = (state: Wire.StackDeployState | null) => Boolean(state && executing(state));
// Resume from AWS state: the step a page opened now should continue, or null when there is nothing to
// resume (no plan step started, a change set waits for the Executor's review, or the use case is onboarded).
export function resumeStep(state: Wire.StackDeployState | null, onboarded: boolean): string | null {
  if (!state || onboarded || state.execution_status === "AVAILABLE") return null;
  if (executing(state)) return `stack ${state.stack_status ?? "starting"}`;
  return deployed(state) && state.execution_status === "EXECUTE_COMPLETE" ? "settings run and Check it's live" : null;
}

// The live settings equal the approved artifact: every approved Cedar policy ACTIVE with the same definition digest
// (SHA-256 of its text, as the API computes it) and every approved rate limit present.
// shortcut: rate limits are matched by name, not by their entries; compare entries if a limit changes under one name.
const sha256 = async (text: string) => `sha256:${[...new Uint8Array(await crypto.subtle.digest("SHA-256", new TextEncoder().encode(text)))]
  .map(byte => byte.toString(16).padStart(2, "0")).join("")}`;
export async function settingsEqual(live: Wire.NativeSettingsRead | null, artifact: Wire.SettingsChangeArtifact | undefined): Promise<boolean> {
  if (!live || live.status !== "available" || !artifact) return false;
  const byName = new Map(live.policies.map(item => [item.name, item]));
  for (const policy of [...artifact.cedar_policies, ...artifact.guardrail_rules]) {
    const found = byName.get(policy.name);
    if (found?.status !== "ACTIVE" || found.definition_digest !== await sha256(policy.definition)) return false;
  }
  return artifact.rate_limits.every(limit => live.rate_limits.some(item => item.name === limit.name));
}
async function settingsApplied(ref: string, digest: string, calls: VerifyCalls): Promise<boolean> {
  try {
    const [live, changes] = await Promise.all([calls.nativeSettings(ref), calls.settingsChanges?.(ref)]);
    const artifact = changes?.status === "available" ? changes.data.find(item => item.digest === digest) : undefined;
    return await settingsEqual(live?.status === "available" ? live.data : null, artifact);
  } catch {
    return false;  // not provably equal: run the settings, which the API makes idempotent (the old path)
  }
}

// Resolves true when every step passed (Check it's live runs next), false at the first failure (shown in its step).
export async function executeAndVerify(plan: Wire.NativeOnboardingPlan, report: (step: VerifyStep) => void, calls: VerifyCalls = realCalls): Promise<boolean> {
  const ref = plan.approval.use_case_ref;
  let current: VerifyStep["name"] = "Execute change set";  // the step an unexpected error (API, network) fails
  const say = (step: VerifyStep) => { current = step.name; report(step); };
  const fail = (name: VerifyStep["name"], detail: string) => { report({ name, state: "failed", detail }); return false; };
  const read = async () => { const got = await calls.deployState(ref); if (got.status === "unavailable") throw new Error(got.reason); return got.data; };
  try {
    let state = await read();
    if (state.execution_status === "AVAILABLE") {
      say({ name: "Execute change set", state: "running", detail: `Change set for v${plan.approval.version}` });
      state = await calls.executeChangeSet(ref);
      say({ name: "Execute change set", state: "done", detail: `Change set for v${plan.approval.version}` });
    } else if (executing(state)) say({ name: "Execute change set", state: "done", detail: `already executed; the stack is ${state.stack_status}` });
    else if (deployed(state)) say({ name: "Execute change set", state: "skipped", detail: `no change set to execute; the stack is ${state.stack_status}` });
    else return fail("Execute change set", state.change_set_reason ?? `no change set is ready to execute (${state.change_set_status ?? "none"}); create it first`);
    // The stack settles within 60 min (CloudFormation's own timeouts are shorter for these resources).
    for (let polls = 0; inProgress(state) || state.execution_status === "AVAILABLE"; polls++) {
      if (polls >= 360) return fail("Stack settles", `still ${state.stack_status} after 60 min`);
      say({ name: "Stack settles", state: "running", detail: state.stack_status ?? "starting", checks: polls + 1, nextAt: Date.now() + 10_000, progress: state.progress });
      await calls.wait(10_000);
      state = await read();
    }
    if (!deployed(state)) { report({ name: "Stack settles", state: "failed", detail: state.stack_reason ?? state.stack_status ?? "the stack was not created", ...(state.progress ? { progress: state.progress } : {}) }); return false; }
    say({ name: "Stack settles", state: "done", detail: state.stack_status ?? "" });
    // Checked right before acting, so a second tab or a reopened page does not write the settings twice.
    if (await settingsApplied(ref, plan.approval.settings_artifact_digest, calls)) {
      say({ name: "Run settings artifact", state: "skipped", detail: "the live settings already equal the approved ones" });
      return true;
    }
    say({ name: "Run settings artifact", state: "running", detail: `Settings v${plan.approval.version}` });
    const run = await calls.runSettings({ use_case_ref: ref, settings_artifact_digest: plan.approval.settings_artifact_digest });
    if (run.outcome === "not-effective") return fail("Run settings artifact", run.reasons.join("; "));
    say({ name: "Run settings artifact", state: "done", detail: run.outcome === "effective" ? "Effective" : "Applied" });
    // Pending: every policy must read back ACTIVE with the rate limits live (the same rule as SettingsReadBack), within 15 min.
    for (let polls = 0; run.outcome === "pending"; polls++) {
      const live = await calls.nativeSettings(ref);
      const data = live.status === "available" ? live.data : null;
      if (live.status === "unavailable") return fail("Settings read back ACTIVE", live.reason);
      if (data && data.status === "available") {
        const failed = data.policies.filter(item => /FAILED$/.test(item.status));
        if (failed.length) return fail("Settings read back ACTIVE", failed.map(item => `${item.name} ${item.status}: ${item.status_reasons.join("; ")}`).join(" | "));
        if (data.policies.every(item => item.status === "ACTIVE") && data.rate_limits.length > 0) break;
      }
      if (polls >= 180) return fail("Settings read back ACTIVE", "the policies did not read back ACTIVE within 15 min");
      say({ name: "Settings read back ACTIVE", state: "running", detail: data?.policies.map(item => `${item.name} ${item.status}`).join(", ") || data?.reason || "reading the live policies", checks: polls + 1, nextAt: Date.now() + 5_000 });
      await calls.wait(5_000);
    }
    if (run.outcome === "pending") say({ name: "Settings read back ACTIVE", state: "done", detail: "every policy ACTIVE and the rate limits live" });
    return true;
  } catch (error) {
    return fail(current, error instanceof Error ? error.message : String(error));
  }
}

// Create change set runs straight through the use case's own profile on its model route (and a new route with it):
// the first call starts the routes-stack update
// (route_pending), then it polls every 10 s, bounded to 20 min, until the API creates the change set; a failed routes
// stack stops with its reason (the API's 409). CloudFormation then builds the change set: it re-reads the deploy
// state every 5 s, bounded to 10 min, until the change set is CREATE_COMPLETE or FAILED.
export type ChangeProgress = PollProgress & { step: "Create model route" | "Create change set"; detail: string };
type ChangeCalls = { createChangeSet: typeof native.createChangeSet; deployState: typeof native.deployState; wait: (ms: number) => Promise<void> };
const realChangeCalls: ChangeCalls = { createChangeSet: native.createChangeSet, deployState: native.deployState, wait: realCalls.wait };
const building = (state: Wire.StackDeployState) => /^CREATE_(PENDING|IN_PROGRESS)$/.test(state.change_set_status ?? "");
export async function createChangeSetThrough(useCaseRef: string, report: (progress: ChangeProgress | null) => void,
  calls: ChangeCalls = realChangeCalls): Promise<Wire.StackDeployState> {
  let started = Date.now();
  let state = await calls.createChangeSet(useCaseRef);
  for (let polls = 0; state.route_pending; polls++) {
    if (polls >= 120) throw new Error(`Model route ${state.route_ref} is still ${state.route_status} after 20 min`);
    report({ step: "Create model route", detail: `${state.route_ref} ${state.route_status ?? "starting"}`, started, checks: polls + 1, nextAt: Date.now() + 10_000 });
    await calls.wait(10_000);
    state = await calls.createChangeSet(useCaseRef, true);
  }
  started = Date.now();
  for (let polls = 0; building(state); polls++) {
    if (polls >= 120) throw new Error(`Change set is still ${state.change_set_status} after 10 min`);
    report({ step: "Create change set", detail: state.change_set_status ?? "", started, checks: polls + 1, nextAt: Date.now() + 5_000 });
    await calls.wait(5_000);
    const read = await calls.deployState(useCaseRef);
    if (read.status === "unavailable") throw new Error(read.reason);
    state = read.data;
  }
  report(null);
  return state;
}

// The "what to do" line for failures whose next step is known; none for the rest (the reason stands alone).
export function failureHint(reason: string): string | null {
  if (/didn't contain changes|No updates are to be performed/i.test(reason)) return "The stack already matches the approved template: click Verify.";
  if (/ROLLBACK_COMPLETE/.test(reason) && !/UPDATE_ROLLBACK/.test(reason)) return "A stack in ROLLBACK_COMPLETE cannot be updated: delete it, then Create change set again.";
  if (/AccessDenied|not authorized/i.test(reason)) return "The reason names the missing permission: ask the platform owner for that grant, then try again.";
  if (/after \d+ min/.test(reason)) return "Nothing was cancelled: the deploy keeps running in AWS, and this page resumes from its state when it opens again.";
  return null;
}

// The change set's parameter values; the route's profile ARN behind its friendly label.
function ChangeSetParameters({ parameters }: { parameters: string[] }) {
  const target = parameters.find(item => item.startsWith("ModelRouteTarget="))?.split("=")[1];
  const ref = target ? `route:${target.replace(/^aigp-route-/, "")}` : "";
  return <ul aria-label="Change set parameters">{parameters.map(item => {
    const [key, ...rest] = item.split("="), value = rest.join("=");
    return <li key={item}><code>{key}</code>: {key === "ModelRouteModelArn" ? <HashValue value={value} friendly={`Model route ${ref}`} /> : <code>{value}</code>}</li>;
  })}</ul>;
}

// What Execute does: the steps of THIS use case's plan, built at run time from its deploy state: the model route (only
// when the plan creates one), Deploy (change set, review, stack; its resources grouped by type), Settings run and
// Check it's live. A step the plan does not have is not shown. Each node carries its live status, one plain line and the API call and AWS calls behind it.
export type ExplainState = "waiting" | "running" | "done" | "failed" | "skipped";
export type ExplainGroup = { name: string; icon: IconProps.Name; items: string[]; state: ExplainState; detail: string };
export type ExplainRow = { name: string; icon: IconProps.Name; what: string; technical: string; state: ExplainState; detail: string; started?: number;
  summary?: string; groups?: ExplainGroup[]; ended?: number; progress?: number };
type NodeStatus = Pick<ExplainRow, "state" | "detail" | "started">;
// Each CloudFormation resource TYPE maps to one plain group; a type no group matches goes to Other resources.
const RESOURCE_GROUPS: { name: string; icon: IconProps.Name; match: RegExp; what: string }[] = [
  { name: "Agent Runtime", icon: "gen-ai", match: /^AWS::BedrockAgentCore::(Runtime|RuntimeEndpoint|Memory)$/, what: "The agent's Runtime, its endpoint and its memory." },
  { name: "Gateway target", icon: "share", match: /^AWS::BedrockAgentCore::Gateway/, what: "The use case's target and rules on the shared Gateway." },
  { name: "Knowledge base", icon: "search", match: /^AWS::(Bedrock::KnowledgeBase|S3Vectors::|OpenSearchServerless::)/, what: "The knowledge base and its vector store." },
  { name: "Ingestion", icon: "upload", match: /^AWS::Bedrock::DataSource$/, what: "The data source that loads the documents into the knowledge base." },
  { name: "Guardrail", icon: "security", match: /^AWS::Bedrock::Guardrail/, what: "The Bedrock guardrail and its version." },
  { name: "Catalogue record", icon: "list-view", match: /Registry/, what: "The agent's record in the Agent Registry catalogue." },
  { name: "IAM", icon: "user-profile", match: /^AWS::IAM::/, what: "The roles and policies the agent runs under." },
  { name: "KMS", icon: "key", match: /^AWS::KMS::/, what: "The encryption keys and their aliases." },
  { name: "Logs", icon: "file", match: /^AWS::Logs::/, what: "The log groups and the log and trace delivery." },
];
const OTHER_GROUP = { name: "Other resources", icon: "settings" as IconProps.Name, what: "Resources of a type no group above names." };
export const resourceGroup = (type: string) => RESOURCE_GROUPS.find(group => group.match.test(type)) ?? OTHER_GROUP;
const groupStatus = (items: ResourceRow[]): NodeStatus => {
  const failed = items.filter(row => row.state === "failed"), done = items.filter(row => row.state === "done").length;
  if (failed.length) return { state: "failed", detail: failed.map(row => `${row.logicalId}: ${row.reason ?? "FAILED"}`).join("; ") };
  return { state: items.some(row => row.state === "running") ? "running" : done === items.length ? "done" : "waiting", detail: `${done} of ${items.length} done` };
};
type ExplainInput = { plan: Wire.NativeOnboardingPlan; data: Wire.StackDeployState | null; steps: VerifyStep[]; startedAt: Record<string, number>;
  seen: ReadonlySet<string>; change: ChangeProgress | null; changeError: string | null; changeStage: ChangeProgress["step"] | null; live: boolean; checking: boolean };
export function explainRows({ plan, data, steps, startedAt, seen, change, changeError, changeStage, live, checking }: ExplainInput): ExplainRow[] {
  const ref = encodeURIComponent(plan.approval.use_case_ref);
  const stackName = data?.stack_name ?? plan.approval.stack_artifact?.stack_name ?? "the use-case stack";
  const stackDone = deployed(data) || live;
  const changeDone = stackDone || Boolean(data?.change_set_status && /COMPLETE$/.test(data.change_set_status));
  const step = (name: VerifyStep["name"]) => steps.find(item => item.name === name);
  const fromStep = (name: VerifyStep["name"], done: boolean): NodeStatus => {
    const found = step(name);
    return found ? { state: found.state, detail: found.detail, started: startedAt[name] } : { state: done ? "done" : "waiting", detail: "" };
  };
  const rows: ExplainRow[] = [];
  // The model route step only when this plan creates a route (the deploy read names it) or this page is creating one.
  if (data?.route_ref || change?.step === "Create model route" || changeStage === "Create model route")
    rows.push({ name: "Create model route profile", icon: "share", what: "Gives the use case its own model route, so its model calls are metered and capped on their own.",
      technical: `POST /v1/execute/native/deploys/${ref}/change-set starts the routes-stack update (CloudFormation UpdateStack); the Console re-reads it with ?poll=true every 10 s, up to 20 min.`,
      ...(change?.step === "Create model route" ? { state: "running", detail: change.detail, started: change.started }
        : changeError && changeStage === "Create model route" ? { state: "failed", detail: changeError }
        : { state: data?.route_pending ? "running" : "done", detail: `${data?.route_ref ?? ""} ${data?.route_status ?? ""}`.trim() }) });
  // Deploy: create the change set, the Executor reviews it (the human gate) and approves, then the stack settles. One
  // node; its panel shows the change set summary and the resources grouped by type, each with its live status.
  const stackStep = step("Stack settles"), executeStep = step("Execute change set");
  const resources = resourceRows(data?.changes ?? [], stackStep?.progress ?? data?.progress ?? null, seen, stackDone).rows;
  const groups = [...RESOURCE_GROUPS, OTHER_GROUP].flatMap(group => {
    const items = resources.filter(row => resourceGroup(row.type) === group);
    return items.length ? [{ name: group.name, icon: group.icon, items: items.map(row => `${row.logicalId} (${row.type || "type not in the change set"})`), ...groupStatus(items) }] : [];
  });
  const count = (verb: string) => (data?.changes ?? []).filter(item => item.startsWith(`${verb} `)).length;
  const changeSet = data?.changes.length ? `Change set ${data.change_set_name}: ${count("Add")} to add, ${count("Modify")} to modify, ${count("Remove")} to remove.` : "";
  const failedGroup = groups.find(group => group.state === "failed");
  const deployStatus: NodeStatus = change?.step === "Create change set" ? { state: "running", detail: change.detail, started: change.started }
    : changeError && changeStage !== "Create model route" ? { state: "failed", detail: changeError }
    : data?.change_set_status === "FAILED" ? { state: "failed", detail: data.change_set_reason ?? "FAILED" }
    : executeStep?.state === "failed" ? { state: "failed", detail: executeStep.detail }
    : stackStep?.state === "failed" || failedGroup || (data?.stack_reason && /FAILED|ROLLBACK/.test(data.stack_status ?? "")) ? { state: "failed", detail: failedGroup?.detail ?? stackStep?.detail ?? data?.stack_reason ?? "" }
    : stackStep?.state === "running" || executeStep?.state === "running" ? { state: "running", detail: stackStep?.detail ?? executeStep?.detail ?? "", started: startedAt["Execute change set"] ?? startedAt["Stack settles"] }
    : stackDone ? { state: "done", detail: data?.stack_status ?? "" }
    : { state: "waiting", detail: changeDone ? "change set ready for your review" : data?.change_set_status ?? "" };
  rows.push({ name: "Deploy", icon: "upload-download", what: `Creates the change set of ${stackName}, you review it and approve, then AWS creates each resource.`,
    technical: `POST /v1/execute/native/deploys/${ref}/change-set: CloudFormation CreateChangeSet from the approved template digest. POST /v1/execute/native/deploys/${ref}/execute: ExecuteChangeSet${data?.change_set_name ? ` ${data.change_set_name}` : ""} on ${stackName} as the executor role. GET /v1/execute/native/deploys/${ref} every 10 s, up to 60 min: DescribeStacks, DescribeStackResources and DescribeStackEvents.`,
    summary: changeSet, groups, ...deployStatus });
  const read = step("Settings read back ACTIVE"), run = step("Run settings artifact");
  const settings = read && read.state !== "done" ? read : run;
  rows.push({ name: "Settings run", icon: "security", what: "Applies the approved settings (the Cedar policies and the Gateway rate limits), then reads them back until every policy is ACTIVE.",
    technical: "POST /v1/execute/native/settings-runs runs the approved settings artifact (by digest): AgentCore Policy CreatePolicy and the Gateway rate limits; then GET /v1/control/native/settings every 5 s, up to 15 min (ListPolicies, GetPolicy, GetGateway).",
    ...(settings ? { state: settings.state === "skipped" ? "done" : settings.state, detail: settings.detail, started: startedAt[settings.name] } : { state: live ? "done" : "waiting", detail: "" }) });
  rows.push({ name: "Check it's live", icon: "status-positive", what: "Checks the deployed stack, Gateway, policies, runtime, cost tag and telemetry against the approval.",
    technical: `POST /v1/execute/native/check-live/${ref}: stack digest, Gateway enforcement, policies, rate limits, Gateway target, runtime version, hub security, cost tag and traces.`,
    state: live ? "done" : checking ? "running" : "waiting", detail: "" });
  return rows;
}
const EXPLAIN_WORD: Record<ExplainState, string> = { waiting: "Waiting", running: "Running", done: "Done", failed: "Failed", skipped: "Not needed" };
function ExplainStatus({ row }: { row: ExplainRow }) {
  const now = useNow();
  const elapsed = row.state === "running" && row.started ? `, ${clockText(now - row.started)} elapsed`
    : row.state === "done" && row.started && row.ended ? `, ${clockText(row.ended - row.started)}` : "";
  return <span className="execute-flow-state">{EXPLAIN_WORD[row.state]}{elapsed}</span>;
}
const clockText = (ms: number) => { const s = Math.max(0, Math.round(ms / 1000)); return s < 60 ? `${s} s` : `${Math.floor(s / 60)} min ${s % 60} s`; };
// One flow: numbered nodes joined by arrows, coloured by state. Each node owns its panel, which opens
// under the flow in the node's colour: its meaning, the API and AWS calls, its own detail and its one action. The
// current node is open by default; a failed node opens on its own, red, with the exact error and its retry action.
// Every panel stays mounted (hidden when closed), so a running read or check keeps its state.
export const currentNode = (rows: ExplainRow[]) => rows.find(row => row.state === "failed") ?? rows.find(row => row.state === "running")
  ?? rows.find(row => row.state === "waiting") ?? rows[rows.length - 1];
function ExecuteFlow({ rows, panels, actions }: { rows: ExplainRow[]; panels: Record<string, ReactNode>; actions: Record<string, ReactNode> }) {
  const [picked, setPicked] = useState<string | null>(null);  // null follows the current node
  const failed = rows.find(row => row.state === "failed")?.name;
  useEffect(() => { if (failed) setPicked(null); }, [failed]);
  const open = picked ?? currentNode(rows)?.name;
  return <div className="execute-flow-box">
    <ol className="execute-flow" aria-label="Execute flow steps">{rows.map((item, index) => <li key={item.name} data-state={item.state} data-open={open === item.name}>
      <button type="button" className="execute-flow-node" aria-pressed={open === item.name} onClick={() => setPicked(item.name)}>
        <span className="execute-flow-number">{index + 1}</span><Icon name={item.icon} /><strong>{item.name}</strong><ExplainStatus row={item} />
        <span className="execute-flow-bar" aria-hidden="true"><i style={{ inlineSize: `${item.state === "done" || item.state === "skipped" ? 100 : item.state === "waiting" ? 0 : item.progress ?? (item.state === "failed" ? 100 : 50)}%` }} /></span></button>
    </li>)}</ol>
    {rows.map((row, index) => <div key={row.name} hidden={open !== row.name} className="execute-flow-panel" data-state={row.state} role="region" aria-label={`${row.name} detail`}>
      <Box variant="h4" margin="n">{index + 1}. {row.name}</Box>
      <Box variant="p" margin="n">{row.what}</Box>
      {row.state === "failed" ? <Alert type="error" header={`${row.name} failed`} action={actions[row.name]}><SpaceBetween size="xxs"><Box>{row.detail}</Box>
        {failureHint(row.detail) && <Box><strong>What to do:</strong> {failureHint(row.detail)}</Box>}</SpaceBetween></Alert>
        : actions[row.name] && <div>{actions[row.name]}</div>}
      {row.summary && <Box variant="small">{row.summary}</Box>}
      {panels[row.name]}
      <Box variant="small" color="text-body-secondary">{row.technical}</Box>
    </div>)}
  </div>;
}

// The meaning of each Check it's live row, in the Check it's live node before its first result. The rows
// are typed by NativeLiveCheckKind, so a new check kind fails the build until it has its plain meaning here.
const LIVE_CHECK_MEANING: Record<Wire.NativeLiveCheckKind, string> = {
  "stack-digest-match": "the deployed stack is the approved template (its digest tag matches)",
  "gateway-enforced": "the Gateway checks tokens and its Policy engine is attached in ENFORCE",
  "policies-active-and-equal": "every approved Cedar policy is ACTIVE and byte-equal to the approved settings",
  "rate-limits-equal": "the Gateway rate limits equal the approved ones",
  "target-ready": "the use case's Gateway target is READY",
  "runtime-on-approved-version": "the agent Runtime runs the approved code version",
  "hub-security": "encryption, logging and network settings match the hub",
  "cost-measured": "the cost rollup has priced this use case's usage (a cost above $0 in the last 14 days)",
  "telemetry-seen": "traces and logs from the test call reached observability",
  "registry-record": "the Agent Registry record exists and matches the record design",
  "route-cap-enforced": "a real call over max_tokens is refused",
  "budget-in-effect": "the monthly budget the automatic pause holds the use case to is in effect",
  "retention-in-effect": "log retention is at least the value in effect",
};
// Settings run, show detail: the items of the approved settings artifact, each with its live state from
// the AgentCore read; before the run every item "will be written". Gap: no Console read returns the AppConfig target.
function SettingsRunDetail({ useCaseRef, digest, run, started, finished, region, logs, action }: { useCaseRef: string; digest: string; run?: VerifyStep; started?: number; finished?: number;
  region?: string | null; logs?: string | null; action?: ReactNode }) {
  const changes = useSettingsChanges(useCaseRef);
  const live = useQuery({ queryKey: ["native-settings", useCaseRef], queryFn: () => native.nativeSettings(useCaseRef), enabled: Boolean(run), refetchInterval: run && !finished ? 5_000 : false });
  const artifact = changes.data?.status === "available" ? changes.data.data.find(item => item.digest === digest) : undefined;
  const read = live.data?.status === "available" && live.data.data.status === "available" ? live.data.data : null;
  const liveOf = (list: { name: string; status: string; status_reasons: string[] }[] | undefined, name: string) => {
    if (!run) return "will be written";
    const found = list?.find(item => item.name === name);
    return found ? `${found.status}${found.status_reasons.length ? `: ${found.status_reasons.join("; ")}` : ""}` : read ? "not yet written" : "reading";
  };
  const time = (ms?: number) => ms ? recordedTime(new Date(ms).toISOString(), { time: true }) : "not yet";
  const policies = artifact ? [...artifact.cedar_policies, ...artifact.guardrail_rules] : [];
  // One tile per approved policy and rate limit, its state from the live AgentCore read.
  const logLink = lambdaLogsUrl(region, logs, started ? started - 60_000 : undefined, finished ? finished + 60_000 : undefined);
  const tile = (id: string, name: string, kind: string, list: { name: string; status: string; status_reasons: string[] }[] | undefined, raw?: string): Tile => {
    const found = list?.find(item => item.name === id), status = liveOf(list, id);
    const state: ResourceState = !run ? "waiting" : !found ? (run.state === "failed" ? "failed" : "waiting") : /FAILED$/.test(found.status) ? "failed"
      : found.status === "ACTIVE" || kind === "Gateway rate limit" ? "done" : "running";
    return { id, name, type: kind, state, detail: status, reason: state === "failed" ? found?.status_reasons.join("; ") || run?.detail : null,
      raw, links: logLink ? [{ label: "Settings Lambda log", href: logLink }] : [] };
  };
  const tiles = artifact ? [...policies.map(item => tile(item.name, item.name, "Cedar policy", read?.policies, item.definition)),
    ...artifact.rate_limits.map(item => tile(item.name, `${item.name}: ${item.entries.map(entry => `${entry.limit}/${entry.period_seconds} s ${entry.metric}`).join(", ")}`, "Gateway rate limit", read?.rate_limits))] : [];
  return <SpaceBetween size="xs">
    <Box variant="small">AppConfig deploys the approved settings artifact. Its pre-deployment hook writes the Cedar policies to AgentCore Policy (ENFORCE) and the rate limits to the Gateway, waits until each is ACTIVE, and restores the previous state on any failure.</Box>
    <div className="control-kv"><span>Approved settings digest</span><CopyToClipboard variant="inline" textToCopy={digest} copyButtonText="Copy digest" copySuccessText="Digest copied" copyErrorText="Copy failed" />
      <span>Run</span><span>{run ? `${run.state}; started ${time(started)}, finished ${finished ? time(finished) : "not yet"}${run.detail ? `; ${run.detail}` : ""}` : "not started: every item will be written"}</span>
      <span>AppConfig target</span><span>application, profile and deployment number: no Console read returns them yet (gap)</span></div>
    {changes.data?.status === "unavailable" ? <Alert type="info" header="Settings artifact unavailable">{changes.data.reason}</Alert>
      : !artifact ? <StatusIndicator type={changes.isLoading ? "loading" : "warning"}>{changes.isLoading ? "Reading the approved artifact" : "The approved artifact is not in the settings changes read."}</StatusIndicator>
      : <StepTiles label="Settings run items" arrows={false} columns={[{ name: "Cedar policies", tiles: tiles.filter(item => item.type === "Cedar policy") },
          { name: "Rate limits", tiles: tiles.filter(item => item.type === "Gateway rate limit") }].filter(column => column.tiles.length)} tiles={tiles} action={action}
          header={<>{tiles.filter(item => item.state === "done").length} of {tiles.length} settings live{logLink && <a href={logLink} target="_blank" rel="noreferrer">Settings Lambda log ↗</a>}</>} />}
    {live.data?.status === "unavailable" && <Box variant="small" color="text-body-secondary">Live read unavailable: {live.data.reason}</Box>}
  </SpaceBetween>;
}

// Deploy's header line: resources done, the deploy's duration and the stack events in AWS.
function DeployHeader({ done, total, started, ended, running, link }: { done: number; total: number; started: number; ended?: number; running: boolean; link: string | null }) {
  const now = useNow(), from = Number.isFinite(started) ? started : null;
  const duration = from && (running || ended) ? ` · ${tileClock((ended ?? now) - from)}` : "";
  return <>{done} of {total} resources done{duration}{link && <a href={link} target="_blank" rel="noreferrer">Stack events in AWS ↗</a>}</>;
}

// Check it's live: one tile per check row, its outcome from the newest result; the Console worker's log for its window.
function CheckTiles({ latest, checking, region, logs }: { latest?: Wire.NativeLiveCheckResult; checking: boolean; region?: string | null; logs?: string | null }) {
  const at = latest ? Date.parse(latest.checked_at) : undefined;
  const link = lambdaLogsUrl(region, logs, at ? at - 5 * 60_000 : undefined, at ? at + 60_000 : undefined);
  const tiles: Tile[] = (Object.keys(LIVE_CHECK_MEANING) as Wire.NativeLiveCheckKind[]).flatMap(kind => {
    const row = latest?.rows.find(item => item.kind === kind);
    if (latest && !row) return [];  // a row this check does not run
    const state: ResourceState = row ? (row.outcome === "PASS" ? "done" : "failed") : checking ? "running" : "waiting";
    return [{ id: kind, name: LIVE_CHECK_MEANING[kind], type: kind, state, detail: row ? `${row.outcome}: ${row.detail}` : undefined,
      reason: row && row.outcome !== "PASS" ? row.detail : null, links: link ? [{ label: "Console worker log", href: link }] : [] }];
  });
  return <StepTiles label="Check it's live rows" arrows={false} columns={[{ name: "Checks", tiles }]} tiles={tiles}
    header={<>{tiles.filter(item => item.state === "done").length} of {tiles.length} checks passed{link && <a href={link} target="_blank" rel="noreferrer">Console worker log ↗</a>}</>} />;
}

// Deploy approved stack: (1) Create change set, the Executor reviews it (the human gate); (2) Execute and verify
// runs the change set, waits for the stack, runs the settings artifact, then Check it's live (below), step by step.
// The page resumes from AWS state when it opens (resumeStep): leaving or closing the tab loses nothing.
function DeployAndVerify({ plan, onCurrent }: { plan: Wire.NativeOnboardingPlan; onCurrent: (next: string) => void }) {
  const useCaseRef = plan.approval.use_case_ref, canDeploy = usePermission("execute:promote");
  const [steps, setSteps] = useState<VerifyStep[]>([]), [checkRun, setCheckRun] = useState(0);
  const [changeProgress, setChangeProgress] = useState<ChangeProgress | null>(null);
  const [changeStage, setChangeStage] = useState<ChangeProgress["step"] | null>(null);  // the step a change-set failure stopped at
  const [seen, setSeen] = useState<ReadonlySet<string>>(new Set());  // resources any read saw in progress
  const checking = useIsMutating({ mutationKey: checkLiveKey(useCaseRef) }) > 0;
  const [startedAt, setStartedAt] = useState<Record<string, number>>({});  // when each Execute and verify step started
  const [finishedAt, setFinishedAt] = useState<Record<string, number>>({});  // when each step stopped running
  const state = useQuery({ queryKey: ["native-deploy", useCaseRef], queryFn: () => native.deployState(useCaseRef) });
  const change = useMutation({ mutationFn: () => createChangeSetThrough(useCaseRef, progress => { setChangeProgress(progress); if (progress) setChangeStage(progress.step); }),
    onSettled: () => { setChangeProgress(null); void state.refetch(); } });
  const resumed = useRef(false);  // this page starts Execute and verify at most once on its own
  const verify = useMutation({ mutationFn: () => {
    resumed.current = true;
    setSteps([]); setStartedAt({}); setFinishedAt({}); setSeen(new Set());
    return executeAndVerify(plan, step => {
      setStartedAt(previous => previous[step.name] ? previous : { ...previous, [step.name]: Date.now() });
      if (step.state !== "running") setFinishedAt(previous => ({ ...previous, [step.name]: Date.now() }));
      setSteps(previous => [...previous.filter(item => item.name !== step.name), step]);
      if (step.progress?.in_progress.length) setSeen(previous => new Set([...previous, ...step.progress!.in_progress]));
    });
  }, onSuccess: passed => { if (passed) setCheckRun(previous => previous + 1); }, onSettled: () => { void state.refetch(); } });
  const data = state.data?.status === "available" ? state.data.data : null;
  const ready = data?.execution_status === "AVAILABLE";
  const resume = resumeStep(data, Boolean(plan.onboarded_at));
  // Resume once: each step re-reads AWS right before acting (executeAndVerify), and the API keeps its own guards.
  useEffect(() => { if (resume && canDeploy && !resumed.current && !verify.isPending) verify.mutate(); }, [resume, canDeploy, verify]);
  const running = steps.find(item => item.state === "running"), failedStep = steps.find(item => item.state === "failed");
  const changeError = change.error instanceof Error ? change.error.message : change.error ? String(change.error) : null;
  const stackProgress = (running?.name === "Stack settles" ? running.progress : failedStep?.name === "Stack settles" ? failedStep.progress : null) ?? null;
  const live = Boolean(plan.onboarded_at), stackDone = deployed(data);
  const progress = stackProgress ?? data?.progress ?? null;
  const deployView = deployColumns({ data, progress, seen, stackDone: stackDone || live, events: progress?.events ?? [] });
  // While the stack deploys the server's count is the truth (resources finish between reads); the tiles show what each read saw.
  const counted = progress && !stackDone && !live ? { done: progress.resources_complete, total: progress.resources_total } : deployView;
  const ended = { Deploy: finishedAt["Stack settles"], "Settings run": finishedAt["Settings read back ACTIVE"] ?? finishedAt["Run settings artifact"] } as Record<string, number | undefined>;
  const explain = explainRows({ plan, data, steps, startedAt, seen, change: changeProgress, changeError, changeStage, live, checking })
    .map(row => ({ ...row, ended: ended[row.name], ...(row.name === "Deploy" && counted.total ? { progress: (counted.done / counted.total) * 100 } : {}) }));
  const current = currentNode(explain), latest = useLatestCheck(plan);
  useEffect(() => { onCurrent(current ? `${current.name}${current.state === "failed" ? " failed: fix the cause, then run it again" : current.state === "running" ? " is running" : ""}` : ""); },
    [current?.name, current?.state, onCurrent]);  // eslint-disable-line react-hooks/exhaustive-deps
  const deployStarted = startedAt["Execute change set"] ?? startedAt["Stack settles"];
  const state_ = (name: string) => explain.find(row => row.name === name)?.state;
  const busy = !canDeploy || change.isPending || verify.isPending;
  // The one action of each node; Execute and verify runs from where AWS is (it skips what is done).
  const actions: Record<string, ReactNode> = {
    Deploy: state_("Deploy") === "running" ? null : ready ? <Button variant="primary" disabled={busy} loading={verify.isPending} onClick={() => verify.mutate()}>Approve and deploy</Button>
      : !live && !executingNow(data) ? <Button variant="primary" disabled={busy} loading={change.isPending} onClick={() => change.mutate()}>{state_("Deploy") === "failed" ? "Create change set again" : "Create change set"}</Button> : null,
    "Settings run": stackDone && !ready && !live && state_("Settings run") !== "done" ? <Button variant="primary" disabled={busy} loading={verify.isPending} onClick={() => verify.mutate()}>
      {state_("Settings run") === "failed" ? "Run settings artifact again" : "Run settings artifact"}</Button> : null,
  };
  const panels: Record<string, ReactNode> = {
    "Create model route profile": changeProgress?.step === "Create model route" && <StepProgress label={changeProgress.step} poll={changeProgress}><Box variant="small">{changeProgress.detail}</Box></StepProgress>,
    Deploy: <SpaceBetween size="xs">
      {changeProgress?.step === "Create change set" && <StepProgress label={changeProgress.step} poll={changeProgress}><Box variant="small">{changeProgress.detail}</Box></StepProgress>}
      {running && (running.name === "Execute change set" || running.name === "Stack settles") && <StepProgress label={running.name} poll={{ started: startedAt[running.name] ?? Date.now(), checks: running.checks, nextAt: running.nextAt }} />}
      {data && deployView.total > 0 && <StepTiles label="Stack resources" arrows={data.edges.length > 0} columns={deployView.columns} tiles={deployView.tiles} action={actions.Deploy}
        header={<DeployHeader done={counted.done} total={counted.total} started={Math.min(deployStarted ?? Infinity, ...deployView.tiles.map(tile => tile.started ?? Infinity))}
          ended={ended.Deploy} running={state_("Deploy") === "running"} link={stackEventsUrl(data.region, data.stack_name)} />} />}
      <ErrorMessage error={verify.error ?? state.error} />
      {state.data?.status === "unavailable" && <Alert type="info">{state.data.reason}</Alert>}
      {data && data.parameters.length > 0 && <ChangeSetParameters parameters={data.parameters} />}
      {data && <DetailPanel label={`Change set ${useCaseRef}`} items={[
        { label: "Change set", value: <><HashValue value={data.change_set_name} friendly={`Change set for v${plan.approval.version}`} />{`: ${data.change_set_status ?? "none"}${data.execution_status ? ` (${data.execution_status})` : ""}`}</> },
        { label: "Stack", value: <span aria-label="Stack status">{steps.find(item => item.name === "Stack settles")?.detail || data.stack_status || "not created"}</span> },
        { label: "Reason", value: data.stack_reason ?? data.change_set_reason ?? "none" },
      ]} />}
    </SpaceBetween>,
    "Settings run": <SpaceBetween size="xs">
      {running && (running.name === "Run settings artifact" || running.name === "Settings read back ACTIVE") && <StepProgress label={running.name} poll={{ started: startedAt[running.name] ?? Date.now(), checks: running.checks, nextAt: running.nextAt }}>
        {running.detail ? <Box variant="small">{running.detail}</Box> : undefined}</StepProgress>}
      <SettingsRunDetail useCaseRef={useCaseRef} digest={plan.approval.settings_artifact_digest} region={data?.region} logs={data?.settings_function} action={actions["Settings run"]}
        run={steps.find(item => item.name === "Run settings artifact")} started={startedAt["Run settings artifact"]} finished={finishedAt["Run settings artifact"]} />
      {steps.some(item => item.name === "Settings read back ACTIVE") && <SettingsReadBack useCaseRef={useCaseRef} />}
    </SpaceBetween>,
    "Check it's live": <SpaceBetween size="m">
      <NativeCheckLive useCaseRef={useCaseRef} runKey={checkRun} />
      <CheckTiles latest={latest} checking={checking} region={data?.region} logs={data?.worker_function} />
      <TryQuestion useCaseRef={useCaseRef} />
    </SpaceBetween>,
  };
  return <BoxSection title="Deploy" note="one flow: each step opens its detail and its action">
    <Panel title="Deploy approved stack" tone={live ? "done" : current?.state === "failed" ? "attention" : "act"}
      chip={live ? <Chip tone="ok">Live</Chip> : current?.state === "failed" ? <Chip tone="err">Needs attention</Chip> : <Chip tone="info">{`${explain.filter(row => row.state === "done").length} of ${explain.length} steps`}</Chip>}
      summary={current ? `${current.name}: ${EXPLAIN_WORD[current.state]}` : ""}>
      <SpaceBetween size="s">
        <Box variant="p" color="text-body-secondary" margin="n">The deploy runs in AWS: this page resumes from its state when it opens.</Box>
        <ExecuteFlow rows={explain} panels={panels} actions={actions} />
      </SpaceBetween>
    </Panel>
  </BoxSection>;
}

// The top bar's "Deploy running" badge (every page): the first approved use case mid-deploy and its step, from the
// onboarding plans and each one's deploy state, read every 30 s. Null when none is mid-deploy.
export function useDeployRunning(enabled: boolean): { label: string; count: number } | null {
  const plans = useQuery({ queryKey: ["native-onboarding"], queryFn: native.onboardingPlans, refetchInterval: 30_000, enabled, retry: false });
  const open = enabled && plans.data?.status === "available" ? plans.data.data.filter(plan => !plan.onboarded_at) : [];
  const states = useQueries({ queries: open.map(plan => ({ queryKey: ["native-deploy", refOf(plan)], queryFn: () => native.deployState(refOf(plan)),
    refetchInterval: 30_000, retry: false })) });
  const running = open.flatMap((plan, index) => {
    const read = states[index]?.data, step = resumeStep(read?.status === "available" ? read.data : null, false);
    return step ? [`${refOf(plan)} ${step}`] : [];
  });
  return running.length ? { label: running[0], count: running.length } : null;
}

// Optional, after Check it's live: one question to the live agent. Not a step and not needed for done.
function TryQuestion({ useCaseRef }: { useCaseRef: string }) {
  const [question, setQuestion] = useState("");
  const ask = useMutation({ mutationFn: () => native.askAgent(useCaseRef, question.trim()) });
  return <SpaceBetween size="xs">
    <SpaceBetween direction="horizontal" size="xs" alignItems="center">
      <Input ariaLabel="Question for the agent" placeholder="A question for the agent" value={question} onChange={({ detail }) => setQuestion(detail.value)} />
      <Button variant="normal" disabled={!question.trim() || ask.isPending} loading={ask.isPending} onClick={() => ask.mutate()}>Try a question</Button>
    </SpaceBetween>
    <ErrorMessage error={ask.error} />
    {ask.data && <AgentAnswer answer={ask.data} />}
  </SpaceBetween>;
}

// Native approvals (both artifacts): Approval (the approved digests), then Deploy (the kit's deploy commands, Deploy
// approved stack: create the change set, review it, Execute and verify, and native Check it's live as the last step).
function NativeOnboarding() {
  const plans = useQuery({ queryKey: ["native-onboarding"], queryFn: native.onboardingPlans, refetchInterval: 30_000 });
  return <ReadView query={plans}>{items => <SpaceBetween size="l">{items.length === 0 ? <Empty>No native approval is allowed to deploy.</Empty>
    : items.map(plan => <OnboardingUseCase key={plan.approval.use_case_ref} plan={plan} />)}</SpaceBetween>}</ReadView>;
}

// One use case: its header line names the flow's current node (Next: ...), then Approval and Deploy.
function OnboardingUseCase({ plan }: { plan: Wire.NativeOnboardingPlan }) {
  const [next, setNext] = useState("");
  return <section className="onboarding-use-case" aria-label={`Onboarding ${plan.approval.use_case_ref}`}>
    <div className="aigp-open-box onboarding-use-case-head" data-tone={plan.onboarded_at ? "done" : "act"}>
      <Header variant="h2" description={<OnboardingStatus plan={plan} next={next} />}>{plan.approval.use_case_ref} · v{plan.approval.version}</Header></div>
    <BoxSection title="Approval" note="what the Controller approved">
      <Panel title="Approved artifacts" chip={<Chip tone="ok">{`v${plan.approval.version}`}</Chip>} summary="The approved digests this deploy must match."><ApprovalDigests approval={plan.approval} /></Panel>
    </BoxSection>
    <DeployAndVerify plan={plan} onCurrent={setNext} />
  </section>;
}

// Execute > Onboarding: two steps, Approval and Deploy; Check it's live runs at the end of Deploy. No promotion buttons.
export function ExecuteOnboarding() {
  return <SpaceBetween size="l">
    <Header variant="h1" description="Take an approved use case live: check the approval, deploy, and Check it's live runs at the end. Onboarded only when every check passes.">Onboarding</Header>
    <BoxedPage>
      <Summary><ol className="onboarding-stages" aria-label="Onboarding lifecycle">{["Approval", "Deploy"].map((label, index) => <li key={label}><span>{index + 1}</span>{label}</li>)}</ol></Summary>
      <NativeOnboarding />
    </BoxedPage>
  </SpaceBetween>;
}

// The native use cases: the newest approved plan of each (the same read as Native use cases and Onboarding).
const usePlans = () => useQuery({ queryKey: ["native-onboarding"], queryFn: native.onboardingPlans, refetchInterval: 30_000 });
const refOf = (plan: Wire.NativeOnboardingPlan) => plan.approval.use_case_ref;

// Roll back v<N> of a native use case to v<N-1>, with a reason; nothing earlier than v1.
export function nativeRollbackRequest(plan: Wire.NativeOnboardingPlan, reason: string): Wire.NativeRollbackRequest | null {
  const version = plan.approval.version;
  return version >= 2 && reason.trim() ? { use_case_ref: refOf(plan), from_version: version, to_version: version - 1, reason: reason.trim() } : null;
}

// The native use cases, one row each: traffic state from the forbid. Pause, Drain and Disable tool write a Cedar forbid
// (Executor); Resume deletes the pause forbid (Controller only); Roll back re-runs v<N-1>'s settings artifact.
export function NativeControls() {
  const client = useQueryClient();
  const canAct = usePermission("execute:resilience"), canResume = useSessionPermission("control:activate");
  const plans = usePlans();
  const [rolling, setRolling] = useState<Wire.NativeOnboardingPlan | null>(null), [reason, setReason] = useState("");
  const [done, setDone] = useState(""), [requested, setRequested] = useState<Record<string, boolean>>({}), [tools, setTools] = useState<Record<string, string>>({});
  // Pause, Drain and Disable tool: a Cedar forbid written by the Console; pending until it reads back ACTIVE.
  const useAct = (action: "pause" | "drain" | "disable-tool", label: string) => useMutation({
    mutationFn: (useCaseRef: string) => native.forbid({ use_case_ref: useCaseRef, action, tool_name: action === "disable-tool" ? (tools[useCaseRef] ?? "").trim() : null,
      reason: `${label} from Controls in action` }),
    onSuccess: (_, useCaseRef) => { setRequested(previous => ({ ...previous, [useCaseRef]: true })); setDone(`${label} ${useCaseRef} requested; pending until the forbid reads back ACTIVE.`); } });
  const pause = useAct("pause", "Pause"), drain = useAct("drain", "Drain"), disable = useAct("disable-tool", "Disable tool on");
  const resume = useMutation({ mutationFn: (useCaseRef: string) => native.resumeForbid({ use_case_ref: useCaseRef, action: "pause", tool_name: null,
    reason: "Resumed from Controls in action" }), onSuccess: (_, useCaseRef) => { setRequested(previous => ({ ...previous, [useCaseRef]: false })); setDone(`Resume ${useCaseRef} requested.`); } });
  const rollBack = useMutation({ mutationFn: (body: Wire.NativeRollbackRequest) => native.rollback(body), onSuccess: record => {
    setRolling(null); setReason(""); setDone(record.outcome === "effective" ? `Settings of ${record.use_case_ref} rolled back and read back as applied. Redeploy the earlier stack from Onboarding.`
      : `Rollback of ${record.use_case_ref} not effective: ${record.reasons.join("; ")}`);
    void client.invalidateQueries({ queryKey: ["native-onboarding"] }); void client.invalidateQueries({ queryKey: ["execute-rollbacks"] });
  } });
  const request = rolling && nativeRollbackRequest(rolling, reason);
  const earlier = useSettingsChanges(rolling ? refOf(rolling) : "");
  const busy = pause.isPending || drain.isPending || disable.isPending || resume.isPending || rollBack.isPending;
  const pausedRefs = Object.keys(requested).filter(ref => requested[ref]);
  const count = plans.data?.status === "available" ? plans.data.data.length : null;
  return <Panel title="Use cases" tone="act" chip={<Chip tone="info">{count === null ? "Reading" : `${count} on native enforcement`}</Chip>}
    summary="Pause, Drain and Disable tool write a Cedar forbid for the use case on their row. Roll back re-runs the earlier approved settings artifact.">
    <SpaceBetween size="m">
      {!canAct && <Alert type="info">Pause, Drain and Roll back need the execute:resilience grant for this use case.</Alert>}
      <Box variant="small" color="text-body-secondary">Only the Controller can resume: Resume deletes the pause forbid, which loosens a control, so the person who paused cannot lift it alone.</Box>
      {done && <Alert type="success" dismissible onDismiss={() => setDone("")}>{done}</Alert>}
      <ErrorMessage error={pause.error ?? drain.error ?? disable.error ?? resume.error} />
      <ReadView query={plans}>{items => <Table items={items} trackBy={refOf} variant="embedded" wrapLines ariaLabels={{ tableLabel: "Native use cases" }}
        empty={<Empty>No use case runs on native enforcement.</Empty>} columnDefinitions={[
          { id: "use", header: "Use case", cell: refOf },
          { id: "version", header: "Version", cell: item => `v${item.approval.version}` },
          { id: "state", header: "State", minWidth: 150, cell: item => <StatusIndicator type={item.onboarded_at ? "success" : "info"}>{item.onboarded_at ? "Onboarded" : "Allowed to deploy"}</StatusIndicator> },
          { id: "traffic", header: "Traffic", minWidth: 150, cell: item => <PauseForbid useCaseRef={refOf(item)} requested={Boolean(requested[refOf(item)])} /> },
          { id: "actions", header: "Actions", cell: item => { const ref = refOf(item);
            const act = !canAct ? "Needs the execute:resilience grant" : busy ? "Another action is running" : undefined;
            return <SpaceBetween direction="horizontal" size="xs" alignItems="center">
            <Input ariaLabel={`Tool to disable on ${ref}`} placeholder="Tool name" value={tools[ref] ?? ""}
              onChange={({ detail }) => setTools(previous => ({ ...previous, [ref]: detail.value }))} />
            <RowActions label={`Actions of ${ref}`} actions={[
              { icon: "pause", text: `Pause ${ref} (native)`, disabledReason: act, onClick: () => pause.mutate(ref) },
              { icon: "play", text: `Resume ${ref} (native)`, disabledReason: !canResume ? "Resume is Controller-only" : busy ? "Another action is running" : undefined, onClick: () => resume.mutate(ref) },
              { icon: "status-stopped", text: `Drain ${ref}`, disabledReason: act, onClick: () => drain.mutate(ref) },
              { icon: "close", text: `Disable tool on ${ref}`, disabledReason: act ?? (tools[ref]?.trim() ? undefined : "Type the tool name first"), onClick: () => disable.mutate(ref) },
              { icon: "undo", text: item.approval.version >= 2 ? `Roll back ${ref} to v${item.approval.version - 1}` : `Roll back ${ref}`,
                disabledReason: act ?? (nativeRollbackRequest(item, "roll back") ? undefined : "No earlier approved version to roll back to"), onClick: () => setRolling(item) }]} />
          </SpaceBetween>; } },
        ]} />}</ReadView>
      {pausedRefs.map(ref => <AgentPanel key={ref} agent="observability_triage" purpose={`Reads what led up to the pause of ${ref} and what to check before resuming.`}
        inputKey={ref} source={routeSource("/v1/observer/triage", { persona: "dashboard", scope_ref: ref, question: `Why might ${ref} need a pause, and what should be checked before it resumes?` })} />)}
    </SpaceBetween>
    <Modal visible={Boolean(rolling)} onDismiss={() => setRolling(null)} header={rolling ? `Roll back ${refOf(rolling)} to v${rolling.approval.version - 1}` : ""}
      footer={<Box float="right"><SpaceBetween direction="horizontal" size="xs">
        <Button variant="link" onClick={() => setRolling(null)}>Cancel</Button>
        <Button variant="primary" disabled={!request} loading={rollBack.isPending} onClick={() => { if (request) rollBack.mutate(request); }}>Roll back</Button>
      </SpaceBetween></Box>}>
      <SpaceBetween size="m">
        <Box>Runs the approved settings artifact of v{rolling ? rolling.approval.version - 1 : ""} and reads it back. The executor redeploys that version's stack by hand from Onboarding, then runs Check it's live again.</Box>
        <NativeRead query={earlier} what="Earlier approved artifacts">{items => <ul aria-label="Earlier settings artifacts">{items.map(item => <li key={item.digest}><HashValue value={item.digest} friendly="Earlier settings artifact" /></li>)}</ul>}</NativeRead>
        <FormField label="Reason"><Input ariaLabel="Rollback reason" value={reason} onChange={({ detail }) => setReason(detail.value)} /></FormField>
        <ErrorMessage error={rollBack.error} />
      </SpaceBetween>
    </Modal>
  </Panel>;
}

function Budget({ useCaseRef }: { useCaseRef: string }) {
  const layers = useQuery({ queryKey: ["execute-budget", useCaseRef], queryFn: () => execute.controlLayers(useCaseRef) });
  if (layers.error) return <ReadError error={layers.error} />;
  if (!layers.data) return <>Loading</>;
  if (layers.data.status === "unavailable") return <UnknownWhy reason={layers.data.reason} />;
  const budget = execute.monthlyBudget(layers.data.data);
  return budget === null ? <UnknownWhy reason="No monthly budget is set at the hub, spoke or use case." /> : <>{usd(budget)}</>;
}

// A read the role may not make (403) is a quiet muted note, not an error box; any other failure stays an error.
const denied = (error: unknown) => error instanceof ApiError && error.status === 403;
const NOT_VISIBLE = "Not visible to your role";
function ReadError({ error }: { error: unknown }) {
  return denied(error) ? <Box color="text-body-secondary">{NOT_VISIBLE}</Box> : <ErrorMessage error={error} />;
}

// "Unknown" in a narrow table cell; the reason, often a long server sentence, opens in a popover.
function UnknownWhy({ reason }: { reason?: string | null }) {
  return <Popover header="Why Unknown" triggerType="text" size="large" dismissButton={false} content={reason ?? "No reason given."}>Unknown</Popover>;
}

function Rates({ useCaseRef }: { useCaseRef: string }) {
  const usage = useQuery({ queryKey: ["execute-rate", useCaseRef], queryFn: () => execute.rateUsage(useCaseRef), refetchInterval: 60_000 });
  const data = usage.data?.status === "available" ? usage.data.data : null;
  if (!data || data.status === "unavailable") return <>Unknown{data?.reason ? `: ${data.reason}` : usage.data?.status === "unavailable" ? `: ${usage.data.reason}` : ""}</>;
  // A null limit is no limit at any level (RateUsage); a null used number is unknown, with the reason below.
  const part = (used: number | null, limit: number | null) => `${used ?? "Unknown"} of ${limit ?? "no limit"}`;
  // A bar only when both numbers are known; at 80 % of the limit or more it says so.
  const bar = (label: string, used: number | null, limit: number | null) => used !== null && limit ? <ProgressBar label={label} value={Math.min(100, (used / limit) * 100)}
    description={part(used, limit)} additionalInfo={used / limit >= 0.8 ? <StatusIndicator type="warning">Near the limit</StatusIndicator> : undefined} /> : <Box>{label} {part(used, limit)}</Box>;
  return <SpaceBetween size="xs">{bar("TPM", data.tpm_used, data.tpm_limit)}{bar("RPM", data.rpm_used, data.rpm_limit)}{data.reason && <Box variant="small" color="text-body-secondary">{data.reason}</Box>}</SpaceBetween>;
}

// The estimated cost of one native use case (cost rollup rows, list price); the YTD, MTD and As of cells share the one read.
export function Cost({ useCaseRef, show }: { useCaseRef: string; show: "ytd" | "mtd" | "as_of" }) {
  const cost = useQuery({ queryKey: ["execute-cost", useCaseRef], queryFn: () => execute.cost(useCaseRef) });
  if (cost.error) return <ReadError error={cost.error} />;
  if (!cost.data) return <>Loading</>;
  if (cost.data.status === "unavailable") return <UnknownWhy reason={cost.data.reason} />;
  const item = cost.data.data.items[0];
  if (!item) return <UnknownWhy reason="The cost read returned no item." />;
  if (item.status === "unavailable") return <UnknownWhy reason={item.reason} />;
  if (show === "as_of") return <>{recordedTime(item.as_of)}</>;
  return <>{usd(show === "ytd" ? item.year_to_date : item.month_to_date)}</>;
}

// The estimate of one scope (yesterday, MTD or YTD, total per row); Unknown names its missing days in the popover.
const estimateQuery = (scopeRef: string) => ({ queryKey: ["execute-cost-estimate", scopeRef], queryFn: () => execute.costEstimate(scopeRef) });
export function Estimate({ scopeRef, show }: { scopeRef: string; show: "yesterday" | "mtd" | "ytd" | "as_of" | "components" }) {
  const estimate = useQuery(estimateQuery(scopeRef));
  if (estimate.error) return <ReadError error={estimate.error} />;
  if (!estimate.data) return <>Loading</>;
  if (estimate.data.status === "unavailable") return <UnknownWhy reason={estimate.data.reason} />;
  const data = estimate.data.data;
  if (show === "as_of") return data.as_of ? <Chip tone="info">{`as of ${recordedTime(data.as_of)}`}</Chip> : <>{data.reason ?? "Unknown"}</>;
  const period = data.periods.find(item => item.period === (show === "components" ? "mtd" : show));
  if (!period) return <>{data.reason ?? "Unknown"}</>;
  if (show === "components") {
    // An Unknown component shows as Unknown, never $0.
    const parts = Object.entries(period.components);
    return parts.length ? <ExpandableSection variant="inline" headerText="MTD by component">
      {parts.map(([name, value]) => <Box key={name} variant="small">{name} {usd(value)}</Box>)}</ExpandableSection> : null;
  }
  if (period.status === "unknown")
    return <UnknownWhy reason={[period.reason, period.missing.slice(0, 20).join(", ") + (period.missing.length > 20 ? ` and ${period.missing.length - 20} more` : "")].filter(Boolean).join(" Missing: ")} />;
  return <>{usd(period.total_usd)}{since(period)}</>;
}

// MTD and YTD count from the hub's estimate start date when it is later than the month or year start.
export function since(period: { period: string; start: string }): string {
  const natural = period.period === "mtd" ? period.start.endsWith("-01") : period.period === "ytd" ? period.start.endsWith("-01-01") : true;
  if (natural) return "";
  const day = new Date(`${period.start}T00:00:00Z`);
  return ` since ${day.getUTCDate()} ${day.toLocaleString("en-GB", { month: "short", timeZone: "UTC" })}`;
}

// One line per use case plus the AIGP platform line (the hub scope).
export function CostEstimates({ useCaseRefs }: { useCaseRefs: string[] }) {
  return <SpaceBetween size="xs">
    <SpaceBetween size="xs" direction="horizontal"><Chip tone="info">estimate, list price</Chip></SpaceBetween>
    <Table items={[...useCaseRefs, "hub"]} trackBy={row => row} variant="embedded" wrapLines ariaLabels={{ tableLabel: "Estimated cost" }} columnDefinitions={[
      { id: "scope", header: "Use case", cell: row => row === "hub" ? "AIGP platform" : row },
      { id: "yesterday", header: "Yesterday", cell: row => <Estimate scopeRef={row} show="yesterday" /> },
      { id: "mtd", header: "MTD estimate", cell: row => <Estimate scopeRef={row} show="mtd" /> },
      { id: "ytd", header: "YTD estimate", cell: row => <Estimate scopeRef={row} show="ytd" /> },
      { id: "components", header: "Components", cell: row => <Estimate scopeRef={row} show="components" /> },
      { id: "as_of", header: "As of", cell: row => <Estimate scopeRef={row} show="as_of" /> },
    ]} />
  </SpaceBetween>;
}

// The estimate table over the native use cases; Controls in action and the Dashboard FinOps tab both show it.
export function EstimatedCost() {
  const plans = usePlans();
  return <ReadView query={plans}>{items => <CostEstimates useCaseRefs={items.map(refOf)} />}</ReadView>;
}

// The daily activity charts over the native use cases (Dashboard Use cases and Health tabs).
export function DailyActivityCharts() {
  const plans = usePlans();
  return <ReadView query={plans}>{items => <DailyActivity useCaseRefs={items.map(refOf)} />}</ReadView>;
}

// Controls in action: the use cases, cost against budget, Gateway targets, TPM and RPM and rollbacks, all live reads.
export function ControlsInAction() {
  const plans = usePlans();
  const targets = useQuery({ queryKey: ["execute-gateway-targets"], queryFn: execute.gatewayTargets });
  const rollbacks = useQuery({ queryKey: ["execute-rollbacks"], queryFn: execute.rollbacks });
  const items = plans.data?.status === "available" ? plans.data.data : null;
  const targetList = targets.data?.status === "available" && targets.data.data.status !== "unavailable" ? targets.data.data.targets : null;
  const rollbackList = rollbacks.data?.status === "available" ? rollbacks.data.data : null;
  const count = (list: unknown[] | null) => list ? String(list.length) : "Unknown";
  // A count the role may not read (403) says so, in the summary and the box badge alike.
  const counted = (list: unknown[] | null, error: unknown, unit = "") => denied(error) ? NOT_VISIBLE : `${count(list)}${unit}`;
  return <BoxedPage>
    <Summary><KpiStrip label="Controls in action summary">
      <Kpi label="Use cases on native enforcement" value={count(items)} />
      <Kpi label="Onboarded" value={items ? String(items.filter(item => item.onboarded_at).length) : "Unknown"} tone="ok" />
      <Kpi label="Rollbacks recorded" value={counted(rollbackList, rollbacks.error)} tone={rollbackList?.length ? "warn" : undefined} />
      <Kpi label="Gateway targets" value={counted(targetList, targets.error)} />
    </KpiStrip></Summary>
    <BoxSection title="Act" note="pause, drain, disable a tool or roll back">
    <NativeControls />
    </BoxSection>
    <BoxSection title="Watch" note="what the controls did">
    <Panel title="Cost and budget" chip={<Chip tone="info">YTD and MTD</Chip>} summary="Year to date and month to date estimated at list price from the hourly cost rollup, against the monthly budget in effect.">
      <ReadView query={plans}>{items => <Table items={items} trackBy={refOf} variant="embedded" ariaLabels={{ tableLabel: "Cost and budget" }}
        empty={<Empty>No use case runs on native enforcement.</Empty>} columnDefinitions={[
          { id: "use", header: "Use case", cell: refOf },
          { id: "ytd", header: "YTD cost", cell: item => <Cost useCaseRef={refOf(item)} show="ytd" /> },
          { id: "mtd", header: "MTD cost", cell: item => <Cost useCaseRef={refOf(item)} show="mtd" /> },
          { id: "budget", header: "Monthly budget", cell: item => <Budget useCaseRef={refOf(item)} /> },
          { id: "as_of", header: "As of", cell: item => <Cost useCaseRef={refOf(item)} show="as_of" /> },
        ]} />}</ReadView>
      <Box variant="h3" padding={{ top: "m" }}>Estimated cost</Box>
      <EstimatedCost />
    </Panel>
    <Panel title="Requests allowed and denied" chip={<Chip tone="info">Last 24 hours</Chip>} summary="Requests to each use case's target in the last 24 hours, one per request (its model call included): allowed when every AgentCore Policy decision allowed it, denied when one denied it; plus Gateway throttles. From the Gateway's spans in CloudWatch (aws/spans).">
      <ReadView query={plans}>{items => items.length ? <SpaceBetween size="m">{items.map(item => <div key={refOf(item)}><Box variant="h4">{refOf(item)}</Box><NativeMetrics useCaseRef={refOf(item)} /></div>)}</SpaceBetween>
        : <Empty>No use case runs on native enforcement.</Empty>}</ReadView>
    </Panel>
    <Panel title="Tokens and requests per minute" chip={<Chip tone="info">Last 15 minutes</Chip>} summary="Busiest minute of the last 15 against the live Gateway rate limit of the use case's caller client.">
      <ReadView query={plans}>{items => <Table items={items} trackBy={refOf} variant="embedded" ariaLabels={{ tableLabel: "Rate usage" }}
        empty={<Empty>No use case runs on native enforcement.</Empty>} columnDefinitions={[
          { id: "use", header: "Use case", cell: refOf },
          { id: "rate", header: "Usage against limit", cell: item => <Rates useCaseRef={refOf(item)} /> },
        ]} />}</ReadView>
    </Panel>
    </BoxSection>
    <BoxSection title="Gateway" note="targets and rollbacks">
    <Panel title="Gateway targets" tone="done" chip={<Chip tone={denied(targets.error) ? "neutral" : "ok"}>{counted(targetList, targets.error, " targets")}</Chip>} summary="Each Gateway target, the use case it serves and its status.">
      <ReadView query={targets}>{data => data.status === "unavailable" ? <Unavailable reason={data.reason ?? "The Gateway read is unavailable."} />
        : <Table items={data.targets} trackBy="target_id" variant="embedded" ariaLabels={{ tableLabel: "Gateway targets" }} header={<Box variant="small">Gateway <Ref value={data.gateway_ref} /></Box>}
          empty={<Empty>The Gateway has no targets.</Empty>} columnDefinitions={[
            { id: "name", header: "Target", cell: item => item.name },
            // A model route target serves the use cases approved on it.
            { id: "use", header: "Use case", cell: item => item.use_case_ref ?? (item.route_use_case_refs.length ? item.route_use_case_refs.join(", ")
              : item.name.startsWith("aigp-route-") ? "No use case yet" : "Unassigned") },
            { id: "status", header: "Status", cell: item => <Status value={item.status} /> },
          ]} />}</ReadView>
    </Panel>
    <Panel title="Rollbacks" tone="attention" chip={<Chip tone={rollbackList?.length ? "warn" : "neutral"}>{counted(rollbackList, rollbacks.error, " recorded")}</Chip>} summary="Each rollback, its versions, state and approved settings.">
      <ReadView query={rollbacks}>{items => <Table items={items} trackBy={item => `${item.use_case_ref}:${item.requested_at}`} variant="embedded" ariaLabels={{ tableLabel: "Rollbacks" }}
        empty={<Empty>No rollback is recorded.</Empty>} columnDefinitions={[
          { id: "use", header: "Use case", cell: item => item.use_case_ref },
          { id: "versions", header: "Versions", cell: item => `v${item.from_version} to v${item.to_version}` },
          { id: "state", header: "State", cell: item => <Status value={STATE[item.state]} /> },
          { id: "digest", header: "Approved settings", cell: item => <HashValue value={item.approved_digest} friendly={`Settings v${item.to_version}`} /> },
          { id: "at", header: "Requested", cell: item => recordedTime(item.requested_at) },
        ]} />}</ReadView>
    </Panel>
    </BoxSection>
  </BoxedPage>;
}

// Durable workflows: not built yet.
export function DurableComingSoon() {
  return <Container header={<Header variant="h1">Durable workflows</Header>}>
    <Box textAlign="center" padding={{ vertical: "xxl" }}><SpaceBetween size="xs">
      <Box variant="h2">Coming soon</Box>
      <Box color="text-body-secondary">Durable workflow queues, workers and runs for each use case will appear here.</Box>
    </SpaceBetween></Box>
  </Container>;
}

// Human review: pauses the platform set (policy violations or the monthly budget). Only the Control persona resumes.
export function AutomaticPauses() {
  const { principal } = useContext(UseCasesContext), client = useQueryClient();
  const canAct = execute.canResume(personasOf(principal?.console_roles, principal?.actions));
  const pauses = useQuery({ queryKey: ["automatic-pauses"], queryFn: execute.automaticPauses, refetchInterval: 30_000 });
  const resume = useMutation({ mutationFn: execute.resumePause, onSuccess: () => { void client.invalidateQueries({ queryKey: ["automatic-pauses"] }); } });
  const why = (item: Wire.AutomaticPause) => item.reason === "monthly-budget"
    ? `Monthly budget: ${usd(item.month_to_date_usd)} month to date against ${usd(item.monthly_budget_usd)}`
    : item.reason === "daily-spend-cap" ? `Daily spend cap: ${usd(item.today_usd)} today against ${usd(item.daily_cap_usd)}`
    : `Policy violations: ${item.violation_count ?? "Unknown"} in ${item.window_seconds === null ? "an unknown window" : `${item.window_seconds / 3600} h`}`;
  return <Container data-tone="attention" header={<Header variant="h2" description="The platform pauses a use case after too many policy violations or when it goes over its monthly budget or daily spend cap. It stays paused until Control resumes it.">Automatic pauses</Header>}>
    <SpaceBetween size="m">
      {!canAct && <Alert type="info">Only the Control persona can resume an automatic pause.</Alert>}
      <ErrorMessage error={resume.error} />
      <ReadView query={pauses}>{items => <Table items={items.filter(item => !item.resumed_at)} trackBy="override_ref" variant="embedded" wrapLines ariaLabels={{ tableLabel: "Automatic pauses" }}
        empty={<Empty>No use case is paused automatically.</Empty>} columnDefinitions={[
          { id: "use", header: "Use case", cell: item => item.use_case_ref },
          { id: "reason", header: "Reason", cell: why },
          { id: "since", header: "Paused", cell: item => recordedTime(item.paused_at) },
          { id: "resume", header: "Action", cell: item => <Button ariaLabel={`Resume ${item.use_case_ref}`} disabled={!canAct || resume.isPending}
            loading={resume.isPending && resume.variables === item.use_case_ref} onClick={() => resume.mutate(item.use_case_ref)}>Resume</Button> },
        ]} />}</ReadView>
    </SpaceBetween>
  </Container>;
}
