// Owner (platform) workspace: users, personas and spokes, identity providers and settings, on the /v1/admin routes.
import { useState } from "react";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { Alert, Box, Button, CopyToClipboard, FormField, Input, Multiselect, Popover, Select, SpaceBetween, Table } from "@cloudscape-design/components";
import * as admin from "./adminApi";
import * as controller from "./controllerApi";
import { BoxedPage, BoxSection, Chip, Kpi, KpiStrip, Panel, RowActions, Summary } from "./Boxes";
import type * as Wire from "./contracts.generated";
import { Empty, ErrorMessage, Status, usePermission } from "./ui";
import { personaLabels } from "./navigation/personas";

// Owner (platform) screens (plan WP CON-3). Spoke groups are created by the Control persona; the Owner assigns them.
export type AdminView = "users" | "personas" | "identity" | "settings";

function Users() {
  const canManage = usePermission("identity:manage"), queryClient = useQueryClient();
  const directory = useQuery({ queryKey: ["admin-users"], queryFn: admin.adminUsers });
  const refresh = () => queryClient.invalidateQueries({ queryKey: ["admin-users"] });
  const [email, setEmail] = useState(""), [group, setGroup] = useState("");
  const [editing, setEditing] = useState<{ user: Wire.AdminUser; groups: string[] } | null>(null);
  const create = useMutation({ mutationFn: admin.createAdminUser, onSuccess: () => { setEmail(""); void refresh(); } });
  const change = useMutation({ mutationFn: (edit: { user: Wire.AdminUser; groups: string[] }) =>
    admin.changeAdminGroups(edit.user.username, admin.membershipChange(edit.user.groups, edit.groups)),
    onSuccess: () => { setEditing(null); void refresh(); } });
  const [toggling, setToggling] = useState<{ user: Wire.AdminUser; reason: string } | null>(null);
  const toggle = useMutation({ mutationFn: (edit: { user: Wire.AdminUser; reason: string }) =>
    admin.setAdminUserEnabled(edit.user.username, { enabled: !edit.user.enabled, reason: edit.reason }),
    onSuccess: () => { setToggling(null); void refresh(); } });
  const groups = directory.data?.groups ?? [];
  const users = directory.data?.users ?? [];
  const options = groups.map(item => ({ value: item.name, label: item.name, description: item.kind === "spoke" ? "Spoke" : "Persona" }));
  return <BoxedPage><SpaceBetween size="l">
    <ErrorMessage error={directory.error ?? create.error ?? change.error ?? toggle.error} retry={() => void directory.refetch()} />
    {directory.data && !directory.data.complete && <Alert type="warning">This list is incomplete: the pool has more groups or users than one read returns.</Alert>}
    {create.data && <Alert type="success">Invitation {create.data.invitation} to {create.data.user.username}.</Alert>}
    {toggle.data && <Alert type="info" header={`Owner step: ${toggle.data.enabled ? "enable" : "disable"} sign-in for ${toggle.data.user.username}`}>
      <SpaceBetween size="xs">
        <Box>The shared AIGP pool is add-only for the Console, so nothing is changed yet. The owner runs this command{toggle.data.enabled ? "" : " (the second line ends the sessions already issued)"}:</Box>
        <pre className="reference">{toggle.data.commands.join("\n")}</pre>
        <CopyToClipboard textToCopy={toggle.data.commands.join("\n")} copyButtonText="Copy command" copySuccessText="Command copied" copyErrorText="Copy failed" />
      </SpaceBetween>
    </Alert>}
    {change.data && <Alert type="success">Groups changed for {change.data.user.username}. Their sessions are signed out.</Alert>}
    <Summary><KpiStrip label="Users summary"><Kpi label="Users" value={users.length} /><Kpi label="Enabled" value={users.filter(item => item.enabled).length} tone="ok" />
      <Kpi label="Disabled" value={users.filter(item => !item.enabled).length} /><Kpi label="Groups" value={groups.length} /></KpiStrip></Summary>
    <BoxSection title="Current"><Panel title="Users" chip={<Chip tone="info">{`${users.length} users`}</Chip>} summary="Each user, their status and the personas and spokes they hold.">
    <Table variant="embedded" wrapLines items={users} loading={directory.isLoading} trackBy="username" empty={<Empty>No Console users yet.</Empty>}
      columnDefinitions={[
        { id: "user", header: "User", cell: item => item.username },
        { id: "status", header: "Status", cell: item => <>{item.enabled ? <Chip tone="ok">Enabled</Chip> : <Chip>Disabled</Chip>} {item.status === "FORCE_CHANGE_PASSWORD" ? "Invitation pending" : <Status value={item.status.toLowerCase()} />}</> },
        { id: "groups", header: "Personas and spokes", cell: item => editing?.user.username === item.username
          ? <Multiselect selectedOptions={options.filter(option => editing.groups.includes(option.value))} options={options}
              onChange={({ detail }) => setEditing({ user: item, groups: detail.selectedOptions.map(option => option.value!) })} />
          : item.groups.join(", ") },
        { id: "actions", header: "Actions", cell: item => !canManage ? null : toggling?.user.username === item.username
          ? <SpaceBetween direction="horizontal" size="xs">
              <Input ariaLabel={`Reason to ${item.enabled ? "disable" : "enable"} ${item.username}`} placeholder="Reason (audited)" value={toggling.reason}
                onChange={({ detail }) => setToggling({ user: item, reason: detail.value })} />
              <Button disabled={!toggling.reason.trim()} loading={toggle.isPending} onClick={() => toggle.mutate({ user: item, reason: toggling.reason.trim() })}>
                {item.enabled ? "Get disable command" : "Get enable command"}</Button>
              <Button variant="link" onClick={() => setToggling(null)}>Cancel</Button></SpaceBetween>
          : editing?.user.username === item.username
          ? <SpaceBetween direction="horizontal" size="xs"><Button loading={change.isPending} onClick={() => change.mutate(editing)}>Save groups</Button>
              <Button variant="link" onClick={() => setEditing(null)}>Cancel</Button></SpaceBetween>
          : <RowActions label={`Actions of ${item.username}`} actions={[
              { icon: "edit", text: `Edit groups of ${item.username}`, onClick: () => setEditing({ user: item, groups: [...item.groups] }) },
              item.groups.some(group => group.startsWith("console-")) && { icon: item.enabled ? "status-stopped" : "status-positive",
                text: `${item.enabled ? "Disable" : "Enable"} ${item.username}`, onClick: () => { setToggling({ user: item, reason: "" }); toggle.reset(); } },
              item.status === "FORCE_CHANGE_PASSWORD" && Boolean(item.groups[0]) && { icon: "envelope", text: `Resend invitation to ${item.username}`,
                loading: create.isPending, onClick: () => create.mutate({ email: item.username, group: item.groups[0] }) }]} /> },
      ]} /></Panel></BoxSection>
    {canManage && <BoxSection title="Add"><Panel title="Add a user" chip={<Chip>Invite</Chip>} summary="Cognito sends the invitation. The user sets a password at first sign-in.">
      <SpaceBetween size="m" direction="horizontal">
        <FormField label="Email"><Input value={email} type="email" onChange={({ detail }) => setEmail(detail.value)} /></FormField>
        <FormField label="First persona or spoke"><Select selectedOption={options.find(option => option.value === group) ?? null} options={options}
          placeholder="Choose a group" onChange={({ detail }) => setGroup(detail.selectedOption.value ?? "")} /></FormField>
        <Box padding={{ top: "l" }}><Button variant="primary" disabled={!email || !group} loading={create.isPending}
          onClick={() => create.mutate({ email, group })}>Invite</Button></Box>
      </SpaceBetween>
    </Panel></BoxSection>}
  </SpaceBetween></BoxedPage>;
}

