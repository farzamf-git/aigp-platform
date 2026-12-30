// Control page model (roadmap 2.B): groups the layered control read (GET /v1/control/layers) by control, turns
// edits into a ControlSetSave for one level, and formats values. The store decides tighten-only; this only shows.
import type * as Wire from "./contracts.generated";

export type Level = Wire.ControlLevel;
export type FieldLayers = Wire.ControlFieldLayers;

// Fields are named "<control>.<field>"; a field without a known prefix belongs to no box.
// The renderer's fields (rate.*, tools.*, budget.*) sit in the catalogue boxes that own them. The seeded hub fields
// (control_seed.json: guardrails.*, finops.*, ci.*, cd.*, deployment.*, observability.*, identity.*, registry.*,
// gateway.*) carry their box's own id; models.* (routes, fallback, drills) sits in the routing spine.
export const BOX_OF: Record<string, string> = { rate: "rate-limits", tools: "policies", budget: "finops", models: "routing" };
// Fields whose box is not their prefix: the two registry profile refs (A10), the deployment edition (shown read only in
// Owner > Settings, edited in the hub editor) and the hub max_tokens.
const FIELD_BOX: Record<string, string> = { "registry.profiles.policy_profile_refs": "policies", "registry.profiles.contract_profile_refs": "contracts",
  max_tokens: "rate-limits" };
export const controlOf = (field: string) => { if (field in FIELD_BOX) return FIELD_BOX[field]; if (field.startsWith("deployment.edition.")) return "edition";
  const prefix = field.includes(".") ? field.slice(0, field.indexOf(".")) : ""; return BOX_OF[prefix] ?? prefix; };
export const fieldsOf = (fields: FieldLayers[], control: string) => {
  const prefixed = fields.filter(item => controlOf(item.field) === control);
  // A read filtered by ?control= may return bare field names; then every returned field is this control's.
  return prefixed.length || fields.some(item => controlOf(item.field)) ? prefixed : fields;
};

// null and undefined mean "this layer does not set it".
export const isSet = (value: unknown) => value !== null && value !== undefined;
export const show = (value: unknown) => !isSet(value) ? "" : typeof value === "string" ? value : JSON.stringify(value);
// Editor text back to a value: JSON when it parses (numbers, booleans, lists), else the plain string.
export function parse(text: string): unknown {
  try { return JSON.parse(text); } catch { return text; }
}

const layerKey = { hub: "hub", spoke: "spoke", "use-case": "use_case" } as const;
export const valueAt = (item: FieldLayers, level: Level) => item[layerKey[level]];

// A field whose own-layer value is set but not in effect: the store kept a stricter layer's value.
export const notInEffect = (item: FieldLayers, level: Level) => level !== "hub" && isSet(valueAt(item, level)) && item.in_effect_level !== level;

export type Change = { field: string; old: unknown; next: unknown };
// Edits whose value differs from what the level holds now.
export function changes(fields: FieldLayers[], level: Level, edits: Record<string, string>): Change[] {
  return Object.entries(edits).flatMap(([field, text]) => {
    const old = fields.find(item => item.field === field), was = old ? valueAt(old, level) : undefined;
    const next = text.trim() === "" ? null : parse(text);
    return show(next) === show(was) ? [] : [{ field, old: was ?? null, next }];
  });
}

// The level's whole control set after the edits: its current own values, edits applied, cleared values dropped.
export function controlSetSave(read: Wire.LayeredControlRead, level: Level, edits: Record<string, string>, reason: string): Wire.ControlSetSave {
  const controls: Record<string, unknown> = {};
  for (const item of read.fields) if (isSet(valueAt(item, level))) controls[item.field] = valueAt(item, level);
  for (const change of changes(read.fields, level, edits)) {
    if (isSet(change.next)) controls[change.field] = change.next; else delete controls[change.field];
  }
  const head = level === "hub" ? read.hub : level === "spoke" ? read.spoke : read.use_case;
  const scope_ref = head?.scope_ref ?? (level === "hub" ? "hub" : level === "spoke" ? read.spoke_ref : read.use_case_ref);
  if (!scope_ref) throw new Error("No spoke is read here; choose a spoke first.");
  return { level, scope_ref, expected_version: head?.version ?? 0, controls, reason: reason.trim() };
}
