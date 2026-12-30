// Control page (roadmap 2.B): control boxes that collapse to chips, per-control layered panels (hub, spoke, use case,
// in effect) from GET /v1/control/layers, and the Edit (one screen for every box at a level) and Define flows that save a control-set version
// through POST /v1/control/control-sets. A save never creates a hub version and needs no second approval.
import { useState, type ReactNode } from "react";
import { useSearchParams } from "react-router-dom";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { Alert, Badge, Box, Button, Container, FormField, Header, Input, Modal, Popover, SegmentedControl, Select, SpaceBetween, Spinner, StatusIndicator, Table, Textarea } from "@cloudscape-design/components";
import "./ControlBuild.css";
import "./UniversalControls.css";
import { HashValue } from "./HashValue";
import { ApiError, useCaseRecords } from "./api";
import * as controller from "./controllerApi";
import type * as Wire from "./contracts.generated";
import { CONTROL_CAPABILITIES } from "./controlBuildModel";
import { changes, controlOf, controlSetSave, fieldsOf, isSet, notInEffect, show, valueAt, type Level } from "./controlLayersModel";
import { platformCatalog } from "./platformCatalog";
import { ErrorMessage, usePermission, useScope } from "./ui";
import { AgentPanel } from "./AgentPanel";
import { useSessionPermission } from "./UseCases";
import { routeSource } from "./agentRun";
import { BoxSection, Chip, Panel, RowActions, Summary } from "./Boxes";
import { ADD, BANNER, GROUPS, RECIPES, REVIEWED, helpOf, labelOf } from "./controlHelp";
import { useSettingsChanges } from "./NativeViews";
import * as native from "./nativeApi";
import { identitySummary } from "./adminApi";

type ControlBox = { id: string; title: string; path?: string; spine?: boolean; group: string };
// The boxes: the catalogue's control capabilities, then the enterprise spines (the catalogue's control_plane entries).
const SPINE_TITLE: Record<string, string> = { routing: "Routing and models" };
const SPINE_ICON: Record<string, string> = { gateway: "M3 12h18M12 3v18M7 7l10 10M17 7 7 17", registry: "M4 4h16v4H4V4ZM4 10h16v4H4v-4ZM4 16h16v4H4v-4Z",
  routing: "M4 6h6l4 6h6M14 12l-4 6H4M17 9l3 3-3 3" };
// The four categories, in page order, with their colour key in PlaneTheme.css (--aigp-cat-<key>). Health sits with
// operations (owner mock); the spines are Platform.
const CATEGORIES = [{ title: "Access and safety", key: "access" }, { title: "Knowledge and operations", key: "ops" },
  { title: "Delivery and visibility", key: "delivery" }, { title: "Platform", key: "platform" }] as const;
const groupOf = (item: { id: string; group: string }) => item.id === "health" ? "Knowledge and operations" : item.group;
const boxes: ControlBox[] = [...CONTROL_CAPABILITIES.map(item => ({ id: item.id, title: item.title, path: item.path, group: groupOf(item) })),
  ...platformCatalog.filter(entry => entry.domain === "control_plane").map(entry => ({ id: entry.name, title: SPINE_TITLE[entry.name] ?? entry.name[0].toUpperCase() + entry.name.slice(1),
    path: SPINE_ICON[entry.name], spine: true, group: "Platform" }))];
const inCategory = (title: string) => boxes.filter(box => box.group === title);
const catKey = (box: ControlBox) => CATEGORIES.find(item => item.title === box.group)?.key ?? "platform";
// The deployment edition is read only in Owner > Settings (A9); the Controller still edits it here, in the hub editor.
const editorBoxes: ControlBox[] = [...boxes, { id: "edition", title: "Deployment edition (Owner > Settings shows it)", group: "Platform" }];
const EFFECT = "Applies at runtime within the store's refresh; no deploy and no hub version.";

// A missing route (404) is the typed unavailable state: the reason, never sample or zero values.
export function Unavailable({ error, what }: { error: unknown; what: string }) {
  if (error instanceof ApiError && error.status === 404) return <Alert type="warning" header={`${what} unavailable`}>{error.message} No values are shown.</Alert>;
  return <ErrorMessage error={error} />;
}
const useLayers = (scope: string, control?: string) => useQuery({ queryKey: ["control-layers", scope, control ?? ""], queryFn: () => controller.controlLayers(scope, control), enabled: Boolean(scope), retry: false });
function useSave(onSaved: (version: Wire.ControlSetSaved) => void) {
  const client = useQueryClient();
  return useMutation({ mutationFn: controller.saveControlSet, onSuccess: version => {
    onSaved(version);
    void client.invalidateQueries({ queryKey: ["control-layers"] }); void client.invalidateQueries({ queryKey: ["control-set-history"] });
    void client.invalidateQueries({ queryKey: ["native-settings"] });
  } });
}
const Icon = ({ path }: { path: string }) => <svg className="capability-icon" aria-hidden="true" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="1.7" strokeLinecap="round" strokeLinejoin="round"><path d={path} /></svg>;
const head = (version?: Wire.ControlSetVersion | null) => version ? `control set v${version.version}` : "no control set saved";
const cell = (value: unknown, fallback = "—") => isSet(value) ? <code>{show(value)}</code> : <Box color="text-status-inactive">{fallback}</Box>;

// Saved and refused results, shared by every save flow. A refusal is the store's own reason (for example a looser value).
function SaveResult({ save }: { save: ReturnType<typeof useSave> }) {
  if (save.data) return <Saved saved={save.data} />;
  if (save.error) return <Alert type="error" header="Refused">{save.error.message}</Alert>;
  return null;
}
// The saved version and each use case's result; on the page (dismissible) once the editor closes (item 16).
function Saved({ saved, onDismiss }: { saved: Wire.ControlSetSaved; onDismiss?: () => void }) {
  return <SpaceBetween size="xs">
    <Alert type="success" dismissible={Boolean(onDismiss)} onDismiss={onDismiss} i18nStrings={{ dismissAriaLabel: "Dismiss saved result" }} header={`Saved as ${saved.level} control set v${saved.version}`}>Audited as <HashValue value={saved.audit_ref} friendly="Audit record" />, <HashValue value={saved.signature_ref} friendly="Signed" />. The save is the approval: each use case under it is applied as the executor.</Alert>
    {saved.applied.map(item => <Alert key={item.use_case_ref} type={item.outcome === "not applied" ? "error" : "info"} header={`${item.use_case_ref}: ${item.outcome}`}>
      {item.reason ?? (item.settings_artifact_digest ? <><HashValue value={item.settings_artifact_digest} friendly="New settings artifact" />; Live on the Gateway reads it back.</> : "Its settings already match.")}</Alert>)}
  </SpaceBetween>;
}

