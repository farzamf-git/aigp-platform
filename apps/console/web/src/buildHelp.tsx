// Build form help (items 21 and 24): the "?" text of every Build field, written once here. Plain meaning first, then
// where it is used and whether it can change later. The file explainers say the format and what the file holds.
import type { ReactNode } from "react";
import { Box, FormField, Popover, SpaceBetween } from "@cloudscape-design/components";
import type { Help } from "./controlHelp";
import "./UniversalControls.css";

const FIXED = "Fixed for the life of the use case.", PER_BUILD = "Set per build: the next build may change it.";
export const BUILD_HELP: Record<string, Help & { label: string }> = {
  spoke: { label: "Spoke", plain: "The team area this use case belongs to. Its controls tighten the hub's for this use case, and the values below are pre-filled from it.", change: FIXED },
  name: { label: "Name", plain: "The use case's display name, shown on every page.", change: FIXED },
  id: { label: "Use case ID", plain: "Made from the name: lower case letters, digits and dashes. It names the use case's records, scopes and Gateway client.", change: `Read-only. ${FIXED}` },
  owner: { label: "Owner", plain: "The person accountable for the use case, as owner:<name>. It goes into the catalogue record.", change: FIXED },
  classification: { label: "Data classification", plain: "The most sensitive class of data the use case handles. The list is the hub's data.classifications control; a spoke may only narrow it.", change: FIXED },
  environment: { label: "Environment", plain: "The deployment stage the use case is drafted for. The stages come from the hub's cd.ci_cd.cd_stages; the demo edition deploys its dev stage as the demo environment.", change: FIXED },
  reason: { label: "Reason", plain: "Why the use case is needed. It is saved with the record and shown to the Controller.", change: "Saved with this record version." },
  clientId: { label: "Gateway client ID", plain: "The app client the use case calls the Gateway with. Create use case makes it in the shared pool; its secret goes only to Token Vault.", change: `Read-only. ${FIXED}` },
  groups: { label: "Groups granted", plain: "Who may work on the use case: the spoke's group plus the standard Builder, Controller and Executor groups.", change: "Derived from the spoke. Read-only." },
  repository: { label: "Kit repository", plain: "The git repository (https, ending .git) that holds the use case's kit: template, code and documents.", change: PER_BUILD },
  commit: { label: "Kit commit", plain: "The full 40-character commit ID the build is made from (git rev-parse HEAD).", change: PER_BUILD },
  path: { label: "Kit path", plain: "The kit's folder inside the repository; '.' for the repository root.", change: PER_BUILD },
  runtimeTarget: { label: "Runtime target", plain: "The agent's entry point as kit:<package>/<file>, for example kit:simplerag/main.py.", change: PER_BUILD },
  route: { label: "Model route", plain: "The model the use case calls, with its max tokens. Pick a route the hub approved; a new route needs Control's approval with this build.", change: PER_BUILD },
  models: { label: "Models", plain: "The model the chosen route calls. It is read from the route.", change: "Read-only. Change the route to change it." },
  target: { label: "Target", plain: "The Gateway target the use case's agent is reached through. Read from the template's AWS::BedrockAgentCore::GatewayTarget Name.", change: "Read-only. Change the template to change it." },
  tools: { label: "Tools", plain: "The Gateway tools the use case needs (<target>___POST:/invocations for the agent Runtime). Its Cedar permit is written from them.", change: "Read-only. Change the template to change it." },
  maxTokens: { label: "max_tokens", plain: "The most tokens one model call may produce. Pre-filled from the spoke (or the hub where the spoke does not set it).", change: "Can only be tighter (lower) than the value in effect." },
  rpm: { label: "RPM", plain: "Requests per minute the use case's Gateway client may make. Pre-filled from the spoke or the hub.", change: "Can only be tighter (lower) than the value in effect." },
  tpm: { label: "TPM", plain: "Model tokens per minute the use case may use. Pre-filled from the spoke or the hub.", change: "Can only be tighter (lower) than the value in effect." },
  stackName: { label: "Stack name", plain: "The CloudFormation stack the executor deploys, for example aigp-demo-<id>-agent.", change: PER_BUILD },
  template: { label: "CloudFormation template", plain: "YAML or JSON: the use case's stack (AgentCore Runtime, Gateway target, knowledge base, Agent Registry record). It must carry the required tags and encryption and follow the catalogue record design. Its SHA-256 is the digest Control approves.", change: PER_BUILD },
  parameters: { label: "Stack parameters", plain: "JSON list of {\"ParameterKey\", \"ParameterValue\"}. {{...}} placeholders (role ARNs, route, profile) are filled by Execute at deploy.", change: PER_BUILD },
  kitSource: { label: "Kit source", plain: "Where the template, parameters, code zip and documents come from: files you choose in the browser, or one kit folder in S3 that scripts/build_package.sh --upload wrote.", change: PER_BUILD },
  kitUri: { label: "Kit folder (S3 URI)", plain: "s3://<bucket>/kits/<kit>/<commit>/ in the Console's bundle bucket. The Console reads its manifest.json, checks every file's sha256 and refuses a missing file or a digest that differs. Then the template, parameters, zip and documents count as uploaded.", change: PER_BUILD },
  code: { label: "Code zip", plain: "The agent package, for example build/simple-rag.zip from scripts/build_package.sh: arm64 Python, with the Runtime target as the entry point. Uploaded at Submit.", change: PER_BUILD },
  documents: { label: "Documents", plain: "Markdown or text files loaded into the knowledge base. Uploaded at Submit.", change: PER_BUILD },
  proposed: { label: "Proposed use-case control values (optional)", plain: "JSON, for example {\"observability.retention_days\": 90}. Only a tightening of the hub and spoke is accepted.", change: "The Controller saves them when approving the candidate." },
  uat: { label: "UAT passed", plain: "Your confirmation that the kit's acceptance tests ran on this build.", change: "Required before Submit." },
};

