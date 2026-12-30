// Build: two tabs, "Your builds" and New build (owner decision 31, A39). A build is defined (name, owner, use case), then
// the tabs show the controls that apply from the layered control read (hub, spoke, use case), every control check the
// Controller will see (met, missing or unknown, with the Build Review agent's why note) and the catalogue record design,
// then Submit both artifacts sends the candidate with the required "UAT passed" tick once no check is missing. "New use
// case" creates the record and its Gateway caller client only; the executor's deploy creates keys and tables.
import { useContext, useEffect, useState } from "react";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import {
  Alert, Box, Button, Checkbox, ColumnLayout, Container, FormField, Header, Input, Modal, SegmentedControl, Select, SpaceBetween, StatusIndicator, Table, Tabs,
} from "@cloudscape-design/components";
import * as api from "./api";
import * as controller from "./controllerApi";
import type * as Wire from "./contracts.generated";
import { newUseCaseDraft } from "./controlBuildModel";
import { generationGroups } from "./useCaseModel";
import { ErrorMessage, Ref, Status, usePermission, useScope } from "./ui";
import { AssistantProposalReview } from "./AssistantReview";
import { AgentPanel, AgentPanelView, useAgentRun } from "./AgentPanel";
import { routeSource } from "./agentRun";
import * as native from "./nativeApi";
import { buildNeeds, proposedControls, registryStage, type NeedsText } from "./buildNeedsModel";
import { UseCasesContext } from "./UseCases";
import { EMPTY_ROUTE, ModelRoutePicker, modelRouteOf } from "./ModelRoutePicker";
import { BUILD_HELP, BuildField, BuildQ, STANDARD_GROUPS, templateTarget, useCaseIdOf } from "./buildHelp";
import { HashValue, actorLabel } from "./HashValue";
import "./OnboardBuild.css";
import { BoxSection, BoxedPage, Chip, Kpi, KpiStrip, Panel, Summary } from "./Boxes";

const NEW_USE_CASE = "new-use-case";
const shown = (value: unknown) => value === null || value === undefined ? "inherits" : typeof value === "string" ? value : JSON.stringify(value);
// The tab a control field belongs to: its first dotted segment ("model.max_tokens" -> "model").
const areaOf = (field: string) => field.includes(".") ? field.split(".")[0] : "general";
// A field nothing sets has no value in effect: unknown, flagged to fix, never treated as met.
const toFix = (item: Wire.ControlFieldLayers) => item.in_effect === null || item.in_effect === undefined;

// A39: two tabs, Your builds first and selected, then New build (it starts with the Use case select).
export function BuildPage() {
  const scope = useScope();
  const useCaseRef = scope.applicationRef ? native.useCaseRefOf(scope.applicationRef) : "";
  const items = useQuery({ queryKey: ["native-candidates", useCaseRef], queryFn: () => native.candidates(useCaseRef), enabled: Boolean(useCaseRef) });
  const count = items.data?.status === "available" ? items.data.data.length : 0;
  // Item 36: New generation opens New build pre-filled from the current generation.
  const [tab, setTab] = useState("builds"), [from, setFrom] = useState<Wire.UseCaseRecord>();
  return <SpaceBetween size="l">
    <Header variant="h1" description="Your builds. Define a build, check it against the controls that apply, then submit both artifacts.">Build</Header>
    <BoxedPage>
    <Summary><KpiStrip label="Build pipeline counts"><Kpi label="Builds submitted" value={!useCaseRef ? "–" : items.isLoading ? "…" : count} /></KpiStrip></Summary>
    <Tabs ariaLabel="Build" activeTabId={tab} onChange={({ detail }) => setTab(detail.activeTabId)} tabs={[
      { id: "builds", label: "Your builds", content: <SpaceBetween size="m"><UseCaseGenerations onNewGeneration={record => { setFrom(record); setTab("new"); }} /><PendingUseCases />{useCaseRef ? <NativeCandidates useCaseRef={useCaseRef} />
        : <Box color="text-body-secondary">Choose a use case to see its builds.</Box>}</SpaceBetween> },
      { id: "new", label: "New build", content: <BuildFlow from={from} /> },
    ]} />
    </BoxedPage>
  </SpaceBetween>;
}

// Item 36: use cases grouped by display name, one row per generation. Every change is a new generation (a new
// use-case id through Build > Control > Execute); Retire deletes an older generation's stack and keeps its record.
function UseCaseGenerations({ onNewGeneration }: { onNewGeneration: (record: Wire.UseCaseRecord) => void }) {
  const queryClient = useQueryClient();
  const records = useQuery({ queryKey: ["use-case-records"], queryFn: api.useCaseRecords });
  const groups = generationGroups(records.data ?? []);
  const [retiring, setRetiring] = useState<Wire.UseCaseRecord>();
  const retire = useMutation({ mutationFn: (record: Wire.UseCaseRecord) => native.retireGeneration(record.use_case.use_case_ref),
    onSuccess: () => { setRetiring(undefined); void queryClient.invalidateQueries({ queryKey: ["use-case-records"] }); } });
  if (!groups.length) return null;
  const tone = { current: "success", live: "info", retired: "stopped", pending: "pending" } as const;
  return <Panel title={<>Use cases and generations <span className="aigp-box-counter">({groups.length})</span></>} chip={<Chip tone="info">by name</Chip>}
    summary="Every change is a new generation with its own approval, controls, audit and cost">
    <SpaceBetween size="m">{groups.map(group => <Table key={group.name} variant="embedded" items={group.generations} trackBy={item => item.record.use_case.id}
      ariaLabels={{ tableLabel: `Generations of ${group.name}` }}
      header={<Header variant="h3" actions={group.current && <Button onClick={() => onNewGeneration(group.current!)}>New generation</Button>}>{group.name}</Header>}
      columnDefinitions={[
        { id: "id", header: "Use-case id", cell: item => <code>{item.record.use_case.id}</code> },
        { id: "version", header: "Record", cell: item => `v${item.record.version}` },
        { id: "status", header: "Status", cell: item => <StatusIndicator type={tone[item.status]}>{item.status}</StatusIndicator> },
        { id: "actions", header: "Actions", cell: item => item.status === "live"
          ? <Button variant="inline-link" ariaLabel={`Retire ${item.record.use_case.id}`} onClick={() => { retire.reset(); setRetiring(item.record); }}>Retire</Button> : null },
      ]} />)}</SpaceBetween>
    <Modal visible={Boolean(retiring)} onDismiss={() => setRetiring(undefined)} header={`Retire ${retiring?.use_case.id ?? ""}?`}
      footer={<Box float="right"><SpaceBetween direction="horizontal" size="xs"><Button variant="link" onClick={() => setRetiring(undefined)}>Cancel</Button>
        <Button variant="primary" loading={retire.isPending} onClick={() => retiring && retire.mutate(retiring)}>Delete stack and retire</Button></SpaceBetween></Box>}>
      <SpaceBetween size="s">
        <Box>This deletes the stack of {retiring?.use_case.id}. CloudFormation keeps only the resources its template retains (DeletionPolicy: Retain); everything else is deleted.</Box>
        <Box>The record stays, marked retired, with its approvals, audit and cost rows.</Box>
        <ErrorMessage error={retire.error} /></SpaceBetween>
    </Modal></Panel>;
}

