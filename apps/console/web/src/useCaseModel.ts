import type { FleetDeployment, ScopeRef, session } from "./api";
import type * as Wire from "./contracts.generated";
import { applicationEnvironment, isEnvironmentChild } from "./workspaceModel";
import { deploymentNeedsAttention, deploymentObservation } from "./operationsModel";

export type PortfolioPrincipal = Awaited<ReturnType<typeof session>>;
export type UseCaseWorkspace = {
  safeRef: string;
  applicationRef: string;
  environmentRef: string;
  // The application an environment child scope belongs to: the server's grant of it covers the environment.
  environmentParentRef?: string;
  securityDomainRef: string;
  label: string;
  environmentLabel: string;
  deployments: FleetDeployment[];
  canObserve: boolean;
  inventoryJoinStatus: "resolved" | "ambiguous" | "conflicting-records";
};
export type UseCaseGroup = {
  key: string;
  applicationRef: string;
  securityDomainRef: string;
  label: string;
  workspaces: UseCaseWorkspace[];
};
export type UseCaseFilter = "all" | "running" | "attention" | "registered" | "unobserved";

/** Validate the fields this portfolio consumes before query success or rendering. */
export function checkedFleetInventory(value: unknown): FleetDeployment[] {
  const text = (item: unknown): item is string => typeof item === "string" && item.length > 0;
  const nullableText = (item: unknown) => item === null || typeof item === "string";
  const references = (item: unknown) => Array.isArray(item) && item.every(text);
  const object = (item: unknown): item is Record<string, unknown> => typeof item === "object" && item !== null && !Array.isArray(item);
  const setup = (item: unknown) => item === null || object(item)
    && ["application_ref", "system_ref", "use_case", "owner_ref", "sdk_ref", "runtime_ref"].every(field => text(item[field]));
  const valid = Array.isArray(value) && value.every(item => object(item)
    && ["application_ref", "environment", "deployment_ref", "system_ref", "release_id", "target_ref", "candidate_ref",
      "review_ref", "source_revision", "control_profile_ref", "deployed_by_ref", "health_status"].every(field => text(item[field]))
    && ["evidence_refs", "lineage_refs"].every(field => references(item[field]))
    && ["runtime_observation_ref", "runtime_owner_ref", "runtime_source", "runtime_observed_at", "runtime_expires_at"].every(field => nullableText(item[field]))
    && ["current", "superseded"].includes(item.deployment_status as string)
    && ["reference-deployed", "running", "stopped", "unknown"].includes(item.runtime_status as string)
    && ["unknown", "fresh", "stale"].includes(item.telemetry_status as string)
    && setup(item.delivery_setup_snapshot));
  if (!valid) throw new Error("Deployment inventory returned an invalid response. Retry loading or contact its owner.");
  return value as FleetDeployment[];
}

/** A workspace ref is granted directly, by "*", or (an environment child scope) by its parent application grant. */
export function workspaceRefGranted(grants: readonly string[], workspace: UseCaseWorkspace, ref: string) {
  return grants.includes(ref) || grants.includes("*")
    || (ref === workspace.environmentRef && Boolean(workspace.environmentParentRef) && grants.includes(workspace.environmentParentRef!));
}

/** Fleet uses canonical application/environment authority, including allocated applications. */
export function workspaceReadAllowed(principal: PortfolioPrincipal | undefined, workspace: UseCaseWorkspace, action: string) {
  if (!principal || !workspace.applicationRef || !workspace.environmentRef
    || !principal.actions.some(value => value === action || value === "*")) return false;
  const grants = principal.action_scope_refs
    ? principal.action_scope_refs[action] ?? principal.action_scope_refs["*"] ?? []
    : principal.scope_refs;
  return [workspace.applicationRef, workspace.environmentRef].every(ref => workspaceRefGranted(grants, workspace, ref));
}
export function workspaceCanObserve(principal: PortfolioPrincipal | undefined, workspace: UseCaseWorkspace) {
  return ["fleet:read", "execute:read"].some(action => workspaceReadAllowed(principal, workspace, action));
}
export function workspaceViewAllowed(principal: PortfolioPrincipal | undefined, workspace: UseCaseWorkspace, action: string) {
  if (!principal || !principal.actions.some(value => value === action || value === "*")) return false;
  const grants = principal.action_scope_refs
    ? principal.action_scope_refs[action] ?? principal.action_scope_refs["*"] ?? []
    : principal.scope_refs;
  const required = [workspace.safeRef, workspace.applicationRef];
  if (["fleet:read", "execute:read"].includes(action)) required.push(workspace.environmentRef);
  return required.every(ref => ref && workspaceRefGranted(grants, workspace, ref));
}