function LayerTable({ fields, level, edits, onEdit }: { fields: Wire.ControlFieldLayers[]; level: Level; edits?: Record<string, string>; onEdit?: (field: string, text: string) => void }) {
  const own = (item: Wire.ControlFieldLayers) => onEdit && (level === "hub" || item.tightenable)
    ? <Input ariaLabel={`${item.field} ${level} value`} value={edits?.[item.field] ?? show(valueAt(item, level))} placeholder="inherits" onChange={({ detail }) => onEdit(item.field, detail.value)} />
    : cell(valueAt(item, level), "hub only");
  return <Table variant="embedded" wrapLines items={fields} trackBy="field" empty={<Box>No fields for this control in the store.</Box>} columnDefinitions={[
    { id: "field", header: "Field", cell: item => <code>{item.field}</code> },
    { id: "hub", header: "Hub", cell: item => level === "hub" && onEdit ? own(item) : cell(item.hub, "not set") },
    { id: "spoke", header: "Spoke", cell: item => level === "spoke" && onEdit ? own(item) : cell(item.spoke, "inherits") },
    { id: "use-case", header: "Use case", cell: item => level === "use-case" && onEdit ? own(item) : cell(item.use_case, "inherits") },
    { id: "effect", header: "In effect", cell: item => <>{cell(item.in_effect, "unknown")} {item.in_effect_level && <Badge color={item.in_effect_level === "hub" ? "grey" : "blue"}>{item.in_effect_level}</Badge>}
      {(["spoke", "use-case"] as const).some(at => notInEffect(item, at)) && <> <Badge color="red">refused: looser than the hub</Badge></>}</> },
  ]} />;
}

// Edit: one screen for every control box at one level (hub, or spoke and use case tighten-only over the hub). One Save is
// one control-set version of that level, carrying every box's edits; the store validates, signs, audits and refuses
// looser values with its rule. The opened box is listed first.
function LevelEdit({ read, initial, hub, onClose, onSaved, preset, only }: { read: Wire.LayeredControlRead; initial: string; hub: boolean; onClose: () => void; onSaved: (saved: Wire.ControlSetSaved) => void; preset?: Record<string, string>; only?: string[] }) {
  const [level, setLevel] = useState<Level>(hub ? "hub" : "spoke"), [edits, setEdits] = useState<Record<string, string>>(preset ?? {}), [reason, setReason] = useState("");
  const save = useSave(saved => { onSaved(saved); onClose(); }), diff = changes(read.fields, level, edits);
  const current = level === "hub" ? read.hub : level === "spoke" ? read.spoke : read.use_case, next = (current?.version ?? 0) + 1;
  const shown = editorBoxes.filter(item => item.id === initial || (!only && read.fields.some(field => controlOf(field.field) === item.id))).sort((a, b) => Number(b.id === initial) - Number(a.id === initial));
  // A14: at a spoke, a picker of this control's tightenable fields; the table shows the picked one.
  const [picked, setPicked] = useState(only?.length === 1 ? only[0] : "");
  const offered = (items: Wire.ControlFieldLayers[]) => only ? items.filter(item => only.includes(item.field) && (only.length === 1 || item.field === picked)) : items;
  return <Modal visible size="max" onDismiss={onClose} header={hub ? "Edit hub controls" : `Edit ${level} values`} footer={<Box float="right"><SpaceBetween direction="horizontal" size="xs">
    <Button variant="link" onClick={onClose}>{save.data ? "Close" : "Cancel"}</Button>
    <Button variant="primary" loading={save.isPending} disabled={!diff.length || !reason.trim() || Boolean(save.data)} onClick={() => save.mutate(controlSetSave(read, level, edits, reason))}>Save</Button></SpaceBetween></Box>}>
    <SpaceBetween size="m">
      {hub ? <Box>Saving creates hub control set v{next}. {EFFECT}</Box>
      : <><SegmentedControl label="Level" selectedId={level} onChange={({ detail }) => { setLevel(detail.selectedId as Level); setEdits({}); }}
          options={[{ id: "spoke", text: `Spoke (${read.spoke_ref})` }, ...(read.use_case_ref.startsWith("use-case:") ? [{ id: "use-case", text: `Use case (${read.use_case_ref})` }] : [])]} />
        <Box>Hub values are read-only. This level may only tighten them; a looser value is refused with its rule.</Box></>}
      {only && only.length > 1 && <FormField label="Field to tighten" description="Only the fields a spoke or use case may tighten.">
        <Select ariaLabel="Field to tighten" selectedOption={picked ? { label: labelOf(picked), value: picked, description: picked } : null} placeholder="Choose a field"
          options={only.map(field => ({ label: labelOf(field), value: field, description: field }))} onChange={({ detail }) => setPicked(detail.selectedOption.value ?? "")} /></FormField>}
      {only && !only.length && <Alert type="info">This control has no field a spoke or use case may tighten.</Alert>}
      <Box variant="small">Values are JSON (numbers, true or false, lists) or plain text. Empty clears the {level} value.</Box>
      {shown.map(item => <Container key={item.id} header={<Header variant="h3">{item.title}</Header>}>
        <LayerTable fields={offered(fieldsOf(read.fields, item.id))} level={level} edits={edits} onEdit={(field, text) => setEdits(previous => ({ ...previous, [field]: text }))} /></Container>)}
      <FormField label="Reason" errorText={!reason.trim() ? "A reason is required." : undefined}><Textarea value={reason} onChange={({ detail }) => setReason(detail.value)} /></FormField>
      <Box>{diff.length} change(s) · saves {level} control set v{next} (audited) · no second approval.</Box>
      <SaveResult save={save} />
      <EditAgents key={level} read={read} control={initial} level={level} diff={diff} />
    </SpaceBetween>
  </Modal>;
}

