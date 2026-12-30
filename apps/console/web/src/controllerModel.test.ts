import { describe, expect, it } from "vitest";
import type * as Wire from "./contracts.generated";
import { controlSetsNewestFirst, filterRegistry, registryEntries } from "./controllerModel";

const release = (ref: string, stage: Wire.ReleaseRecord["stage"], evidence: Wire.ReleaseRecord["evidence"], updated: string, bundle = 1) =>
  ({ release_ref: ref, application_ref: `application:${ref}`, candidate_ref: `candidate:${ref}`, stage, evidence, updated_at: updated, bundle_version: bundle }) as Wire.ReleaseRecord;

describe("Registry", () => {
  const records = [release("r-b", "approved", "approved", "2026-11-02T00:00:00Z", 2), release("r-a", "candidate", "pending", "2026-11-03T00:00:00Z"),
    release("r-c", "candidate", "rejected", "2026-11-01T00:00:00Z", 3), release("r-d", "candidate", "approved", "2026-11-04T00:00:00Z")];
  it("flattens registry records and filters by name and exact fields", () => {
    const ref = (name: string) => ({ name, record_id: `id-${name}`, record_version: "1" });
    const withRecords = [{ ...records[0], control_scope_ref: "spoke:payments", registry_records: { prod: { agent: ref("intake"), tool: ref("sql-read") } } },
      { ...records[1], control_scope_ref: "spoke:ops", registry_records: { prod: { agent: ref("advisor") } } }] as Wire.ReleaseRecord[];
    const entries = registryEntries(withRecords);
    expect(entries.map(item => [item.name, item.record_type, item.use_case])).toEqual([["intake", "agent", "application:r-b"], ["sql-read", "tool", "application:r-b"], ["advisor", "agent", "application:r-a"]]);
    expect(filterRegistry(entries, "", { record_type: "agent" }).map(item => item.name)).toEqual(["intake", "advisor"]);
    expect(filterRegistry(entries, "SQL", {}).map(item => item.name)).toEqual(["sql-read"]);
    expect(filterRegistry(entries, "", { spoke: "spoke:ops", record_type: "tool" })).toEqual([]);
  });
  it("lists control-set versions newest first", () => {
    const set = (version: number, created_at: string) => ({ version, created_at }) as Wire.ControlSetVersion;
    expect(controlSetsNewestFirst([set(1, "2026-12-01T00:00:00Z"), set(2, "2026-12-02T00:00:00Z")]).map(item => item.version)).toEqual([2, 1]);
  });
});