// The "?" next to a field label: the same popover as the control rows.
export function BuildQ({ id }: { id: string }) {
  const help = BUILD_HELP[id];
  return <Popover triggerType="custom" size="large" header={help.label} content={<SpaceBetween size="xs"><Box><b>Plain:</b> {help.plain}</Box><Box><b>Change it:</b> {help.change}</Box></SpaceBetween>}>
    <button type="button" className="control-q" aria-label={`What is ${help.label}?`}>?</button></Popover>;
}

// A Build form field with its "?" (the label text comes from BUILD_HELP, so it is written once).
export function BuildField({ id, description, errorText, children }: { id: string; description?: ReactNode; errorText?: ReactNode; children: ReactNode }) {
  return <FormField label={<>{BUILD_HELP[id].label} <BuildQ id={id} /></>} description={description} errorText={errorText}>{children}</FormField>;
}

// The use case ID made from the name (item 20): lower case, dashes, at most 32 characters, starting with a letter.
export const useCaseIdOf = (name: string) =>
  name.toLowerCase().replace(/[^a-z0-9]+/g, "-").replace(/^[^a-z]+/, "").slice(0, 32).replace(/-+$/, "");

// The standard persona groups every use case grants, next to its spoke's own group (item 20).
// shortcut: the list is the runbook's; read it from the role map when an API exposes it.
export const STANDARD_GROUPS = ["console-builder", "console-admin", "console-operator"];

// Target and Tools from the uploaded template (item 20): the GatewayTarget resource's literal Name. A computed name
// (!Sub, !Ref) is not guessed: null, and the preview refuses until the template names it.
export function templateTarget(text: string): { target: string; tools: string[] } | null {
  const json = (() => { try { return JSON.parse(text) as { Resources?: Record<string, { Type?: string; Properties?: { Name?: unknown } }> }; } catch { return null; } })();
  if (json) {
    const name = Object.values(json.Resources ?? {}).find(item => item.Type === "AWS::BedrockAgentCore::GatewayTarget")?.Properties?.Name;
    return typeof name === "string" && name ? { target: `target:${name}`, tools: [`${name}___POST:/invocations`] } : null;
  }
  const at = text.search(/Type:\s*["']?AWS::BedrockAgentCore::GatewayTarget/);
  if (at < 0) return null;
  const name = /\n\s+Name:\s*["']?([A-Za-z0-9][A-Za-z0-9-]*)["']?\s*\n/.exec(text.slice(at).split(/\n {2}\S/)[0] + "\n")?.[1];
  return name ? { target: `target:${name}`, tools: [`${name}___POST:/invocations`] } : null;
}