// The edit screen's two agents, in order and only on request (item 15): Policy Drafting is offered when the screen
// opens and proposes tighter values when asked (never saved); Contradiction Check is offered once a value has changed
// and checks the edits as they were when pressed. Both read the control-set layers; the save check still decides.
function EditAgents({ read, control, level, diff }: { read: Wire.LayeredControlRead; control: string; level: Level; diff: unknown[] }) {
  const scope = level === "hub" ? "hub" : level === "spoke" ? read.spoke_ref : read.use_case_ref, edits = JSON.stringify(diff);
  const [drafting, setDrafting] = useState(false), [checked, setChecked] = useState("");
  const ask = (path: string, question: string) => routeSource(path, { persona: "control", scope_ref: read.use_case_ref, question });
  return <SpaceBetween size="s">
    {drafting ? <AgentPanel agent="policy_drafting" purpose={`Proposes ${level} values for ${control}; a proposal only, nothing is saved.`} inputKey={JSON.stringify([scope, control])}
      source={ask("/v1/control/policy-drafting", `Propose ${level} values for the ${control} fields on ${scope}. Edits so far: ${edits}`)} />
    : <Box>Need help choosing values? <Button onClick={() => setDrafting(true)}>Ask the drafting agent</Button></Box>}
    {diff.length > 0 && checked !== edits && <Box><Button onClick={() => setChecked(edits)}>Check my changes for contradictions</Button></Box>}
    {checked && <AgentPanel agent="contradiction_check" purpose="Flags edits that contradict the hub, the tighten-only rule or each other." inputKey={JSON.stringify([scope, control, checked])}
      source={ask("/v1/control/drafts/contradiction-check", `Check these ${level} edits on ${scope} for contradictions with the hub values, the tightenable flags and each other: ${checked}`)} />}
  </SpaceBetween>;
}

// Define: a new field on a control at one level, saved as the next control-set version of that level.
function DefineForm({ read, control, level, onClose, onSaved }: { read: Wire.LayeredControlRead; control: string; level: Level; onClose: () => void; onSaved: (saved: Wire.ControlSetSaved) => void }) {
  const [name, setName] = useState(""), [value, setValue] = useState(""), [reason, setReason] = useState("");
  const save = useSave(saved => { onSaved(saved); onClose(); }), field = `${control}.${name.trim()}`;
  const nameError = !/^[a-z][a-z0-9_]*$/.test(name.trim()) ? "Use lower case letters, digits and underscores." : read.fields.some(item => item.field === field) ? "This field exists; use Edit." : undefined;
  return <Modal visible size="large" onDismiss={onClose} header={`Define new · ${control} · ${level}`} footer={<Box float="right"><SpaceBetween direction="horizontal" size="xs">
    <Button variant="link" onClick={onClose}>{save.data ? "Close" : "Cancel"}</Button>
    <Button variant="primary" loading={save.isPending} disabled={Boolean(nameError) || !value.trim() || !reason.trim() || Boolean(save.data)}
      onClick={() => save.mutate(controlSetSave(read, level, { [field]: value }, reason))}>Save</Button></SpaceBetween></Box>}>
    <SpaceBetween size="m">
      <FormField label="Field name" description={`Saved as ${field}`} errorText={name && nameError}><Input value={name} onChange={({ detail }) => setName(detail.value)} /></FormField>
      <FormField label="Value" description="JSON (number, true or false, list, object) or plain text."><Textarea value={value} onChange={({ detail }) => setValue(detail.value)} /></FormField>
      <FormField label="Reason"><Textarea value={reason} onChange={({ detail }) => setReason(detail.value)} /></FormField>
      <SaveResult save={save} />
    </SpaceBetween>
  </Modal>;
}


// The ? on a row: plain meaning first, then what a change needs (A2, A8: no redeploy badges, the text says it).
function Help({ field, tight }: { field: string; tight: boolean }) {
  const help = helpOf(field, tight);
  return <Popover triggerType="custom" size="large" header={labelOf(field)} content={<SpaceBetween size="xs"><Box><b>Plain:</b> {help.plain}</Box><Box><b>Change it:</b> {help.change}</Box></SpaceBetween>}>
    <button type="button" className="control-q" aria-label={`What is ${labelOf(field)}?`}>?</button></Popover>;
}

// One table row: a field, or one item of a list field (finops.gateway_budget.limits.0.*) shown as one row (A15).
type Row = { key: string; fields: Wire.ControlFieldLayers[]; tight: boolean };
function rowsOf(fields: Wire.ControlFieldLayers[]): Row[] {
  const rows = new Map<string, Wire.ControlFieldLayers[]>();
  for (const item of fields) { const key = /^(.*\.\d+)\./.exec(item.field)?.[1] ?? item.field; rows.set(key, [...(rows.get(key) ?? []), item]); }
  // Owner 28 Dec: the Console assistant's own limits always sit last in a table, greyed out.
  const all = [...rows].map(([key, items]) => ({ key, fields: items, tight: items.every(item => item.tightenable) }));
  return [...all.filter(row => !isAssistant(row.key)), ...all.filter(row => isAssistant(row.key))];
}
const isAssistant = (key: string) => /(^|\.)assistant_/.test(key);
const layerOf = { hub: "hub", spoke: "spoke", use_case: "use_case", in_effect: "in_effect" } as const;
function value(row: Row, key: keyof typeof layerOf) {
  const set = row.fields.filter(item => isSet(item[key]));
  if (!set.length) return null;
  const one = set.length === 1 ? set[0][key] : null;
  if (Array.isArray(one) && one.length <= 12 && one.every(item => typeof item === "string")) return <>{one.map(item => <Chip key={item}>{item}</Chip>)}</>;
  return <code>{set.map(item => show(item[key])).join(" · ")}</code>;
}

