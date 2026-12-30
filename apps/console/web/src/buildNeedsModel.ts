// Build needs as typed in the Define step, parsed for the preview route: lists from comma text and required whole
// numbers. A missing or non-whole number is an error, never a zero.
import type { BuildNeeds } from "./nativeApi";

export type NeedsText = { tools: string; models: string; maxTokens: string; rpm: string; tpm: string; target: string; modelTarget?: string };

const list = (text: string) => [...new Set(text.split(",").map(item => item.trim()).filter(Boolean))];

export function buildNeeds(text: NeedsText): { needs: BuildNeeds; error?: undefined } | { needs?: undefined; error: string } {
  const numbers = { max_tokens: 0, rpm: 0, tpm: 0 };
  for (const [key, label, value] of [["max_tokens", "max_tokens", text.maxTokens], ["rpm", "RPM", text.rpm], ["tpm", "TPM", text.tpm]] as const) {
    if (!/^\d+$/.test(value.trim()) || Number(value) < 1) return { error: `${label} must be a whole number of 1 or more.` };
    numbers[key] = Number(value);
  }
  if (!list(text.tools).length) return { error: "Name at least one Gateway tool (<target>___<tool>)." };
  if (!text.target.trim()) return { error: "Name the Gateway target the build needs." };
  return { needs: { tools: list(text.tools), models: list(text.models), ...numbers, target_ref: text.target.trim(),
    model_target: text.modelTarget?.trim() || null, model_route: null, guardrail_input: null, agent_flags: {} } };
}

// Control values Build proposes for its use case (field -> value). Build only proposes: the Controller's candidate
// approval saves them as the use case's control set. Empty text proposes nothing.
export type ProposedControls = Record<string, boolean | number | string | (boolean | number | string)[]>;
export function proposedControls(text: string): { controls: ProposedControls; error?: undefined } | { controls?: undefined; error: string } {
  if (!text.trim()) return { controls: {} };
  let value: unknown;
  try { value = JSON.parse(text); } catch { return { error: "Proposed control values are a JSON object: {\"field\": value}." }; }
  if (!value || typeof value !== "object" || Array.isArray(value)) return { error: "Proposed control values are a JSON object: {\"field\": value}." };
  const scalar = (item: unknown) => ["boolean", "number", "string"].includes(typeof item);
  for (const [field, item] of Object.entries(value))
    if (!(scalar(item) || (Array.isArray(item) && item.every(scalar)))) return { error: `${field} is a scalar or a list of scalars.` };
  return { controls: value as ProposedControls };
}

// The CD stage whose Agent Registry Build searches: the use case's environment when it is one of the hub's
// cd.ci_cd.cd_stages, else the dev stage (an edition that deploys dev as its hub environment). "" when unknown.
export function registryStage(environments: string[], stages: string[]): string {
  const named = environments.find(item => stages.includes(item));
  return named ?? (environments.length && stages.includes("dev") ? "dev" : "");
}