// Item 22: a drafted use case shows in Your builds at once, as pending until its first build is approved.
function PendingUseCases() {
  const records = useQuery({ queryKey: ["use-case-records"], queryFn: api.useCaseRecords });
  const approved = new Set((records.data ?? []).filter(item => item.status === "approved").map(item => item.use_case.id));
  const rows = [...new Map((records.data ?? []).filter(item => item.status === "pending" && !approved.has(item.use_case.id))
    .map(item => [item.use_case.id, item])).values()];
  if (!rows.length) return null;
  return <Panel title={<>Pending use cases <span className="aigp-box-counter">({rows.length})</span></>} chip={<Chip tone="info">pending</Chip>}
    summary="Drafted, waiting for their first build">
    <Table items={rows} trackBy={item => item.use_case.id} variant="embedded" ariaLabels={{ tableLabel: "Pending use cases" }} columnDefinitions={[
      { id: "name", header: "Use case", cell: item => <>{item.use_case.display_name} v{item.version}</> },
      { id: "spoke", header: "Spoke", cell: item => <Ref value={item.use_case.spoke_ref ?? "none"} /> },
      { id: "status", header: "Status", cell: () => <StatusIndicator type="pending">pending: waiting for its first build</StatusIndicator> },
      { id: "at", header: "Drafted", cell: item => item.prepared_at },
    ]} /></Panel>;
}

// The use case's native candidates (both artifacts), as Build submitted them, newest first.
function NativeCandidates({ useCaseRef }: { useCaseRef: string }) {
  const items = useQuery({ queryKey: ["native-candidates", useCaseRef], queryFn: () => native.candidates(useCaseRef) });
  const rows = items.data?.status === "available" ? items.data.data : [];
  return <Panel title={<>Native candidates <span className="aigp-box-counter">({rows.length})</span></>}
    chip={<Chip tone={items.data?.status === "unavailable" ? "warn" : rows.length ? "ok" : "neutral"}>{items.data?.status === "unavailable" ? "unavailable" : `${rows.length} submitted`}</Chip>}
    summary="Both artifacts as Build submitted them, newest first">
    <Table items={rows} trackBy={item => item.settings_artifact.digest} loading={items.isLoading} variant="embedded"
    ariaLabels={{ tableLabel: "Native candidates" }}
    empty={<Box padding="m">{items.data?.status === "unavailable" ? items.data.reason : "No native candidate is submitted for this use case."}</Box>}
    columnDefinitions={[
      { id: "usecase", header: "Use case", cell: item => <Ref value={item.settings_artifact.use_case_ref} /> },
      { id: "settings", header: "Settings artifact", cell: item => <HashValue value={item.settings_artifact.digest} friendly="Settings artifact" /> },
      { id: "template", header: "Template", cell: item => <HashValue value={item.stack_artifact?.template_digest} friendly={item.stack_artifact ? "Template" : "none"} /> },
      { id: "by", header: "Submitted by", cell: item => <HashValue value={item.submitted_by_ref} friendly={item.submitted_by_name ?? actorLabel(item.submitted_by_ref)} /> },
      { id: "at", header: "Submitted", cell: item => item.submitted_at },
    ]} /></Panel>;
}

// The guided steps (item 22): a finished step collapses to its green done line and the next one opens.
const STEP_IDS = ["", "build-step-create", "build-step-define", "build-step-controls", "build-step-submit"];
const effect = (read: Wire.LayeredControlRead | undefined, field: string) => read?.fields.find(item => item.field === field);
const strings = (value: unknown) => Array.isArray(value) ? value.filter((item): item is string => typeof item === "string") : [];
const done = (text: string) => <span className="aigp-step-done">✓ {text}</span>;