// only: the fields the spoke picker offers (A14); at a spoke, the box's tightenable fields.
type Flow = { kind: "edit" | "define"; box: ControlBox; preset?: Record<string, string>; only?: string[] } | null;
// A row's read-only "in effect" panel (item 13, option B): opened by the row's ▾, tinted with the box's category colour.
export function RowPanel({ children }: { children: ReactNode }) { return <div className="control-row-panel">{children}</div>; }
const tightened = (row: Row) => row.fields.some(item => isSet(item.spoke));
// The layer table every control box uses (A21): Setting | Hub | Spoke | Use case | In effect | (Source at a spoke) | Actions.
// panels: the read-only panel of a row, by row key; the row gets a ▾ and the panel opens as a full-width row under it.
function BoxTable({ rows, level, canSave, onFlow, box, panels = {} }: { rows: Row[]; level: "hub" | "spoke"; canSave: boolean; onFlow: (flow: Flow) => void; box: ControlBox; panels?: Record<string, ReactNode> }) {
  const [open, setOpen] = useState<Record<string, boolean>>({});
  const lower = (row: Row, key: "spoke" | "use_case") => value(row, key) ?? <Box color="text-status-inactive">{row.tight ? "can tighten" : "inherits"}</Box>;
  const editable = (row: Row) => canSave && (level === "hub" || row.tight);
  const columns = level === "spoke" ? 7 : 6, verb = level === "hub" ? "Edit" : "Tighten";
  if (!rows.length) return <Box>No field set at the hub.</Box>;
  return <table className="control-table" aria-label={`${box.title} settings`}>
    <thead><tr><th scope="col">Setting</th><th scope="col">Hub</th><th scope="col">{level === "hub" ? "Spoke" : "This spoke"}</th><th scope="col">Use case</th><th scope="col">In effect</th>
      {level === "spoke" && <th scope="col">Source</th>}<th scope="col">Actions</th></tr></thead>
    <tbody>{rows.map(row => { const panel = panels[row.key], shown = Boolean(open[row.key]), at = row.fields.find(item => item.in_effect_level)?.in_effect_level;
      const remove = row.fields.some(item => isSet(level === "hub" ? item.hub : item.spoke));
      return [<tr key={row.key} className={[level === "spoke" && tightened(row) ? "control-tightened" : "", isAssistant(row.key) ? "control-assistant" : ""].filter(Boolean).join(" ") || undefined}>
        <td><div className="control-field"><b>{panel !== undefined && <button type="button" className="control-expand" aria-expanded={shown} aria-label={`${shown ? "Close" : "Open"} ${labelOf(row.key)} details`}
          onClick={() => setOpen(previous => ({ ...previous, [row.key]: !shown }))}>{shown ? "▾" : "▸"}</button>}{labelOf(row.key)}<Help field={row.key} tight={row.tight} /></b><code>{row.key}</code></div></td>
        <td>{value(row, "hub") ?? <Box color="text-status-inactive">not set</Box>}</td>
        <td>{lower(row, "spoke")}</td>
        <td>{lower(row, "use_case")}</td>
        <td>{value(row, "in_effect") ?? <Box color="text-status-inactive">unknown</Box>} {at && <Badge color={at === "hub" ? "grey" : "blue"}>{at}</Badge>}
          {row.fields.some(item => notInEffect(item, "spoke") || notInEffect(item, "use-case")) && <> <Badge color="red">refused: looser than the hub</Badge></>}</td>
        {level === "spoke" && <td>{tightened(row) ? <span className="control-source" data-source="tightened">▲ Tightened here</span> : <span className="control-source" data-source="hub">↓ From hub</span>}</td>}
        <td>{editable(row) ? <RowActions label={`Actions of ${row.key}`} actions={[
          { icon: "edit", text: `${verb} ${row.key}`, onClick: () => onFlow({ kind: "edit", box, only: row.fields.map(item => item.field) }) },
          remove && { icon: "remove", text: `Remove ${row.key}`, onClick: () => onFlow({ kind: "edit", box, preset: Object.fromEntries(row.fields.map(item => [item.field, ""])) }) }]} />
          : <Box color="text-status-inactive">{level === "hub" ? "read only" : "Set by hub"}</Box>}</td></tr>,
        panel !== undefined && shown && <tr key={`${row.key}-panel`} className="control-panel-row"><td colSpan={columns}><RowPanel>{panel}</RowPanel></td></tr>];
    })}</tbody></table>;
}

const Banner = ({ id }: { id: string }) => BANNER[id] ? <div className="control-banner"><b>What this controls:</b> {BANNER[id]}</div> : null;
// The one note style for as today, disabled and not implemented (A21).
export const Note = ({ title, children }: { title: string; children: ReactNode }) => <div className="control-note"><b>{title}</b> {children}</div>;
const Sub = ({ title, plain }: { title: ReactNode; plain?: string }) => <><div className="control-sub">{title}</div>{plain && <div className="control-subd">{plain}</div>}</>;
const matches = (field: string, pattern: string) => pattern.endsWith(".") ? field.startsWith(pattern) : field === pattern;

// Cedar policies of the newest stored settings change (A11): the exact text the settings run writes to AgentCore Policy.
function CedarInEffect({ useCaseRef }: { useCaseRef: string }) {
  const changes = useSettingsChanges(useCaseRef);
  const live = useQuery({ queryKey: ["native-live-policies", useCaseRef], queryFn: () => native.livePolicies(useCaseRef), enabled: Boolean(useCaseRef), retry: false });
  if (!useCaseRef) return <Note title="Choose a use case.">The Cedar policies in effect are listed per use case: select one in the scope picker.</Note>;
  const list = changes.data?.status === "available" ? changes.data.data : [];
  const newest = list[list.length - 1];
  if (!newest) return <Note title="No settings change yet.">Nothing has been written to AgentCore Policy for this use case.</Note>;
  const liveOf = (name: string) => live.data?.status === "available" ? live.data.data.find(item => item.name === name) : undefined;
  return <table className="control-table control-cedar" aria-label="Cedar policies in effect"><thead><tr><th scope="col">Policy</th><th scope="col">Effect</th><th scope="col">Mode</th><th scope="col">Live status</th><th scope="col">Cedar</th></tr></thead>
    <tbody>{newest.cedar_policies.map(item => <CedarRow key={item.name} item={item} found={liveOf(item.name)} reading={live.isLoading} />)}</tbody></table>;
}
function CedarRow({ item, found, reading }: { item: { name: string; definition: string; enforcement_mode: string }; found?: { status: string; statement?: string | null }; reading: boolean }) {
  const [open, setOpen] = useState(false), forbid = item.definition.trimStart().startsWith("forbid");
  return <><tr><td><code>{item.name}</code></td><td><Chip tone={forbid ? "err" : "ok"}>{forbid ? "forbid" : "permit"}</Chip></td><td>{item.enforcement_mode}</td>
    <td>{found ? <Chip tone={found.status === "ACTIVE" ? "ok" : "err"}>{found.status}</Chip> : <Box variant="span" color="text-status-inactive">{reading ? "reading" : "unknown"}</Box>}</td>
    <td><Button variant="inline-link" ariaLabel={`${open ? "Hide" : "Show"} Cedar of ${item.name}`} onClick={() => setOpen(!open)}>{open ? "Hide Cedar" : "Show Cedar"}</Button></td></tr>
    {open && <tr className="control-panel-row"><td colSpan={5}>{found?.statement
      ? <><Box variant="small" color="text-body-secondary">Live text in AgentCore Policy ({found.status})</Box><pre className="bundle-code">{found.statement}</pre></>
      : <><Box variant="small" color="text-body-secondary">Approved text (no live read)</Box><pre className="bundle-code">{item.definition}</pre></>}</td></tr>}</>;
}