export function certifiedSetup(row: FleetDeployment) {
  const setup = row.delivery_setup_snapshot;
  return setup?.application_ref === row.application_ref && setup.system_ref === row.system_ref ? setup : undefined;
}

/** Never join by display name, environment label, or application alone. */
export function useCasePortfolio(scopes: ScopeRef[], rows: FleetDeployment[], principal?: PortfolioPrincipal): UseCaseGroup[] {
  const descriptors = new Map<string, ScopeRef[]>();
  for (const scope of scopes) descriptors.set(scope.safe_ref, [...descriptors.get(scope.safe_ref) ?? [], scope]);
  const unique = [...descriptors.values()].flatMap(items => {
    const fingerprints = new Set(items.map(item => JSON.stringify(item)));
    return fingerprints.size === 1 ? [items[0]] : [];
  });
  // An environment child scope is its application's routing scope: never a second use case.
  const workspaces: UseCaseWorkspace[] = unique.filter(scope => scope.scope_type === "application"
    && !isEnvironmentChild(scope, unique)).map(scope => {
    const domainScopes = unique.filter(item => item.security_domain_ref === scope.security_domain_ref);
    const environment = applicationEnvironment(domainScopes, scope);
    const applicationRef = scope.safe_ref;
    const environmentRef = environment?.safe_ref ?? "";
    const workspace: UseCaseWorkspace = {
      safeRef: scope.safe_ref, applicationRef, environmentRef, securityDomainRef: scope.security_domain_ref,
      environmentParentRef: environment?.parent_ref === applicationRef ? applicationRef : undefined,
      label: scope.display_name || applicationRef,
      environmentLabel: environment?.display_name || environmentRef || "Environment unassigned",
      deployments: [], canObserve: false, inventoryJoinStatus: "resolved",
    };
    workspace.canObserve = workspaceCanObserve(principal, workspace);
    return workspace;
  });
  for (const workspace of workspaces) {
    const matches = workspaces.filter(item => item.applicationRef === workspace.applicationRef
      && item.environmentRef === workspace.environmentRef);
    if (!workspace.securityDomainRef || !workspace.environmentRef || matches.length !== 1)
      workspace.inventoryJoinStatus = "ambiguous";
  }
  const deploymentRecords = new Map<string, FleetDeployment[]>();
  for (const row of rows) deploymentRecords.set(row.deployment_ref, [...deploymentRecords.get(row.deployment_ref) ?? [], row]);
  for (const records of deploymentRecords.values()) {
    // Conflicting records cannot establish a deployment's ownership or current state.
    if (new Set(records.map(row => JSON.stringify(row))).size !== 1) {
      for (const row of records) for (const workspace of workspaces) {
        if (workspace.applicationRef === row.application_ref && workspace.environmentRef === row.environment)
          workspace.inventoryJoinStatus = "conflicting-records";
      }
      continue;
    }
    const row = records[0];
    // The wire record has no security domain. Any ambiguous ownership must fail closed.
    const matches = workspaces.filter(workspace => workspace.applicationRef === row.application_ref
      && workspace.environmentRef === row.environment);
    if (matches.length !== 1 || !matches[0].securityDomainRef || !matches[0].canObserve) continue;
    matches[0].deployments.push(row);
  }
  const groups = new Map<string, UseCaseGroup>();
  for (const workspace of workspaces) {
    const key = JSON.stringify([workspace.securityDomainRef, workspace.applicationRef]);
    const group = groups.get(key) ?? {
      key, applicationRef: workspace.applicationRef, securityDomainRef: workspace.securityDomainRef,
      label: workspace.label, workspaces: [],
    };
    group.workspaces.push(workspace);
    groups.set(key, group);
  }
  for (const group of groups.values()) {
    const names = [...new Set(group.workspaces.flatMap(workspace => workspace.deployments
      .filter(row => row.deployment_status === "current").map(row => certifiedSetup(row)?.use_case?.trim()).filter(Boolean)))];
    if (group.label === group.applicationRef && names.length === 1) group.label = names[0]!;
  }
  return [...groups.values()];
}

