import type { ControlProfile } from "./api";
import type * as Wire from "./contracts.generated";

export type ControlCapability = {
  id: string;
  title: string;
  field: keyof ControlProfile;
  multiple?: boolean;
  group: string;
  description: string;
  path: string;
  includesMode?: boolean;
};

/** The editor binds SDK capability profiles; their adopter owns policy execution. */
export const CONTROL_CAPABILITIES: ControlCapability[] = [
  { id: "identity", title: "Identity", field: "identity_profile_ref", group: "Access and safety", description: "Which identity profile governs agents and their callers?", path: "M12 3a4 4 0 1 0 0 8 4 4 0 0 0 0-8ZM5 21v-3a7 7 0 0 1 14 0v3" },
  { id: "policies", title: "Policies", field: "policy_profile_refs", multiple: true, includesMode: true, group: "Access and safety", description: "Bind the authorization and enterprise policy profiles.", path: "M12 3 4 6v6c0 5 8 9 8 9s8-4 8-9V6l-8-3ZM8 12l3 3 5-6" },
  { id: "contracts", title: "Contracts", field: "contract_profile_refs", multiple: true, group: "Access and safety", description: "Set the shared contract profiles used at system boundaries.", path: "M7 3H4v18h3M17 3h3v18h-3M10 8l-3 4 3 4M14 8l3 4-3 4" },
  { id: "guardrails", title: "Guardrails", field: "guardrail_profile_refs", multiple: true, group: "Access and safety", description: "Bind the safety profiles implemented by your adopter.", path: "M4 4v16M20 4v16M4 8h16M4 16h16M8 8v8M16 8v8" },
  { id: "context", title: "Context", field: "context_profile_ref", group: "Knowledge and operations", description: "Choose the shared context governance profile.", path: "M4 4h16v12H9l-5 4V4ZM8 8h8M8 12h5" },
  { id: "rate-limits", title: "Rate limits", field: "rate_limit_profile_refs", multiple: true, group: "Knowledge and operations", description: "Bind capacity and request limit profiles.", path: "M4 18a9 9 0 1 1 16 0M12 14l5-5M7 18h10" },
  { id: "finops", title: "FinOps", field: "finops_profile_ref", group: "Knowledge and operations", description: "Choose the shared budget and cost governance profile.", path: "M12 3v18M17 7H9a3 3 0 0 0 0 6h6a3 3 0 0 1 0 6H6" },
  { id: "hitl", title: "Human review", field: "hitl_profile_ref", group: "Knowledge and operations", description: "Bind the human review and escalation profile.", path: "M7 3a3 3 0 1 0 0 6 3 3 0 0 0 0-6ZM2 17v-2a5 5 0 0 1 10 0v2M15 12l2 2 4-5M15 19h6" },
  { id: "observability", title: "Observability", field: "observability_profile_ref", group: "Delivery and visibility", description: "Choose the profile for telemetry and trace collection.", path: "M2 12s4-7 10-7 10 7 10 7-4 7-10 7S2 12 2 12ZM12 9a3 3 0 1 0 0 6 3 3 0 0 0 0-6Z" },
  { id: "health", title: "Health", field: "health_profile_ref", group: "Delivery and visibility", description: "Bind the health evidence and freshness profile.", path: "M2 12h5l3-7 4 14 3-7h5" },
  { id: "ci", title: "CI verification", field: "ci_profile_ref", group: "Delivery and visibility", description: "Choose the required checks used to certify a candidate.", path: "M4 4h16v16H4V4ZM8 12l3 3 5-6" },
  { id: "cd", title: "CD promotion", field: "cd_profile_ref", group: "Delivery and visibility", description: "Bind the delivery and promotion gate profile.", path: "M4 18h16M12 18V4M7 9l5-5 5 5" },
  { id: "deployment", title: "Deployment", field: "deployment_profile_ref", group: "Delivery and visibility", description: "Choose the planning, recovery, and verification profile.", path: "M3 6h18v5H3V6ZM3 15h18v5H3v-5ZM7 8h1M7 17h1M17 11v4" },
];


export function capabilityPatch(text: string, capability: ControlCapability): { patch?: Record<string, unknown>; error: string } {
  try {
    const value: unknown = JSON.parse(text);
    if (!value || typeof value !== "object" || Array.isArray(value)) return { error: "Use a JSON object for this capability." };
    const record = value as Record<string, unknown>, keys = Object.keys(record);
    const allowed = capability.includesMode ? [capability.field, "mode"] : [capability.field];
    if (!keys.includes(capability.field) || keys.some(key => !allowed.includes(key))) return { error: `This capability editor accepts only ${allowed.join(" and ")}.` };
    if (capability.includesMode && "mode" in record && !["enforce", "canary", "log_only"].includes(record.mode as string)) return { error: "Choose enforce, canary, or log_only for the control mode." };
    const field = record[capability.field];
    if (capability.multiple) {
      if (!Array.isArray(field) || field.some(item => typeof item !== "string" || !item.trim()) || new Set(field).size !== field.length) return { error: "Use a list of unique, nonempty profile references." };
    } else if (field !== null && (typeof field !== "string" || !field.trim())) return { error: "Use a nonempty profile reference, or null to clear the binding." };
    return { patch: value as Record<string, unknown>, error: "" };
  } catch {
    return { error: "Invalid JSON. Check quotation marks, commas, and brackets." };
  }
}

// Build > New use case (2.K): the use-case record draft POST /v1/admin/use-cases takes. The Controller approves it;
// the one permission is the application-scope grant to the group named here. No allocation, keys or stacks.
// Group granted is a comma list (Builder, Controller and Executor groups); the Gateway client ID is the one the
// owner's printed Cognito command created (O5); the server checks it before it saves the draft.
// The kit and Runtime target are per build (item 20): step 2 asks for them, so the record names none.
export type NewUseCaseFields = { id: string; displayName: string; owner: string; classification: string;
  generator: string; environment: string; group: string; reason: string; clientId: string; spoke: string };
export function newUseCaseDraft(fields: NewUseCaseFields): Wire.PrepareUseCase {
  const value = (key: keyof NewUseCaseFields) => fields[key].trim();
  const missing = (Object.keys(fields) as (keyof NewUseCaseFields)[]).filter(key => key !== "owner" && key !== "classification" && !value(key));
  if (missing.length) throw new Error(`Complete ${missing.join(", ")}.`);
  return {
    use_case: { id: value("id"), use_case_ref: `use-case:${value("id")}`, application_ref: `application:${value("id")}`,
      display_name: value("displayName"), try_agent_target: null, generator: value("generator"),
      owner_ref: value("owner") || null, data_classification_ref: value("classification") || null, spoke_ref: value("spoke"), model_routes: [],
      gateway_client_from_ssm: null, gateway_client_id: value("clientId"), gateway_requests_per_minute: null, tool_calls_per_hour: null,
      kit: null },
    environments: [value("environment")], grants: { application: [...new Set(value("group").split(",").map(item => item.trim()).filter(Boolean))], environment: [] }, reason: value("reason"),
    try_agent_target_name: null, key_arn: null, stage_service_role_arns: [], resource_prefixes: {}, budget_role_names: [],
  };
}