function Personas() {
  const directory = useQuery({ queryKey: ["admin-users"], queryFn: admin.adminUsers });
  const groups = directory.data?.groups ?? [], personas = groups.filter(item => item.kind !== "spoke"), spokes = groups.filter(item => item.kind === "spoke");
  const table = (items: Wire.AdminGroup[], empty: string) => <Table variant="embedded" wrapLines items={items} loading={directory.isLoading} trackBy="name" empty={<Empty>{empty}</Empty>}
    columnDefinitions={[
      { id: "name", header: "Group", cell: item => item.name },
      { id: "kind", header: "Kind", cell: item => item.kind === "spoke" ? "Spoke" : "Persona" },
      { id: "actions", header: "Grants", cell: item => item.actions.join(", ") || "None" },
    ]} />;
  return <BoxedPage><SpaceBetween size="l">
    <ErrorMessage error={directory.error} retry={() => void directory.refetch()} />
    <Summary><KpiStrip label="Personas and spokes summary"><Kpi label="Persona groups" value={personas.length} /><Kpi label="Spoke groups" value={spokes.length} /></KpiStrip></Summary>
    <BoxSection title="Current" note={`assign them on Users; the ${personaLabels.controller} persona creates spoke groups`}>
      <Panel title="Persona groups" chip={<Chip tone="info">{`${personas.length} groups`}</Chip>} summary="Each persona group and the grants it carries.">{table(personas, "No persona groups found.")}</Panel>
      <Panel title="Spoke groups" chip={<Chip tone={spokes.length ? "info" : "neutral"}>{`${spokes.length} groups`}</Chip>} summary={`Spoke groups the ${personaLabels.controller} persona created; assign them on Users.`}>{table(spokes, "No spoke group yet.")}</Panel>
    </BoxSection>
  </SpaceBetween></BoxedPage>;
}