function BuildFlow({ from }: { from?: Wire.UseCaseRecord }) {
  const queryClient = useQueryClient(), scope = useScope();
  // A Builder drafts a use-case record with build:edit; only the Controller's control:activate approves it.
  // The session's actions, not the selected scope's: a Builder with no use case yet still drafts the first one.
  const sessionActions = useContext(UseCasesContext).principal?.actions ?? [];
  const scopedSubmit = usePermission("build:submit-ci"), canDraftUseCase = ["build:edit", "control:draft", "*"].some(action => sessionActions.includes(action));
  const scopes = useQuery({ queryKey: ["scopes"], queryFn: api.scopes });
  const initialUseCase = scope.applicationRef;
  const [useCase, setUseCase] = useState(""), useCaseRef = useCase || initialUseCase || "";
  const records = useQuery({ queryKey: ["use-case-records"], queryFn: api.useCaseRecords });
  const record = (records.data ?? []).filter(item => item.use_case.application_ref === useCaseRef).at(-1);
  // A pending record has no scope yet, so no scoped grant: its drafter submits on the session's grant and the server
  // checks the drafter (use_case_registry.pending_build_permitted).
  const canSubmit = scopedSubmit || (record?.status === "pending" && ["build:submit-ci", "*"].some(action => sessionActions.includes(action)));
  const useCases = (scopes.data ?? []).filter(item => item.scope_type === "application" && !item.environment);
  // A record still pending (no scope yet): its drafter builds on it now; the Controller approves it with the candidate.
  const pending = [...new Map((records.data ?? []).filter(item => item.status === "pending"
    && !useCases.some(scope => scope.safe_ref === item.use_case.application_ref)).map(item => [item.use_case.application_ref, item])).values()];
  const nativeRef = useCaseRef && useCaseRef !== NEW_USE_CASE ? native.useCaseRefOf(useCaseRef) : "";
  const [active, setActive] = useState(useCaseRef && useCaseRef !== NEW_USE_CASE ? 2 : 1);
  useEffect(() => { if (active > 1) document.getElementById(STEP_IDS[active])?.scrollIntoView?.({ behavior: "smooth", block: "start" }); }, [active]);

  // Step 1, Create the use case (item 20): Spoke first, Name (the ID is made from it), Owner, Data classification,
  // Reason. The settings generator is the ID (only the old kit path read it); the groups come from the spoke.
  const [draft, setDraft] = useState({ name: "", id: "", owner: "", classification: "", environment: "", reason: "", clientId: "", spoke: "" });
  const set = (key: keyof typeof draft) => (value: string) => setDraft(previous => ({ ...previous, [key]: value }));
  // A new generation keeps the display name and takes a new id the user sets (item 36).
  const id = draft.id.trim() || (from ? "" : useCaseIdOf(draft.name));
  useEffect(() => {
    if (!from) return;
    setUseCase(NEW_USE_CASE); setActive(1);
    setDraft({ name: from.use_case.display_name, id: "", owner: from.use_case.owner_ref ?? "", reason: "",
      classification: (from.use_case.data_classification_ref ?? "").replace(/^classification:/, ""),
      environment: from.environments[0] ?? "", clientId: "", spoke: from.use_case.spoke_ref ?? "" });
  }, [from]);
  const spokes = useQuery({ queryKey: ["spokes"], queryFn: controller.spokes, enabled: useCase === NEW_USE_CASE });
  const spoke = (spokes.data ?? []).find(item => item.scope_ref === draft.spoke);
  const spokeOptions = (spokes.data ?? []).map(item => ({ label: `${item.display_name} (${item.scope_ref})`, value: item.scope_ref, description: `Under ${item.hub_scope_ref}` }));
  const spokeLayers = useQuery({ queryKey: ["control-layers", draft.spoke], queryFn: () => api.controlLayers(draft.spoke),
    enabled: useCase === NEW_USE_CASE && Boolean(draft.spoke), retry: false });
  const classifications = strings(effect(spokeLayers.data, "data.classifications")?.in_effect);
  // The stages are the hub's cd.ci_cd.cd_stages; the demo edition deploys its dev stage as the hub's environment.
  const stages = strings(effect(spokeLayers.data, "cd.ci_cd.cd_stages")?.in_effect), hubEnvironment = spoke?.hub_scope_ref.split(":")[1] ?? "";
  const mapped = Boolean(hubEnvironment) && !stages.includes(hubEnvironment);
  const environmentOptions = stages.map(stage => mapped ? (stage === "dev" ? { label: `dev (${hubEnvironment})`, value: hubEnvironment }
    : { label: stage, value: stage, disabled: true, description: "Not deployed in this edition" }) : { label: stage, value: stage });
  const groups = [...new Set([spoke?.group_name ?? "", ...STANDARD_GROUPS].filter(Boolean))];
  // One click: check the draft, have the Console create the Gateway caller client (once; a retry reuses it), save.
  const create = useMutation({ mutationFn: async () => {
    if (!draft.classification) throw new Error("Choose the data classification.");
    const owner = draft.owner.trim() && !draft.owner.trim().startsWith("owner:") ? `owner:${draft.owner.trim()}` : draft.owner;
    const fields = { id, displayName: draft.name, owner, classification: `classification:${draft.classification}`,
      generator: id, environment: draft.environment,
      group: groups.join(","), reason: draft.reason, spoke: draft.spoke };
    newUseCaseDraft({ ...fields, clientId: draft.clientId || "pending" });
    let clientId = draft.clientId;
    if (!clientId) {
      clientId = (await native.createGatewayClient({ use_case_id: id, environment: draft.environment.trim() })).client_id;
      setDraft(previous => ({ ...previous, clientId }));
    }
    return api.draftUseCase(newUseCaseDraft({ ...fields, clientId }));
  }, onSuccess: saved => {
    void queryClient.invalidateQueries({ queryKey: ["scopes"] }); void queryClient.invalidateQueries({ queryKey: ["use-case-records"] });
    setUseCase(saved.use_case.application_ref); setActive(2); // item 22: the page switches to the new pending use case
  } });

  // Step 2, Define the build: the route picks the model; Target and Tools come from the template; the limits are
  // pre-filled from the values in effect (spoke, else hub) and may only be tighter.
  const layers = useQuery({ queryKey: ["control-layers", nativeRef], queryFn: () => api.controlLayers(nativeRef),
    enabled: Boolean(nativeRef), retry: false });
  // Advisory: the registry search names the stage when it is known; an unknown stage still runs the search.
  const registryStageOf = registryStage(record?.environments ?? [], strings(effect(layers.data, "cd.ci_cd.cd_stages")?.in_effect));
  const [stackName, setStackName] = useState(""), [fileError, setFileError] = useState("");
  const [template, setTemplate] = useState<{ name: string; text: string; digest: string } | null>(null);
  const [parameters, setParameters] = useState<Wire.StackParameter[]>([]);
  const [code, setCode] = useState<File | null>(null), [documents, setDocuments] = useState<File[]>([]);
  // From S3: the API checks the kit folder against its manifest and copies the zip and documents into the bundle.
  const [source, setSource] = useState<"upload" | "s3">("upload"), [kitUri, setKitUri] = useState("");
  const [kit, setKit] = useState<Wire.KitImport | null>(null);
  const kitImport = useMutation({ mutationFn: () => native.kitImport({ use_case_ref: nativeRef, uri: kitUri.trim() }),
    onSuccess: async read => {
      setKit(read); setParameters(native.stackParameters(read.parameters_text));
      setTemplate({ name: read.template_name, text: read.template_text, digest: await native.definitionDigest(read.template_text) });
    } });
  const fromS3 = source === "s3";
  // Item 20: the build carries its kit and Runtime target, pre-filled from the record's defaults; From S3 takes the
  // commit from the kit folder URI (kits/<name>/<commit>/).
  const [build, setBuild] = useState({ repository: "", commit: "", path: "", runtimeTarget: "" });
  useEffect(() => {
    const defaults = record?.use_case.kit ? record.use_case : from?.use_case; // a new generation starts from the current one
    setBuild({ repository: defaults?.kit?.repository ?? "", commit: defaults?.kit?.commit ?? "",
      path: defaults?.kit?.path ?? "", runtimeTarget: record?.use_case.try_agent_target ?? from?.use_case.try_agent_target ?? "" });
  }, [record?.use_case.application_ref, record?.version]); // eslint-disable-line react-hooks/exhaustive-deps
  const uriCommit = /\/([0-9a-f]{40})\/$/.exec(kitUri.trim())?.[1];
  useEffect(() => { if (fromS3 && uriCommit) setBuild(previous => ({ ...previous, commit: uriCommit })); }, [fromS3, uriCommit]);
  const buildKit = { repository: build.repository.trim(), commit: build.commit.trim(), path: build.path.trim(), local_path: null };
  const buildField = (key: keyof typeof build) => <BuildField id={key}>
    <Input ariaLabel={BUILD_HELP[key].label} value={build[key]} onChange={({ detail }) => setBuild(previous => ({ ...previous, [key]: detail.value }))} /></BuildField>;
  const stack: Wire.UseCaseStackArtifactRef | null = template && stackName.trim() && nativeRef ? { schema_version: "aigp.console.use-case-stack-artifact.v1",
    use_case_ref: nativeRef, stack_name: stackName.trim(), template_ref: `template:${template.name}`, template_digest: template.digest } : null;
  const readFile = (kind: "template" | "parameters") => async (files: FileList | null) => {
    const file = files?.[0];
    setFileError("");
    if (!file) return;
    try {
      const text = await file.text();
      if (kind === "template") setTemplate({ name: file.name, text, digest: await native.definitionDigest(text) });
      else setParameters(native.stackParameters(text));
    } catch (error) { setFileError(error instanceof Error ? error.message : String(error)); }
  };
  const derived = template ? templateTarget(template.text) : null;
  const [route, setRoute] = useState(EMPTY_ROUTE);
  const routes = useQuery({ queryKey: ["model-routes"], queryFn: native.modelRoutes, retry: false });
  const routeModel = route.mode === "new" ? route.modelId
    : routes.data?.status === "available" ? routes.data.data.routes.find(item => item.route_ref === route.routeRef)?.model_id ?? "" : "";
  const LIMITS = [["maxTokens", "max_tokens"], ["rpm", "rate.rpm"], ["tpm", "rate.tpm"]] as const;
  const [limits, setLimits] = useState({ maxTokens: "", rpm: "", tpm: "" });
  useEffect(() => {
    if (!layers.data) return;
    setLimits(previous => Object.fromEntries(LIMITS.map(([key, field]) => {
      const value = effect(layers.data, field)?.in_effect;
      return [key, previous[key] || (typeof value === "number" ? String(value) : "")];
    })) as typeof previous);
  }, [layers.data]); // eslint-disable-line react-hooks/exhaustive-deps
  const needs: NeedsText = { tools: derived?.tools.join(",") ?? "", models: routeModel, target: derived?.target ?? "", modelTarget: "", ...limits };
  const looser = (key: keyof typeof limits, field: string) => {
    const cap = effect(layers.data, field)?.in_effect;
    return typeof cap === "number" && Number(limits[key]) > cap ? `Can only be tighter: the value in effect is ${cap}.` : undefined;
  };
  const parsed = buildNeeds(needs);
  const [proposedText, setProposedText] = useState(""), proposed = proposedControls(proposedText);
  const preview = useMutation({ mutationFn: () => {
    if (!parsed.needs) throw new Error(parsed.error);
    if (!proposed.controls) throw new Error(proposed.error);
    if (!stack) throw new Error("Name the stack and choose the CloudFormation template first.");
    return native.buildPreview(nativeRef, { ...parsed.needs, model_route: modelRouteOf(route) }, stack, proposed.controls, template?.text ?? null);
  } });
  const defined = Boolean(Object.values(build).every(item => item.trim()) && parsed.needs && stack && modelRouteOf(route) && (fromS3 ? kit : code && documents.length) && !LIMITS.some(([key, field]) => looser(key, field)));
  // The check on the draft, and the Build Review agent's why note per row (advisory: a failed run blocks nothing).
  const checked = preview.data?.status === "available" ? preview.data.data : null, check = checked?.check ?? null;
  const notesRun = useAgentRun(`build_review:${checked?.settings_artifact?.digest ?? ""}:${template?.digest ?? ""}`,
    routeSource(native.REVIEW_NOTES, native.previewRequest(nativeRef, { ...(parsed.needs ?? {}), model_route: modelRouteOf(route) } as native.BuildNeeds,
      stack, proposed.controls ?? {}, template?.text ?? null)), Boolean(check));
  const notes = check && notesRun.run?.phase === "done" && notesRun.run.proposal ? native.notesOf(notesRun.run.proposal.recommendations, check.rows.map(row => row.name)) : [];
  const submitBoth = useMutation({ mutationFn: () => {
    const rendered = preview.data?.status === "available" ? preview.data.data : null;
    if (!rendered?.settings_artifact || !rendered.stack_artifact) throw new Error("stack artifact missing: check the needs against the controls first.");
    return (async () => {
      // The bundle goes to the Console's bundle bucket first; the candidate pins the code's exact S3 version.
      const bundle = fromS3 ? kit?.bundle : await (async () => {
        if (!code || !documents.length) throw new Error("Choose the code zip and the documents first.");
        const urls = await native.bundleUploads({ use_case_ref: nativeRef, code_name: code.name, document_names: documents.map(item => item.name) });
        const version = await native.putFile(urls.code_url, code);
        if (!version) throw new Error("The code upload answered no S3 version.");
        for (const item of documents) await native.putFile(urls.document_urls[item.name], item);
        return { code_key: urls.code_key, code_version_id: version, documents_prefix: urls.documents_prefix };
      })();
      if (!bundle) throw new Error("Read the kit folder from S3 first.");
      return native.submitCandidate({ settings_artifact: rendered.settings_artifact!, stack_artifact: rendered.stack_artifact!,
        stack_template: template?.text ?? null, deploy_steps: [], stack_parameters: parameters, proposed_controls: proposed.controls ?? {},
        bundle, agent_notes: notes, kit: buildKit, runtime_target: build.runtimeTarget.trim() });
    })();
  } });
  // Submit stays off until the check ran and no row is missing (the same rule Control's approval applies).
  const bothReady = Boolean(checked?.settings_artifact && checked.stack_artifact && check?.passed);
  const [uatPassed, setUatPassed] = useState(false);
  const submitted = submitBoth.data?.status === "available";
  const text = (key: keyof typeof draft, description?: string) => <BuildField id={key} description={description}>
    <Input ariaLabel={BUILD_HELP[key].label} value={draft[key]} onChange={({ detail }) => set(key)(detail.value)} /></BuildField>;
  const readOnly = (key: string, value: string, description?: string) => <BuildField id={key} description={description}><Box><Ref value={value} /></Box></BuildField>;
  const useCaseOptions = [
    ...useCases.map(item => ({ label: item.display_name, value: item.safe_ref, description: item.safe_ref })),
    ...pending.map(item => ({ label: item.use_case.display_name, value: item.use_case.application_ref,
      description: `${item.use_case.application_ref} · pending: approved with its first candidate` })),
    ...(canDraftUseCase ? [{ label: "+ Create a new use case…", value: NEW_USE_CASE, description: "A use-case record the Controller approves" }] : []),
  ];

  return <SpaceBetween size="l">
    <AssistantProposalReview section="build" />
    <BoxSection title="New build" note="create, define, check, submit">
    <Panel id={STEP_IDS[1]} open={active === 1} title="1 · Create the use case" tone={record ? "done" : "act"}
      chip={<Chip tone={record ? "ok" : "warn"}>{record ? "done" : "to do"}</Chip>}
      summary={record ? done(`${record.use_case.display_name} v${record.version} ${record.status === "pending" ? "drafted" : "approved"}${record.use_case.gateway_client_id ? ` · client ${record.use_case.gateway_client_id.slice(0, 3)}…` : ""}`)
        : "5 fields · fixed for the life of the use case"}>
      <SpaceBetween size="m">
        <FormField label="Use case" description="Pick the use case to build, or create a new one.">
          <Select ariaLabel="Use case" selectedOption={useCaseOptions.find(item => item.value === useCaseRef) ?? null} placeholder="Select use case"
            options={useCaseOptions} onChange={({ detail }) => { const next = detail.selectedOption.value!; setUseCase(next); setActive(next === NEW_USE_CASE ? 1 : 2); }} /></FormField>
        {useCase === NEW_USE_CASE && !create.data && <ColumnLayout columns={2}>
          <SpaceBetween size="m">
            <BuildField id="spoke" description={spoke ? `Under ${spoke.hub_scope_ref}. Everything below follows from this spoke.` : "Choose it first: everything below follows from it."}>
              <Select ariaLabel="Spoke" selectedOption={spokeOptions.find(item => item.value === draft.spoke) ?? null} placeholder={spokes.isLoading ? "Loading spokes" : "Choose a spoke"}
                options={spokeOptions} empty="No spoke yet: the Controller creates one in Spoke controls." onChange={({ detail }) => set("spoke")(detail.selectedOption.value ?? "")} />
              <ErrorMessage error={spokes.error} /></BuildField>
            {text("name", "Give the use case a name.")}
            {from ? text("id", `The new generation's id, for example ${from.use_case.id}-g2.`) : readOnly("id", id || "made from the name")}
            {text("owner", "owner:<name>")}
            <BuildField id="classification" description="List owned by the hub (data.classifications). A spoke may only narrow it.">
              <Select ariaLabel="Data classification" selectedOption={draft.classification ? { label: draft.classification, value: draft.classification } : null}
                placeholder={!draft.spoke ? "Choose the spoke first" : spokeLayers.isLoading ? "Loading" : "Choose a classification"} options={classifications.map(value => ({ label: value, value }))}
                empty={spokeLayers.data ? "The hub control set has no data.classifications: the Controller saves it in Universal controls." : "Choose the spoke first."}
                onChange={({ detail }) => set("classification")(detail.selectedOption.value ?? "")} /></BuildField>
            {text("reason", "Say why this use case is needed.")}
          </SpaceBetween>
          <SpaceBetween size="m">
            <BuildField id="environment" description="A fixed stage from the hub's CD stages.">
              <Select ariaLabel="Environment" selectedOption={environmentOptions.find(item => item.value === draft.environment) ?? null}
                placeholder={!draft.spoke ? "Choose the spoke first" : "Choose a stage"} options={environmentOptions}
                empty={spokeLayers.data ? "The hub control set has no cd.ci_cd.cd_stages." : "Choose the spoke first."}
                onChange={({ detail }) => set("environment")(detail.selectedOption.value ?? "")} /></BuildField>
            <ErrorMessage error={spokeLayers.error} />
            {readOnly("groups", groups.join(", "))}
            {readOnly("clientId", draft.clientId || "made by the platform when the use case is created")}
          </SpaceBetween>
        </ColumnLayout>}
        {useCase === NEW_USE_CASE && !create.data && <>
          <ErrorMessage error={create.error} />
          <SpaceBetween direction="horizontal" size="s" alignItems="center">
            <Button variant="primary" loading={create.isPending} onClick={() => create.mutate()}>Create use case</Button>
            <Box variant="small" color="text-body-secondary">Creates {id || "the use case"} v1 as a pending draft. Nothing is deployed.</Box>
          </SpaceBetween></>}
        {create.data && <Alert type="success">Drafted {create.data.use_case.display_name} (version {create.data.version}). The Controller approves the record with your first candidate.</Alert>}
      </SpaceBetween>
    </Panel>

    {nativeRef && <Panel id={STEP_IDS[2]} open={active === 2} title="2 · Define the build" tone={active > 2 ? "done" : "act"}
      chip={<Chip tone={active > 2 ? "ok" : defined ? "info" : "warn"}>{active > 2 ? "done" : defined ? "ready" : "to do"}</Chip>}
      summary={active > 2 ? done(`build defined · ${route.mode === "new" ? "new route" : route.routeRef} · ${(template ? 1 : 0) + (parameters.length ? 1 : 0) + (fromS3 ? (kit ? 1 + kit.document_names.length : 0) : (code ? 1 : 0) + documents.length)} files`)
        : "model route, files and limits"}>
      <SpaceBetween size="m">
        <BuildField id="route" description="Routes the hub approved and the spoke allows."><ModelRoutePicker draft={route} onChange={setRoute} models={[]} /></BuildField>
        <ColumnLayout columns={2}>
          {buildField("repository")}{buildField("commit")}{buildField("path")}{buildField("runtimeTarget")}
          <BuildField id="stackName"><Input ariaLabel="Stack name" value={stackName} onChange={({ detail }) => setStackName(detail.value)} /></BuildField>
          <BuildField id="kitSource"><SegmentedControl label="Kit source" selectedId={source} onChange={({ detail }) => setSource(detail.selectedId as "upload" | "s3")}
            options={[{ id: "upload", text: "Upload files" }, { id: "s3", text: "From S3" }]} /></BuildField>
          {fromS3 ? <BuildField id="kitUri" errorText={kitImport.error instanceof Error ? kitImport.error.message : undefined}
            description={kit ? <>{kit.template_name} · <HashValue value={template?.digest} friendly="Template" /> · {parameters.length} parameters · {kit.code_name} · {kit.document_names.length} documents, each sha256 checked</> : "The kit folder with its manifest.json."}>
            <SpaceBetween direction="horizontal" size="xs">
              <Input ariaLabel="Kit folder S3 URI" placeholder="s3://<bucket>/kits/simple-rag/<commit>/" value={kitUri} onChange={({ detail }) => { setKitUri(detail.value); setKit(null); }} />
              <Button disabled={!kitUri.trim() || !nativeRef} loading={kitImport.isPending} onClick={() => kitImport.mutate()}>Read kit</Button>
            </SpaceBetween></BuildField>
          : <>
          <BuildField id="template" description={template ? <>{template.name} · <HashValue value={template.digest} friendly="Template" /></> : "YAML or JSON."}>
            <input type="file" aria-label="CloudFormation template" accept=".yaml,.yml,.json" onChange={event => { void readFile("template")(event.target.files); }} /></BuildField>
          <BuildField id="parameters" description={parameters.length ? `${parameters.length} parameters` : "JSON."}>
            <input type="file" aria-label="Stack parameters" accept=".json" onChange={event => { void readFile("parameters")(event.target.files); }} /></BuildField>
          <BuildField id="code" description={code ? `${code.name} · ${code.size} bytes` : "Uploaded at Submit."}>
            <input type="file" aria-label="Code zip" accept=".zip" onChange={event => setCode(event.target.files?.[0] ?? null)} /></BuildField>
          <BuildField id="documents" description={documents.length ? `${documents.length} documents` : "Uploaded at Submit."}>
            <input type="file" aria-label="Documents" multiple onChange={event => setDocuments([...(event.target.files ?? [])])} /></BuildField>
          </>}
        </ColumnLayout>
        {fileError && <Alert type="error">{fileError}</Alert>}
        <ColumnLayout columns={3}>
          {readOnly("target", derived?.target ?? "", template && !derived ? "The template has no GatewayTarget with a literal Name." : "Read from the template.")}
          {readOnly("tools", derived?.tools.join(", ") ?? "", "Read from the template.")}
          {readOnly("models", routeModel, "From the model route.")}
          {LIMITS.map(([key, field]) => {
            const item = effect(layers.data, field);
            return <BuildField key={key} id={key} errorText={looser(key, field)}
              description={item?.in_effect_level ? <>↓ from {item.in_effect_level.replace("-", " ")}. Can only be tighter.</> : "Can only be tighter than the value in effect."}>
              <Input ariaLabel={BUILD_HELP[key].label} inputMode="numeric" value={limits[key]} onChange={({ detail }) => setLimits({ ...limits, [key]: detail.value })} /></BuildField>;
          })}
        </ColumnLayout>
        {layers.error instanceof api.ApiError && <ErrorMessage error={layers.error} />}
        {derived && <AgentPanel agent="registry_search" purpose="Finds registry records (tools, models, MCP servers) that match what this build needs."
          inputKey={JSON.stringify([useCaseRef, registryStageOf, needs.tools, needs.models])}
          source={routeSource("/v1/registry/search", { persona: "build", scope_ref: useCaseRef,
            question: `${registryStageOf ? `Search the ${registryStageOf} stage. ` : ""}Find registry records for tools ${needs.tools} and models ${needs.models}.` })} />}
        <SpaceBetween direction="horizontal" size="s" alignItems="center">
          <Button variant="primary" disabled={!defined} onClick={() => { setActive(3); preview.mutate(); }}>Next</Button>
          {!defined && <Box variant="small" color="text-body-secondary">{parsed.error ?? "Choose a model route, the template, the code zip and the documents, and name the stack to go on."}</Box>}
        </SpaceBetween>
      </SpaceBetween>
    </Panel>}

    {nativeRef && <Panel id={STEP_IDS[3]} open={active === 3} title="3 · Controls that apply" tone={active > 3 ? "done" : undefined}
      chip={<Chip tone={check ? (check.passed ? "ok" : "err") : "neutral"}>{check ? (check.passed ? "all met" : `${check.rows.filter(row => row.outcome !== "PASS").length} not met`) : "not checked"}</Chip>}
      summary={active > 3 && check?.passed ? done("all controls met") : "Hub values apply to every build; the spoke and the use case may only tighten them."}>
      <SpaceBetween size="m">
      {derived && <Box variant="small">Tools this use case declares (from its template): <code>{derived.tools.join(", ")}</code></Box>}
      <Tabs ariaLabel="Controls that apply" tabs={[
        { id: "checks", label: check ? `Control checks (${check.rows.filter(row => row.outcome !== "PASS").length} not met)` : "Control checks",
          content: <SpaceBetween size="m">
            {check ? <ControlChecks check={check} notes={notes} /> : preview.isPending ? <StatusIndicator type="loading">Checking</StatusIndicator>
              : <Box color="text-body-secondary">Define the build, then Next runs the check. Nothing is shown as met.</Box>}
            {check && <AgentPanelView agent="build_review" purpose="Notes why each check is met, missing or unknown. It proposes only; the check result decides."
              run={notesRun.run} retry={notesRun.retry} />}
          </SpaceBetween> },
        { id: "layers", label: "Layered values", content: <ControlsThatApply query={layers} useCaseRef={nativeRef} /> },
        { id: "rendered", label: preview.data?.status === "available" && preview.data.data.conflicts.length ? `Rendered Cedar (${preview.data.data.conflicts.length} conflicts)` : "Rendered Cedar",
          content: <SpaceBetween size="m">
            {parsed.error && <Alert type="warning">{parsed.error}</Alert>}
            <BuildField id="proposed" errorText={proposed.error}>
              <Input value={proposedText} onChange={({ detail }) => setProposedText(detail.value)} ariaLabel="Proposed use-case control values" />
            </BuildField>
            <div><Button disabled={!nativeRef || !parsed.needs || !proposed.controls || !stack} loading={preview.isPending} onClick={() => preview.mutate()}>Check needs against the controls</Button></div>
            <ErrorMessage error={preview.error} />
            {preview.data && <RenderedPreview read={preview.data} />}
            {preview.data?.status === "available" && preview.data.data.settings_artifact && <AgentPanel agent="contradiction_check" purpose="Explains each conflict and suggests a need that fits the controls."
              inputKey={preview.data.data.settings_artifact.digest}
              source={routeSource("/v1/control/drafts/contradiction-check", { persona: "build", scope_ref: useCaseRef,
                question: `Explain these conflicts for ${useCaseRef}: ${JSON.stringify(preview.data.data.conflicts)}` })} />}
          </SpaceBetween> },
      ]} />
      <SpaceBetween direction="horizontal" size="s" alignItems="center">
        <Button onClick={() => setActive(2)}>Back</Button>
        <Button variant="primary" disabled={!bothReady} onClick={() => setActive(4)}>Next</Button>
        {!bothReady && <Box variant="small" color="text-body-secondary">Submit stays off while a check is missing.</Box>}
      </SpaceBetween>
      </SpaceBetween>
    </Panel>}

    {nativeRef && <Panel title="Catalogue record design" chip={<Chip tone={!checked?.record_design.length ? "neutral" : checked.record_design.every(item => item.status === "met") ? "ok" : "err"}>
      {checked?.record_design.length ? `${checked.record_design.filter(item => item.status === "met").length} of ${checked.record_design.length} met` : "not checked"}</Chip>}
      summary="What this use case's catalogue record must look like, from Control's Registry box and the registry schema, checked against the current draft.">
      <SpaceBetween size="s">
        <Alert type="info">What this checks: the approval check runs the same rules; Control approves only when every item is met.</Alert>
        {checked?.record_design.length ? <Table variant="embedded" wrapLines items={checked.record_design} trackBy="rule" ariaLabels={{ tableLabel: "Catalogue record design" }} columnDefinitions={[
          { id: "rule", header: "Rule", cell: item => item.rule },
          { id: "required", header: "Required", cell: item => <code>{item.required}</code> },
          { id: "draft", header: "In the draft", cell: item => item.in_draft || "–" },
          { id: "result", header: "Result", cell: item => <StatusIndicator type={item.status === "met" ? "success" : item.status === "missing" ? "error" : "warning"}>{item.status}</StatusIndicator> },
        ]} /> : <Box color="text-body-secondary">Define the build, then Next runs the check.</Box>}
      </SpaceBetween>
    </Panel>}

    {nativeRef && <Panel id={STEP_IDS[4]} open={active === 4} title="4 · Submit" tone={submitted ? "done" : "act"}
      chip={<Chip tone={submitted ? "ok" : bothReady ? "info" : "neutral"}>{submitted ? "submitted" : bothReady ? "ready" : "waiting"}</Chip>}
      summary={submitted ? done("submitted · waiting for Control") : "Submits the settings artifact and the CloudFormation template together; the candidate waits in Candidate reviews."}>
      <SpaceBetween size="m">
        <Checkbox checked={uatPassed} onChange={({ detail }) => setUatPassed(detail.checked)} description="Required. UAT is your job before you submit.">UAT passed <BuildQ id="uat" /></Checkbox>
        {!canSubmit && <Alert type="info">Submitting needs the Build submit grant.</Alert>}
        <SpaceBetween direction="horizontal" size="s">
          <Button onClick={() => setActive(3)}>Back</Button>
          <Button variant="primary" disabled={!canSubmit || !uatPassed || !bothReady || submitBoth.isPending} loading={submitBoth.isPending} onClick={() => submitBoth.mutate()}>Submit both artifacts</Button>
        </SpaceBetween>
        {!bothReady && <Box variant="small" color="text-body-secondary">{check && !check.passed
          ? `Submit stays off while a control check is missing: ${check.rows.filter(row => row.outcome === "FAIL").map(row => row.name).join(", ")}.`
          : "Submit both artifacts needs the settings artifact, the stack artifact and the control checks from step 3."}</Box>}
        <ErrorMessage error={submitBoth.error} />
        {submitBoth.data?.status === "unavailable" && <Alert type="info" header="Submit both artifacts unavailable">{submitBoth.data.reason}</Alert>}
        {submitBoth.data?.status === "available" && <Alert type="success" header="Candidate submitted"><HashValue value={submitBoth.data.data.settings_artifact.digest} friendly="Settings artifact" /> and <HashValue value={submitBoth.data.data.stack_artifact?.template_digest} friendly="Template" />. It waits in Candidate reviews.</Alert>}
      </SpaceBetween>
    </Panel>}
    </BoxSection>
  </SpaceBetween>;
}