export function workspaceCounts(workspace: UseCaseWorkspace, now = Date.now()) {
  const current = workspace.deployments.filter(row => row.deployment_status === "current");
  return {
    registered: current.length,
    running: current.filter(row => deploymentObservation(row, now) === "Observed running").length,
    attention: current.filter(row => deploymentNeedsAttention(row, now)).length,
    unobserved: current.filter(row => deploymentObservation(row, now) === "No runtime observation").length,
  };
}
export function filterUseCases(groups: UseCaseGroup[], search: string, environment: string, state: UseCaseFilter,
  observationsAvailable: boolean, now = Date.now()) {
  const needle = search.trim().toLocaleLowerCase();
  return groups.map(group => ({
    ...group, workspaces: group.workspaces.filter(workspace => {
      if (environment && workspace.environmentRef !== environment) return false;
      const searchable = [group.label, group.applicationRef, group.securityDomainRef, workspace.label, workspace.environmentLabel,
        ...workspace.deployments.flatMap(row => [row.system_ref, row.release_id, row.target_ref,
          certifiedSetup(row)?.use_case ?? "", certifiedSetup(row)?.owner_ref ?? "", row.runtime_owner_ref ?? ""])];
      if (needle && !searchable.some(value => value.toLocaleLowerCase().includes(needle))) return false;
      if (state === "all") return true;
      if (!observationsAvailable || !workspace.canObserve || workspace.inventoryJoinStatus !== "resolved") return false;
      return workspaceCounts(workspace, now)[state] > 0;
    }),
  })).filter(group => group.workspaces.length);
}

// Item 36: every change to a use case is a new generation (a new use-case id) under the same display name.
export type GenerationStatus = "current" | "live" | "retired" | "pending";
export type Generation = { record: Wire.UseCaseRecord; status: GenerationStatus };
export type GenerationGroup = { name: string; current?: Wire.UseCaseRecord; generations: Generation[] };

/** Group the use-case record versions by display name: one row per generation (its newest decided version, else its
 * pending draft); the newest approved generation is current, an older approved one is live (it may be retired). */
export function generationGroups(records: readonly Wire.UseCaseRecord[]): GenerationGroup[] {
  const byId = new Map<string, Wire.UseCaseRecord>();
  for (const item of [...records].sort((a, b) => a.version - b.version)) {
    const seen = byId.get(item.use_case.id);
    if (!seen || item.status !== "pending" || seen.status === "pending") byId.set(item.use_case.id, item);
  }
  const groups = new Map<string, Wire.UseCaseRecord[]>();
  for (const item of byId.values()) groups.set(item.use_case.display_name, [...(groups.get(item.use_case.display_name) ?? []), item]);
  return [...groups].map(([name, items]) => {
    const current = items.filter(item => item.status === "approved")
      .sort((a, b) => String(a.approved_at ?? "").localeCompare(String(b.approved_at ?? ""))).at(-1);
    const generations = items.map(record => ({ record, status: (record === current ? "current" : record.status === "approved" ? "live"
      : record.status) as GenerationStatus }));
    return { name, current, generations };
  }).sort((a, b) => a.name.localeCompare(b.name));
}