// Universal controls > Policies (item 14): the policies every use case gets, with the hub values and no use case needed;
// optionally the same policies as rendered for one use case (its newest settings change).
function UniversalPolicies() {
  const read = useQuery({ queryKey: ["native-universal-policies"], queryFn: native.universalPolicies, retry: false });
  const records = useQuery({ queryKey: ["use-case-records"], queryFn: useCaseRecords, retry: false });
  const [open, setOpen] = useState(""), [picked, setPicked] = useState("");
  const rows = read.data?.status === "available" ? read.data.data : [];
  const options = [...new Set((records.data ?? []).map(item => item.use_case.use_case_ref))].map(ref => ({ label: ref.replace(/^use-case:/, ""), value: ref }));
  return <SpaceBetween size="xs">
    <div className="control-sub">Universal policies <Box variant="span" color="text-body-secondary">every use case gets these, with the hub values; no use case needed</Box></div>
    {read.isLoading ? <Spinner /> : read.data?.status !== "available" ? <Note title="Not readable.">{read.data?.reason ?? "The universal policies could not be read."}</Note>
    : <table className="control-table control-cedar" aria-label="Universal policies"><thead><tr><th scope="col">Universal policy</th><th scope="col">Effect</th><th scope="col">Hub value</th><th scope="col">Applies to</th><th scope="col">Cedar</th></tr></thead>
      <tbody>{rows.map(item => [<tr key={item.key}><td><b>{item.title}</b><Box variant="small" color="text-body-secondary">{item.purpose}</Box></td>
        <td><Chip tone={item.effect === "forbid" ? "err" : item.effect === "permit" ? "ok" : "neutral"}>{item.effect}</Chip></td>
        <td><code>{item.hub_value}</code>{!item.applied && <> <Chip tone="warn">not applied</Chip></>}</td><td>every use case</td>
        <td><Button variant="inline-link" ariaLabel={`${open === item.key ? "Hide" : "Show"} Cedar of ${item.title}`} onClick={() => setOpen(open === item.key ? "" : item.key)}>{open === item.key ? "Hide Cedar" : "Show Cedar"}</Button></td></tr>,
        open === item.key && <tr key={`${item.key}-cedar`} className="control-panel-row"><td colSpan={5}><pre className="bundle-code">{item.definition ?? "(engine default, no Cedar text)"}</pre></td></tr>])}</tbody></table>}
    <FormField label="See them rendered for one use case" description="Optional: the newest settings change of the use case you pick.">
      <Select ariaLabel="Use case to render the policies for" selectedOption={options.find(item => item.value === picked) ?? null} options={options} placeholder="Pick a use case (optional)"
        statusType={records.isLoading ? "loading" : "finished"} onChange={({ detail }) => setPicked(detail.selectedOption.value ?? "")} /></FormField>
    {picked && <CedarInEffect useCaseRef={picked} />}
  </SpaceBetween>;
}

// Guardrails (A27): On only when the hub switch is on and every guardrail rule of the use case reads ACTIVE live.
function GuardrailsState({ on: switchOn, useCaseRef }: { on: boolean; useCaseRef: string }) {
  const live = useQuery({ queryKey: ["native-live-policies", useCaseRef], queryFn: () => native.livePolicies(useCaseRef), enabled: Boolean(useCaseRef), retry: false });
  const rules = live.data?.status === "available" ? live.data.data.filter(item => item.kind === "guardrail") : [];
  const active = rules.length > 0 && rules.every(item => item.status === "ACTIVE"), on = switchOn && active;
  const why = !switchOn ? "the hub switch is off (guardrails.enabled); turning it on is a hub save of guardrails.enabled, then publish"
    : !useCaseRef ? "the hub switch is on; choose a use case to read its guardrail rules live"
    : active ? `the hub switch is on and ${rules.length} guardrail rule${rules.length === 1 ? "" : "s"} read ACTIVE`
    : rules.length ? `the hub switch is on, but not every guardrail rule reads ACTIVE (${rules.map(item => `${item.name}: ${item.status}`).join(", ")})`
    : "the hub switch is on, but no guardrail rule of this use case reads ACTIVE live";
  return <div className="control-kv"><span>Guardrails</span><span>{on ? <Chip tone="ok">On</Chip> : <Chip tone="err">Not applied to calls</Chip>} <Box variant="span" color="text-body-secondary">{why}</Box></span></div>;
}