// Every control check the Controller will see (native_settings.check), with the level that set the value and the
// Build Review agent's why note. UNKNOWN is never shown as met.
const RESULT = { PASS: ["success", "met"], FAIL: ["error", "missing"], UNKNOWN: ["warning", "unknown"] } as const;
function ControlChecks({ check, notes }: { check: Wire.NativeCandidateCheck; notes: Wire.CheckNote[] }) {
  return <Table variant="embedded" wrapLines items={[...check.rows]} trackBy="name" ariaLabels={{ tableLabel: "Control checks" }} columnDefinitions={[
    { id: "name", header: "Check", cell: item => <code>{item.name}</code> },
    { id: "result", header: "Result", cell: item => <StatusIndicator type={RESULT[item.outcome][0]}>{RESULT[item.outcome][1]}</StatusIndicator> },
    { id: "level", header: "Set by", cell: item => item.level ?? "platform rule" },
    { id: "why", header: "Why", cell: item => item.detail },
    { id: "note", header: "Agent note", cell: item => notes.find(note => note.row === item.name)?.note ?? "–" },
  ]} />;
}

function ControlsThatApply({ query, useCaseRef }: { query: { data?: Wire.LayeredControlRead; error: unknown; isLoading: boolean }; useCaseRef: string }) {
  if (!useCaseRef) return <Box color="text-body-secondary">Choose a use case to see the controls that apply.</Box>;
  if (query.error instanceof api.ApiError && query.error.status === 404)
    return <Alert type="warning" header="Controls that apply are unavailable">{query.error.message} Nothing is shown as met.</Alert>;
  if (query.error) return <ErrorMessage error={query.error} />;
  if (!query.data) return <StatusIndicator type="loading">Loading the controls that apply</StatusIndicator>;
  const layers = query.data, areas = [...new Set(layers.fields.map(item => areaOf(item.field)))];
  return <SpaceBetween size="m">
    <div className="onboard-inherit" role="list" aria-label="How the controls inherit">
      <div role="listitem" className="onboard-inherit-node hub"><b>Hub</b><Ref value={layers.hub ? `${layers.hub.scope_ref} v${layers.hub.version}` : "hub (no control set saved)"} /></div>
      <span className="onboard-inherit-arrow" aria-hidden="true">→ tightens</span>
      <div role="listitem" className="onboard-inherit-node spoke"><b>Spoke</b><Ref value={layers.spoke ? `${layers.spoke.scope_ref} v${layers.spoke.version}` : `${layers.spoke_ref} (inherits the hub)`} /></div>
      <span className="onboard-inherit-arrow" aria-hidden="true">→ tightens</span>
      <div role="listitem" className="onboard-inherit-node usecase"><b>Use case</b><Ref value={layers.use_case ? `${layers.use_case.scope_ref} v${layers.use_case.version}` : `${layers.use_case_ref} (inherits)`} /></div>
    </div>
    {areas.length === 0 ? <Box>No control fields are set.</Box> : <Tabs ariaLabel="Build areas" tabs={areas.map(area => {
      const rows = layers.fields.filter(item => areaOf(item.field) === area), fix = rows.filter(toFix).length;
      return { id: area, label: fix ? `${area} (${fix} to fix)` : area, content: <Table variant="embedded" items={rows} trackBy="field"
        ariaLabels={{ tableLabel: `Controls that apply: ${area}` }} columnDefinitions={[
          { id: "field", header: "Control", cell: item => item.field },
          { id: "hub", header: "Hub", cell: item => shown(item.hub) },
          { id: "spoke", header: "Spoke", cell: item => shown(item.spoke) },
          { id: "useCase", header: "Use case", cell: item => shown(item.use_case) },
          { id: "effect", header: "In effect", cell: item => toFix(item)
            ? <StatusIndicator type="warning">unknown: not set at any level, fix before submit</StatusIndicator>
            : <StatusIndicator type="success">{`${shown(item.in_effect)} (from ${item.in_effect_level})`}</StatusIndicator> },
        ]} /> };
    })} />}
  </SpaceBetween>;
}