function IdentityProviders() {
  const providers = useQuery({ queryKey: ["admin-identity"], queryFn: admin.identityProviders });
  const rows = providers.data ?? [], cognito = rows.find(item => item.kind === "cognito");
  return <BoxedPage><SpaceBetween size="l">
    <ErrorMessage error={providers.error} retry={() => void providers.refetch()} />
    <Summary><KpiStrip label="Identity summary"><Kpi label="Providers" value={rows.length} /><Kpi label="Status" value={cognito ? "Active" : "Unknown"} tone={cognito ? "ok" : "warn"} />
      <Kpi label="Pool" value={cognito?.pool_id ?? "Unknown"} /></KpiStrip></Summary>
    <BoxSection title="Current" note="sign-in uses the existing AIGP Cognito pool">
      <Panel title="Identity providers" chip={<Chip tone="ok">{`${rows.length} active`}</Chip>} summary="The providers users sign in with.">
        <Table variant="embedded" items={rows} loading={providers.isLoading} trackBy="kind"
          columnDefinitions={[
            { id: "label", header: "Provider", cell: item => item.label },
            { id: "status", header: "Status", cell: item => item.status === "implemented" ? <Chip tone="ok">Active</Chip> : <Chip>Not available</Chip> },
            { id: "pool", header: "Pool", cell: item => item.pool_id ? `${item.pool_id} (${item.region})` : "" },
          ]} /></Panel>
    </BoxSection>
  </SpaceBetween></BoxedPage>;
}

// The ? help on a read-only value: what it means, then what a change needs.
const Help = ({ plain, change }: { plain: string; change: string }) => <Popover triggerType="custom" size="large" dismissButton={false}
  content={<SpaceBetween size="xxs"><Box><b>Plain:</b> {plain}</Box><Box><b>Change it:</b> {change}</Box></SpaceBetween>}>
  <button type="button" className="control-q" aria-label="What is this?">?</button></Popover>;

