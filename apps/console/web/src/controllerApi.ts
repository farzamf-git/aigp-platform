// Controller section calls (plan WP CON-4): the CTL-1 to CTL-4 routes, no new endpoints.
import { api, type ControlDraft, type ControlProfile } from "./api";
import type * as Wire from "./contracts.generated";

const q = encodeURIComponent;
const post = <T>(path: string, body: unknown) => api<T>(path, { method: "POST", body: JSON.stringify(body) });

// Roll a scope back to an earlier control profile.
export const rollback = (profileRef: string, scope: string) =>
  post<Wire.ControlActivation>(`/v1/control/profiles/${q(profileRef)}/rollback`, { scope_ref: scope });
// Edit then Enforce: a new profile version as a draft, then its activation on the head it was edited on (409 if moved).
export async function enforce(manifest: ControlProfile, expectedHeadVersion: number) {
  const draft = await post<ControlDraft>("/v1/control/drafts", manifest);
  return post<Wire.ControlActivation>(`/v1/control/drafts/${q(draft.draft_ref)}/activate`,
    { expected_digest: draft.effective_digest, expected_head_version: expectedHeadVersion });
}

// The control-set events (saves and activations) recorded for one scope.
export const controlEvents = (scope: string) => api<Wire.ControlEvent[]>(`/v1/control/events?scope_ref=${q(scope)}`);
// Release records for a scope (the Catalogue reads their registry records).
export const releases = (scope: string) => api<Wire.ReleaseRecord[]>(`/v1/control/releases?scope_ref=${q(scope)}`);
// One spoke, every spoke the caller may read, and New spoke (the saga: scope and record, no group in the demo).
export const spoke = (id: string) => api<Wire.SpokeRecord>(`/v1/spokes/${q(id)}`);
export const spokes = () => api<Wire.SpokeRecord[]>("/v1/spokes");
export const createSpoke = (request: Wire.SpokeRequest) => post<Wire.SpokeRecord>("/v1/spokes", request);
export const deleteSpoke = (id: string) => api<Wire.SpokeRecord>(`/v1/spokes/${q(id)}`, { method: "DELETE" });
// Layered control store (roadmap 2.E): per-field hub, spoke, use case and in-effect values; saves are control-set
// versions (signed, audited, applied at runtime). No hub version and no second approval.
export const controlLayers = (scope: string, control?: string) =>
  api<Wire.LayeredControlRead>(`/v1/control/layers?scope_ref=${q(scope)}${control ? `&control=${q(control)}` : ""}`);
export const saveControlSet = (request: Wire.ControlSetSave) => post<Wire.ControlSetSaved>("/v1/control/control-sets", request);