// The two artifacts a build becomes (settings artifact and CloudFormation template, each by digest), the Cedar and
// rate entries the settings artifact holds, and each hub or spoke forbid or cap that would deny a declared need.
export function RenderedPreview({ read }: { read: Awaited<ReturnType<typeof native.buildPreview>> }) {
  if (read.status === "unavailable") return <Alert type="info" header="Rendered Cedar unavailable">{read.reason} Nothing is shown as met.</Alert>;
  const { settings_artifact: settings, stack_artifact: stack, conflicts } = read.data;
  if (!settings) return <Alert type="warning" header="The settings artifact cannot render yet">{read.data.reason ?? "The server gave no reason."} Nothing is shown as met.</Alert>;
  return <SpaceBetween size="m">
    <Container data-tone="done" header={<Header variant="h3" description="Submit packages both; the approval names both digests.">Candidate artifacts</Header>}>
      <ColumnLayout columns={2}>
        <div><Box variant="awsui-key-label">Settings artifact</Box><HashValue value={settings.digest} friendly="Settings artifact" /></div>
        <div><Box variant="awsui-key-label">CloudFormation template</Box>{stack ? <><HashValue value={stack.template_digest} friendly="Template" /> <code>{stack.stack_name}</code></> : <Box color="text-status-inactive">Packaged at Submit</Box>}</div>
      </ColumnLayout>
    </Container>
    {conflicts.length ? <Table variant="embedded" wrapLines items={conflicts} trackBy="policy_name" ariaLabels={{ tableLabel: "Conflicts" }} columnDefinitions={[
      { id: "need", header: "Need", cell: item => <code>{item.need}</code> },
      { id: "level", header: "Level", cell: item => item.level },
      { id: "policy", header: "Denied by", cell: item => <code>{item.policy_name}</code> },
      { id: "reason", header: "Why", cell: item => <StatusIndicator type="error">{item.reason}</StatusIndicator> },
    ]} /> : <StatusIndicator type="success">No hub or spoke forbid or cap denies a declared need.</StatusIndicator>}
    <Box variant="small" color="text-body-secondary">Preview: these policies are rendered from the build's needs and the hub and spoke controls. Nothing is on the policy engine yet: after approval of the artifact digests, Execute's settings run writes them, and Check it's live reads their live status.</Box>
    <Table variant="embedded" wrapLines items={[...settings.cedar_policies, ...settings.guardrail_rules]} trackBy="name" ariaLabels={{ tableLabel: "Rendered Cedar" }}
      empty={<Box>No Cedar rendered.</Box>} columnDefinitions={[
        { id: "name", header: "Policy", cell: item => <code>{item.name}</code> },
        { id: "mode", header: "Status", cell: () => <StatusIndicator type="pending">Will be written at deploy</StatusIndicator> },
        { id: "cedar", header: "Cedar", cell: item => <pre className="universal-code">{item.definition}</pre> },
      ]} />
    <Table variant="embedded" wrapLines items={settings.rate_limits} trackBy="name" ariaLabels={{ tableLabel: "Rendered rate limits" }}
      empty={<Box>No rate limit rendered.</Box>} columnDefinitions={[
        { id: "name", header: "Rate limit", cell: item => <code>{item.name}</code> },
        { id: "keys", header: "Keyed on", cell: item => item.dimension_keys.join(", ") },
        { id: "entries", header: "Entries", cell: item => item.entries.map(entry => `${entry.values.join("/")}: ${entry.limit} ${entry.metric} per ${entry.period_seconds} s`).join("; ") },
      ]} />
  </SpaceBetween>;
}