const STACK = "Edit the hub, publish, then a stack deploy.", BUNDLE = "Edit the hub and publish; no stack deploy.";
// The deployment edition values the published hub bundle carries (deployment.edition.*), with their plain help.
const EDITION: Record<string, [string, string]> = {
  policy_engine_mode: ["ENFORCE: the Gateway refuses calls no permit allows. LOG_ONLY: it only logs them.", "The Controller edits the hub, publishes, then a stack deploy (Gateway and Console)."],
  separation_of_duties: ["When true, the person who builds a use case cannot approve it.", STACK],
  use_case_approvers: ["How many approvals a candidate needs.", STACK],
  iam_analysis: ["IAM checks report problems (report) or stop the deploy (block).", "Edit the hub and publish; the Console reads it from the bundle, no stack deploy."],
  onboarding_window_hours: ["How long an onboarding approval stays valid.", BUNDLE],
  aigp_agents_evaluations: ["Whether the Console assistant's agents run evaluations.", BUNDLE],
  hardening_mode: ["Demo or production profile for the platform stacks.", STACK],
  sdk_release: ["The Console runs a signed SDK build of the current commit, or a published release.", STACK],
  report_live_reads: ["Whether a deploy runs the slow live-read report.", "Edit the hub and publish; the next deploy uses it."],
  model_fault_injection: ["Allows the model fallback drill (a forced model failure to test fallback).", STACK],
  log_retention_days: ["Days log groups keep logs.", STACK],
  data_deletion_policy: ["Deleting a stack also deletes its data (Delete) or keeps it (Retain).", STACK],
  named_data_deletion_policy: ["The same, for data resources with a fixed name.", STACK],
  table_deletion_protection: ["Whether DynamoDB tables can be deleted. Must be false while the policy is Delete.", STACK],
  point_in_time_recovery: ["DynamoDB point-in-time backups on or off.", STACK],
  bucket_versioning: ["Whether S3 buckets keep old object versions.", STACK],
  key_mode: ["Each use case gets its own KMS key (per_use_case), or one key per purpose is shared (per_purpose).", "Edit the hub, publish, then a stack deploy; affects new use cases."],
};
const pascal = (name: string) => name.split("_").map(part => part[0].toUpperCase() + part.slice(1)).join("");
const EDITION_PREFIX = "deployment.edition.";

// Read only: the edition switches from the hub control set. The Controller changes them in Universal controls, then publishes.
function DeploymentEdition({ profileName }: { profileName?: string }) {
  const layers = useQuery({ queryKey: ["control-layers", "hub", ""], queryFn: () => controller.controlLayers("hub"), retry: false });
  const hub = layers.data?.hub, fields = (layers.data?.fields ?? []).filter(item => item.field.startsWith(EDITION_PREFIX));
  const rows = [
    ...(hub ? [{ name: "ControlSetVersion", value: String(hub.version), help: EDITION_READ.version }, { name: "ControlSetDigest", value: hub.digest, help: EDITION_READ.digest }] : []),
    ...fields.map(item => { const key = item.field.slice(EDITION_PREFIX.length);
      return { name: pascal(key), value: typeof item.hub === "string" ? item.hub : JSON.stringify(item.hub), help: EDITION[key] ?? ["Current hub value.", STACK] }; }),
    ...(profileName ? [{ name: "HardeningProfile", value: profileName, help: EDITION_READ.profile }] : [])];
  return <Panel title="Deployment" chip={<Chip tone="info">{`${rows.length} values`}</Chip>}
    summary="Read only here. To change a value, the Controller edits the hub (Universal controls, Deployment fields) and publishes with aigp_deploy seed; the hardening profile comes from production/hardening.toml.">
    <ErrorMessage error={layers.error} retry={() => void layers.refetch()} />
    <Table variant="embedded" wrapLines items={rows} loading={layers.isLoading} trackBy="name" empty={<Empty>No hub control set is published yet.</Empty>} columnDefinitions={[
      { id: "name", header: "Setting", cell: item => <>{item.name}<Help plain={item.help[0]} change={item.help[1]} /></> },
      { id: "value", header: "Value", cell: item => <code>{item.value}</code> }]} />
  </Panel>;
}
const EDITION_READ: Record<"version" | "digest" | "profile", [string, string]> = {
  profile: ["The demo or production hardening profile this deployment runs.", "Read only: production/hardening.toml is the one source."],
  version: ["Which hub version this bundle was built from.", "Read only: set by the publish."],
  digest: ["Fingerprint proving the bundle matches that hub version.", "Read only: set by the publish."],
};

