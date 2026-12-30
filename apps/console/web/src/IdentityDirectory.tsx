// The scoped identity directory view: the Cognito read-only directory of the selected application.
import { useState } from "react";
import { Alert, Box, Container, ExpandableSection, Header, Select, SpaceBetween, StatusIndicator, Table } from "@cloudscape-design/components";
import { Ref } from "./ui";
import type { IdentityConfiguration } from "./contracts.generated";
import { recordedTime } from "./operationsModel";

export function IdentityDirectory({ identity }: { identity: IdentityConfiguration }) {
  const [groupRef, setGroupRef] = useState("");
  const group = identity.groups.find(item => item.group_ref === groupRef);
  return <SpaceBetween size="m">
    <dl className="control-binding-details identity-provider-details">
      <div><dt>Configured identity provider</dt><dd>{identity.provider_kind || "No provider is configured"}</dd></div>
      <div><dt>Issuer</dt><dd>{identity.issuer ? <Ref value={identity.issuer} /> : "No issuer is configured"}</dd></div>
      <div><dt>OAuth clients</dt><dd>{identity.client_ids.length ? identity.client_ids.map(ref => <div key={ref}><Ref value={ref} /></div>) : "No clients are configured"}</dd></div>
      <div><dt>Required OAuth scope</dt><dd>{identity.required_oauth_scope || "No additional OAuth scope is configured"}</dd></div>
      <div><dt>Directory access</dt><dd><StatusIndicator type={identity.directory_status === "available" ? "success" : "warning"}>{identity.directory_status === "available" ? "Scoped directory read available" : identity.directory_status === "unavailable" ? "Directory could not be read" : "No directory adapter is configured"}</StatusIndicator></dd></div>
      <div><dt>Application scope claim</dt><dd>{identity.scope_claim}</dd></div>
      <div><dt>Security domain</dt><dd>{identity.security_domain_ref || "No security domain is configured"}</dd></div>
      <div><dt>Configuration source</dt><dd>{identity.source}</dd></div>
    </dl>
    <ExpandableSection headerText="Provider, pool and client configuration"><SpaceBetween size="m">
      <div><strong>Identity providers</strong><pre className="bundle-code">{JSON.stringify(identity.identity_providers, null, 2)}</pre></div>
      <div><strong>Pool settings</strong><pre className="bundle-code">{JSON.stringify(identity.pool_configuration, null, 2)}</pre></div>
      <div><strong>OAuth client settings</strong><pre className="bundle-code">{JSON.stringify(identity.client_configurations, null, 2)}</pre></div>
      <div>Directory observed {identity.observed_at ? recordedTime(identity.observed_at) : "No directory observation available"}. Identity administration remains with the external identity administrator.</div>
    </SpaceBetween></ExpandableSection>
    {!!identity.directory_reason && <Alert type="info">{identity.directory_reason}</Alert>}
    <Table header={<Header variant="h3" description="Select a group to inspect its scoped access and directory members.">Groups and access</Header>}
      items={identity.groups} selectionType="single" selectedItems={group ? [group] : []} onSelectionChange={({ detail }) => setGroupRef(detail.selectedItems[0]?.group_ref ?? "")}
      ariaLabels={{ selectionGroupLabel: "Select identity group", itemSelectionLabel: (_, item) => `Select group ${item.group_ref}` }}
      columnDefinitions={[
        { id: "group", header: "Group", cell: item => <Ref value={item.group_ref} /> },
        { id: "scopes", header: "Application scopes", cell: item => item.scope_refs.join(", ") || "No application scopes granted" },
        { id: "actions", header: "Allowed actions", cell: item => <ExpandableSection headerText={`${item.actions.length} action grants`}>{item.actions.length ? item.actions.map(action => <div key={action}><Ref value={action} /></div>) : "No actions granted"}</ExpandableSection> },
        { id: "users", header: "Directory members", cell: item => identity.directory_status === "available" ? `${item.users.length}${item.membership_complete ? "" : " · incomplete read"}` : "Directory read unavailable" },
      ]} empty={<Box>No configured access groups are visible in this application.</Box>} />
    {group && <Container header={<Header variant="h3">{group.group_ref} members</Header>}>
      {identity.directory_status === "available" ? <Table items={group.users} columnDefinitions={[
        { id: "user", header: "User", cell: item => <Ref value={item.user_ref} /> },
        { id: "enabled", header: "Access", cell: item => <StatusIndicator type={item.enabled ? "success" : "stopped"}>{item.enabled ? "Enabled" : "Disabled"}</StatusIndicator> },
        { id: "state", header: "Account status", cell: item => item.status },
      ]} empty={<Box>{group.membership_complete ? "No directory members returned for this configured group." : "Directory membership is incomplete; missing users cannot be treated as absent."}</Box>} /> : <Box>Group membership cannot be displayed until the directory read succeeds.</Box>}
    </Container>}
  </SpaceBetween>;
}
