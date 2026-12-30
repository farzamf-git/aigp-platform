// Pure models behind the Controller sections (plan WP CON-4); the screens only render them.
import type * as Wire from "./contracts.generated";

// Registry: one row per registry record a release carries (stage -> kind -> record), filtered by name and exact fields.
export type RegistryEntry = Wire.RegistryRecordRef & { record_type: string; stage: string; release_ref: string; use_case: string; spoke: string; release_stage: string; updated_at: string };
export const registryEntries = (records: Wire.ReleaseRecord[]): RegistryEntry[] => records.flatMap(release =>
  Object.entries(release.registry_records).flatMap(([stage, kinds]) => Object.entries(kinds).map(([kind, ref]) => ({
    ...ref, record_type: kind, stage, release_ref: release.release_ref, use_case: release.application_ref, spoke: release.control_scope_ref,
    release_stage: release.stage, updated_at: release.updated_at }))));
export const registryFilterKeys = [["record_type", "Record type"], ["spoke", "Spoke"], ["use_case", "Use case"]] as const;
export type RegistryFilterKey = typeof registryFilterKeys[number][0];
export function filterRegistry(entries: RegistryEntry[], name: string, picks: Partial<Record<RegistryFilterKey, string>>) {
  const needle = name.trim().toLowerCase();
  return entries.filter(item => (!needle || item.name.toLowerCase().includes(needle))
    && registryFilterKeys.every(([key]) => !picks[key] || item[key] === picks[key]));
}

// History: control-set versions, newest first.
export const controlSetsNewestFirst = (versions: Wire.ControlSetVersion[]) => [...versions].sort((left, right) => right.created_at.localeCompare(left.created_at));