function Settings() {
  const canManage = usePermission("settings:manage"), queryClient = useQueryClient();
  const view = useQuery({ queryKey: ["admin-settings"], queryFn: admin.adminSettings });
  const [draft, setDraft] = useState<Wire.ConsoleSettings | null>(null);
  const save = useMutation({ mutationFn: admin.saveAdminSettings, onSuccess: result => {
    queryClient.setQueryData(["admin-settings"], result); setDraft(null); } });
  const current = draft ?? view.data?.settings ?? { retention: { archive_unused_after_days: 30, keep_evidence_days: 365 },
    branding: { console_title: "AIGP Console", accent_colour: "#0972d3" } };
  const edit = (next: Partial<Wire.ConsoleSettings>) => setDraft({ ...current, ...next });
  const number = (value: string) => Number.parseInt(value, 10) || 0;
  const edition = useQuery({ queryKey: ["control-layers", "hub", ""], queryFn: () => controller.controlLayers("hub"), retry: false });
  const mode = edition.data?.fields.find(item => item.field === `${EDITION_PREFIX}hardening_mode`)?.hub;
  return <BoxedPage><SpaceBetween size="l">
    <ErrorMessage error={view.error ?? save.error} retry={() => void view.refetch()} />
    {save.isSuccess && <Alert type="success">Settings saved as version {save.data.version}.</Alert>}
    <Summary><KpiStrip label="Settings summary"><Kpi label="Evidence kept" value={`${current.retention.keep_evidence_days} days`} />
      <Kpi label="Console title" value={current.branding.console_title} /><Kpi label="Accent" value={current.branding.accent_colour} />
      <Kpi label="Edition" value={typeof mode === "string" ? mode : edition.data?.hub ? `hub v${edition.data.hub.version}` : "Unknown"} /></KpiStrip></Summary>
    <BoxSection title="Current">
      <DeploymentEdition profileName={view.data?.profile_name} />
    </BoxSection>
    <BoxSection title="Change"><Panel title="Console settings" chip={<Chip>Editable</Chip>} summary="Saved to Parameter Store with a version and an audit record."
      action={canManage && <Button variant="primary" disabled={!draft || !view.data} loading={save.isPending}
        onClick={() => view.data && save.mutate({ settings: current, expected_version: view.data.version })}>Save</Button>}>
      <SpaceBetween size="m" direction="horizontal">
        <FormField label="Keep evidence for (days)"><Input type="number" readOnly={!canManage} value={String(current.retention.keep_evidence_days)}
          onChange={({ detail }) => edit({ retention: { ...current.retention, keep_evidence_days: number(detail.value) } })} /></FormField>
        <FormField label="Console title"><Input readOnly={!canManage} value={current.branding.console_title}
          onChange={({ detail }) => edit({ branding: { ...current.branding, console_title: detail.value } })} /></FormField>
        <FormField label="Accent colour"><Input readOnly={!canManage} value={current.branding.accent_colour}
          onChange={({ detail }) => edit({ branding: { ...current.branding, accent_colour: detail.value } })} /></FormField>
      </SpaceBetween>
    </Panel></BoxSection>
  </SpaceBetween></BoxedPage>;
}

// The Owner screen for one admin view.
export function AdminWorkspace({ view }: { view: AdminView }) {
  return view === "users" ? <Users /> : view === "personas" ? <Personas /> : view === "identity" ? <IdentityProviders /> : <Settings />;
}