// Identity (A28): the identity controls in effect, read only (pool, Console groups, the Gateway's JWT authorizer). No secrets.
function IdentitySummaryBox() {
  const summary = useQuery({ queryKey: ["identity-summary"], queryFn: identitySummary, retry: false });
  const data = summary.data?.pool ? summary.data : undefined, jwt = data?.gateway_authorizer;  // a malformed reply shows nothing
  const list = (values?: string[]) => values?.length ? values.map(value => <Chip key={value}>{value}</Chip>) : <Box variant="span" color="text-status-inactive">none</Box>;
  return <><Box variant="small" color="text-body-secondary">Identity controls in effect: read only, from the user pool and the Gateway's authorizer.</Box>
    <ErrorMessage error={summary.error} />
    {data && <div className="control-kv">
      <span>User pool</span><span><code>{data.pool.pool_id}</code> ({data.pool.region})</span>
      <span>Console groups</span><span>{list(data.groups)}{!data.groups_complete && " (list cut short)"}</span>
      <span>Gateway authorizer</span><span>{jwt?.type ? <Chip tone={jwt.type === "CUSTOM_JWT" ? "ok" : "err"}>{jwt.type}</Chip> : <Box variant="span" color="text-status-inactive">{jwt?.read ?? "unknown"}</Box>}</span>
      <span>Allowed scopes</span><span>{list(jwt?.allowed_scopes)}</span>
      <span>Allowed clients</span><span>{list(jwt?.allowed_clients)}</span>
    </div>}</>;
}

// The read-only "in effect" blocks of a box (item 13): each is the panel of its related row. pick finds that row's key
// (else the box's first row); a box with no rows shows the block open under its table.
type Extra = { pick: (key: string) => boolean; body: ReactNode };
const HEALTH_SOURCES = [
  { source: "Daily rollup", what: "Each agent's calls, errors and latency, from CloudWatch (AWS/Bedrock-AgentCore)", when: "once a day, labelled 'as of'", where: "Dashboard > Health & attention" },
  { source: "Check it's live", what: "Stack, agent Runtime, Gateway target, permits, settings and cost tag are in place and answering", when: "after Execute, and when you press it", where: "Execute > Onboarding" },
  { source: "Needs attention", what: "Use cases or parts with errors or no reading", when: "with the daily rollup", where: "Dashboard > Health & attention" }];
function extrasOf(id: string, read: Wire.LayeredControlRead, useCaseRef: string, level: "hub" | "spoke", rows: Row[], live?: ReactNode): Extra[] {
  const hub = (field: string) => read.fields.find(item => item.field === field)?.in_effect;
  const liveRow = live ?? null;  // the Live on the Gateway read, with its own title
  if (id === "identity") return [{ pick: key => key.includes("identity_profile"), body: <IdentitySummaryBox /> }];
  if (id === "policies") { const spokeSet = rows.filter(tightened).length;
    return [{ pick: key => key.includes("policy_profile"), body: <SpaceBetween size="xs">
      {level === "spoke" && <Box variant="small">{rows.length - spokeSet} inherited · {spokeSet} tightened</Box>}
      <div className="control-kv"><span>Policy engine</span><span><code>{show(hub("deployment.edition.policy_engine_mode")) || "unknown"}</code> <Box variant="span" color="text-body-secondary">from the deployment edition (Owner &gt; Settings)</Box></span>
        <span>Default</span><span>deny: a call no permit covers is refused</span></div>
      {liveRow}
      {level === "hub" ? <UniversalPolicies /> : <>
        <Box variant="small" color="text-body-secondary">Cedar policies in effect: the newest settings change, with each policy's live status and Cedar text in AgentCore Policy.</Box>
        <CedarInEffect useCaseRef={useCaseRef} /></>}</SpaceBetween> }]; }
  if (id === "guardrails") return [{ pick: key => key === "guardrails.enabled", body: <SpaceBetween size="xs">
    <GuardrailsState on={hub("guardrails.enabled") === true} useCaseRef={useCaseRef} />{liveRow}</SpaceBetween> }];
  if (id === "rate-limits" && liveRow) return [{ pick: key => key === "rate.rpm", body: liveRow }];
  if (id === "health") return [{ pick: () => false, body: <><Box variant="small" color="text-body-secondary">Where health comes from today</Box>
    <div className="control-kv">{HEALTH_SOURCES.map(item => [<span key={`${item.source}-k`}>{item.source}</span>,
      <span key={`${item.source}-v`}>{item.what}. <Chip>{item.when}</Chip> <Chip>{item.where}</Chip></span>])}</div></> }];
  return [];
}
// Each extra on its row: the first row that matches, else the first row of the box.
function placeExtras(extras: Extra[], rows: Row[]) {
  const panels: Record<string, ReactNode> = {}, loose: ReactNode[] = [];
  extras.forEach((extra, index) => { const key = (rows.find(row => extra.pick(row.key)) ?? rows[0])?.key;
    if (key === undefined) loose.push(<RowPanel key={index}>{extra.body}</RowPanel>);
    else panels[key] = panels[key] === undefined ? extra.body : <>{panels[key]}{extra.body}</>; });
  return { panels, loose };
}

// Human review: the backend is not built, so its settings are a fixed, disabled table; "Who does what" is its first row's panel.
function HitlTable() {
  const [open, setOpen] = useState(false);
  return <table className="control-table" aria-label="Human review settings"><thead><tr><th scope="col">Setting</th><th scope="col">Hub</th><th scope="col">Actions</th></tr></thead>
    <tbody><tr><td><button type="button" className="control-expand" aria-expanded={open} aria-label={`${open ? "Close" : "Open"} Human review details`} onClick={() => setOpen(!open)}>{open ? "▾" : "▸"}</button>
      <Box variant="span" color="text-status-inactive">Check the review queues every</Box></td><td><Box color="text-status-inactive">5 minutes</Box></td><td><Button variant="inline-link" disabled>Edit</Button></td></tr>
      {open && <tr className="control-panel-row"><td colSpan={3}><RowPanel><div className="control-kv"><span>Who does what</span>
        <span>Control sets these · Build defines a use case's review points · Execute reads the queues and decides in Execute &gt; Human review.</span></div></RowPanel></td></tr>}
      <tr><td><Box variant="span" color="text-status-inactive">Sourced from</Box></td><td><Box color="text-status-inactive">the chosen spokes and their use cases</Box></td><td><Button variant="inline-link" disabled>Edit</Button></td></tr></tbody></table>;
}

function ControlBoxView({ box, read, level, live, onFlow, canSave, useCaseRef, readOnly }: { box: ControlBox; read: Wire.LayeredControlRead; level: "hub" | "spoke"; live?: ReactNode;
  onFlow: (flow: Flow) => void; canSave: boolean; useCaseRef: string; readOnly?: boolean }) {
  const fields = read.fields.filter(item => controlOf(item.field) === box.id), state = status(read, box.id, level);
  const groups = GROUPS[box.id] ?? [], rest = fields.filter(item => !groups.some(group => group.fields.some(pattern => matches(item.field, pattern))));
  const tables = [...groups.map(group => ({ group, rows: rowsOf(fields.filter(item => group.fields.some(pattern => matches(item.field, pattern)))) })).filter(item => item.rows.length),
    ...(rest.length > 0 || !groups.length ? [{ group: undefined, rows: rowsOf(rest) }] : [])];
  const { panels, loose } = placeExtras(extrasOf(box.id, read, useCaseRef, level, tables.flatMap(item => item.rows), live), tables.flatMap(item => item.rows));
  const canAdd = canSave && box.id !== "hitl" && (level === "hub" || fields.some(item => item.tightenable));
  const label = level === "hub" ? ADD[box.id] : `Tighten ${box.title.toLowerCase()}`;
  const add = ADD[box.id] && <div><Button disabled={!canAdd} ariaLabel={label} onClick={() => onFlow(level === "hub" ? { kind: "define", box }
    : { kind: "edit", box, only: fields.filter(item => item.tightenable).map(item => item.field) })}>{label}</Button></div>;
  const chip = box.id === "hitl" ? <Chip>Frontend ready · backend not implemented</Chip> : box.id === "guardrails" && read.fields.find(item => item.field === "guardrails.enabled")?.in_effect !== true
    ? <Chip tone="warn">{`Not applied · ${state.text}`}</Chip> : <Chip tone={state.flag ? "warn" : "info"}>{state.text}</Chip>;
  const description = CONTROL_CAPABILITIES.find(item => item.id === box.id)?.description ?? "Enterprise spine";
  return <div className="control-cat" data-cat={catKey(box)}><Panel id={`control-box-${box.id}`} title={box.title} chip={chip} summary={BANNER[box.id] ?? description}>
    <SpaceBetween size="s">
      <Banner id={box.id} />
      {!REVIEWED.has(box.id) && <Note title="As today.">Prefilled with the live hub {head(read.hub)}; not reviewed yet.</Note>}
      {box.id === "hitl" ? <><Note title="Disabled for now.">Frontend ready, backend not implemented. These settings and the Execute &gt; Human review page are built in the UI; the backend that saves them, sources the queues and creates reviews does not exist yet, so the controls are greyed out.</Note><HitlTable /></>
      : tables.map(({ group, rows }) => <div key={group?.title ?? "rest"}>{group && <Sub title={group.title} plain={group.plain} />}
        <BoxTable rows={rows} level={level} canSave={canSave} onFlow={onFlow} box={box} panels={panels} /></div>)}
      {loose}
      {box.id === "health" && <div><Button href="/dashboard" iconName="external">Open Health &amp; attention</Button></div>}
      {RECIPES[box.id] && <SpaceBetween direction="horizontal" size="xs">{RECIPES[box.id].map(item => <Button key={item.href} href={item.href} target="_blank" iconName="external" iconAlign="right">{item.label}</Button>)}</SpaceBetween>}
      {!readOnly && (level === "hub" || canAdd) && add}
    </SpaceBetween>
  </Panel></div>;
}

function status(read: Wire.LayeredControlRead, id: string, level: "hub" | "spoke") {
  const fields = fieldsOf(read.fields, id).filter(item => controlOf(item.field) === id && (level !== "hub" || isSet(item.hub)));
  if (!fields.length) return { text: "none set", flag: false };
  if (level === "hub") return { text: `${rowsOf(fields).length} ${id === "deployment" ? "rule" : "field"}${rowsOf(fields).length === 1 ? "" : "s"} set at the hub`, flag: false };
  if (fields.some(item => notInEffect(item, "spoke") || notInEffect(item, "use-case"))) return { text: "Has a refused value", flag: true };
  return fields.some(item => item.in_effect_level && item.in_effect_level !== "hub") ? { text: "Tighter than hub", flag: true } : { text: "Inherits hub", flag: false };
}

// The always-open summary: hub, spoke and use-case layers of each control area with field counts, from the one layered
// read. Spoke and use-case values only tighten the hub, so a lower layer reads "can tighten" until it sets a value.
function LayerSummary({ read, areas }: { read: Wire.LayeredControlRead; areas: ControlBox[] }) {
  const count = (id: string, key: "hub" | "spoke" | "use_case") => fieldsOf(read.fields, id).filter(item => controlOf(item.field) === id && isSet(item[key])).length;
  const lower = (id: string, key: "spoke" | "use_case") => { const n = count(id, key); return n ? `${n} set` : "can tighten"; };
  return <div className="control-layer-summary"><table aria-label="Control layers summary"><thead><tr><th scope="col">Layer</th>{areas.map(item => <th key={item.id} scope="col">{item.title}</th>)}</tr></thead>
    <tbody>
      <tr><th scope="row">Hub</th>{areas.map(item => <td key={item.id}>{count(item.id, "hub")} fields</td>)}</tr>
      <tr><th scope="row">Spoke</th>{areas.map(item => <td key={item.id}>{lower(item.id, "spoke")}</td>)}</tr>
      <tr><th scope="row">Use case</th>{areas.map(item => <td key={item.id}>{lower(item.id, "use_case")}</td>)}</tr>
    </tbody></table></div>;
}

const openBox = (id: string) => { const box = document.getElementById(`control-box-${id}`) as HTMLDetailsElement | null; if (box) { box.open = true; box.scrollIntoView({ block: "start" }); } };

// The Control page body for the hub (Universal controls) or the selected use case's spoke (Spoke controls): the Summary
// (map and layer table, as deployed), then every control box with its layers inline. children (Spoke controls: the spokes
// and New spoke) sit after the summary; live (the Live on the Gateway read) sits inside Policies, Guardrails and Rate limits.
// readOnly (A41, Execute > Controls in action): the same boxes with the values in effect and no edit or add.
export function ControlLayers({ level, children, live, readOnly = false }: { level: "hub" | "spoke"; children?: ReactNode; live?: ReactNode; readOnly?: boolean }) {
  // The layered read is keyed on the use case's native ref (use-case:<id>), not its application scope. With no use case
  // selected: the hub alone (Universal controls) or the chosen spoke (Spoke controls), so hub v1 and a new spoke's
  // values are set before any use case exists.
  const { applicationRef } = useScope(), [spokeRef, setSpokeRef] = useState("");
  const canSave = useSessionPermission("control:activate") && !readOnly;
  const [params] = useSearchParams(), chosen = spokeRef || params.get("spoke") || "";
  const spokes = useQuery({ queryKey: ["spokes"], queryFn: controller.spokes, enabled: level === "spoke" });
  // Spoke controls: the picked spoke first (A23), else the selected use case's layers.
  const target = level === "spoke" && chosen ? chosen : applicationRef ? applicationRef.replace(/^application:/, "use-case:") : level === "hub" ? "hub" : "";
  const layers = useLayers(target), [flow, setFlow] = useState<Flow>(null), [saved, setSaved] = useState<Wire.ControlSetSaved | null>(null);
  const options = (spokes.data ?? []).map(item => ({ label: `${item.display_name} (${item.scope_ref})`, value: item.scope_ref }));
  const picker = level === "spoke" && <FormField label="Spoke" description="The spoke whose values you tighten. Hub-only rows say Set by hub.">
    <Select ariaLabel="Spoke to edit" selectedOption={options.find(item => item.value === chosen) ?? null} options={options} placeholder="Choose a spoke"
      onChange={({ detail }) => setSpokeRef(detail.selectedOption.value ?? "")} /></FormField>;
  const early = (body: ReactNode) => <><Summary><SpaceBetween size="m">{picker}{body}</SpaceBetween></Summary>{children}</>;
  if (!target) return early(<Alert type="info">Choose a spoke, or select a use case, to read its control layers.</Alert>);
  if (layers.isLoading) return early(<Spinner />);
  if (!layers.data) return early(<Unavailable error={layers.error} what="Control layers" />);
  // Fail closed on a reply that is not a layered read (no field list): show nothing, never guess. No hub head yet is
  // valid: the hub editor saves hub v1.
  if (!Array.isArray(layers.data.fields)) return early(<Alert type="error" header="Control layers unreadable">The control store reply has no field list. No values are shown.</Alert>);
  const read = layers.data;
  const highlight = (id: string) => status(read, id, level).flag ? { background: "var(--aigp-tightened-soft, #2b2416)", borderColor: "var(--aigp-tightened, #ffc069)" } : undefined;
  const tightenedIn = (title: string) => inCategory(title).filter(box => read.fields.some(item => controlOf(item.field) === box.id && isSet(item.spoke))).length;
  const digest = read.hub?.digest ?? "";
  const short = digest.length > 20 ? `${digest.slice(0, digest.indexOf(":") + 5)}…${digest.slice(-4)}` : digest;
  const view = (box: ControlBox) => <ControlBoxView key={box.id} box={box} read={read} level={level} live={live} onFlow={setFlow} canSave={canSave} readOnly={readOnly} useCaseRef={applicationRef ? target : ""} />;
  return <div className="agent-studio" style={{ containerType: "inline-size", containerName: "agent-studio" }}>
    <Summary><SpaceBetween size="m">{saved && <Saved saved={saved} onDismiss={() => setSaved(null)} />}{picker}
      {/* The overview map (item 10): the hub, then every control box by category; each opens its box below. */}
      <div className="control-overview-map" aria-label="Control map">
        <div className="control-hub"><strong>{level === "hub" ? "Enterprise baseline" : `Spoke ${read.spoke_ref ?? "none"}`}</strong>
          <span>Hub {head(read.hub)}{read.hub && " · signed"}</span>
          {level === "spoke" && <span>Spoke {head(read.spoke)} · use case {head(read.use_case)} · tighten-only</span>}
          {read.hub && <small className="control-hub-hash" title={digest}>hub@{read.hub.version} · {short}</small>}</div>
        <div className="control-spokes">{CATEGORIES.map(cat => <section key={cat.key} className="control-cat" data-cat={cat.key} aria-label={`${cat.title} map`}><h3>{cat.title}</h3>
          {inCategory(cat.title).map(item => { const state = status(read, item.id, level);
            return <button type="button" key={item.id} aria-label={`Open ${item.title} from the map`} style={highlight(item.id)} onClick={() => openBox(item.id)}>
              {item.path && <Icon path={item.path} />}<span>{item.title}</span> <span className={`binding-indicator ${state.flag ? "bound" : ""}`}>{state.text}</span></button>; })}
        </section>)}</div>
      </div>
      <LayerSummary read={read} areas={CATEGORIES.flatMap(cat => inCategory(cat.title))} />
      {read.fields.length === 0 && <StatusIndicator type="warning">The store returned no control fields for this use case.</StatusIndicator>}</SpaceBetween></Summary>
    {children}
    <div className="control-overview-boxes" aria-label="Control boxes">
      {CATEGORIES.map(cat => { const count = inCategory(cat.title).length, tight = tightenedIn(cat.title);
        return <BoxSection key={cat.key} title={<span className="control-cat-pill" data-cat={cat.key}>{cat.title}</span>}
          note={<>{count} controls{level === "spoke" && <> · <span className="control-source" data-source="tightened">{tight} tightened</span></>}</>}>{inCategory(cat.title).map(view)}</BoxSection>; })}
    </div>
    {flow?.kind === "edit" && <LevelEdit read={read} initial={flow.box.id} hub={level === "hub"} preset={flow.preset} only={level === "hub" ? undefined : flow.only} onClose={() => setFlow(null)} onSaved={setSaved} />}
    {flow?.kind === "define" && <DefineForm read={read} control={DEFINE_PREFIX[flow.box.id] ?? flow.box.id} level={level === "hub" ? "hub" : "spoke"} onClose={() => setFlow(null)} onSaved={setSaved} />}
  </div>;
}
// The field prefix a new field of a box is saved under (the reverse of BOX_OF for the renderer's boxes).
const DEFINE_PREFIX: Record<string, string> = { "rate-limits": "rate", routing: "models", hitl: "hitl" };
