import type { ScopeRef } from "./api";

export function uniqueScopeRefs(scopes: ScopeRef[]) {
  const descriptors = new Map<string, ScopeRef[]>();
  for (const scope of scopes) descriptors.set(scope.safe_ref, [...descriptors.get(scope.safe_ref) ?? [], scope]);
  return [...descriptors.values()].flatMap(items =>
    new Set(items.map(item => JSON.stringify(item))).size === 1 ? [items[0]] : []);
}

// A use-case record's routing scope: its environment, recorded as a child of the application (parent_ref).
const childEnvironment = (item: ScopeRef, application: ScopeRef) => application.scope_type === "application" && item.scope_type === "application"
  && Boolean(item.environment) && item.parent_ref === application.safe_ref && item.security_domain_ref === application.security_domain_ref;

/** A use case's environment scope (a child of a registered application scope) is routing, never another use case. */
export function isEnvironmentChild(item: ScopeRef, scopes: ScopeRef[]) {
  return scopes.some(parent => parent.safe_ref !== item.safe_ref && childEnvironment(item, parent));
}

export function applicationEnvironment(scopes: ScopeRef[], application?: ScopeRef) {
  if (!application) return undefined;
  const children = uniqueScopeRefs(scopes).filter(item => childEnvironment(item, application));
  if (children.length === 1) return children[0];
  const environments = uniqueScopeRefs(scopes).filter(item => item.scope_type === "environment"
    && item.security_domain_ref === application.security_domain_ref);
  const parent = application.parent_ref && environments.find(item => item.safe_ref === application.parent_ref);
  if (parent) return parent;
  if (!application.environment) return undefined;
  const exact = environments.find(item => item.safe_ref === application.environment);
  if (exact) return exact;
  const named = environments.filter(item => item.environment === application.environment);
  return named.length === 1 ? named[0] : undefined;
}

export function workspaceOptions(scopes: ScopeRef[]) {
  scopes = uniqueScopeRefs(scopes);
  // A use case's environment scope is its child, not another use case.
  const applications = scopes.filter(item => item.scope_type === "application" && !isEnvironmentChild(item, scopes));
  const pairs = applications.map(item => {
    const environment = applicationEnvironment(scopes, item);
    const label = environment?.display_name === item.display_name ? `${item.display_name} — application` : item.display_name;
    return { value: item.safe_ref, label, description: environment?.display_name ?? item.environment ?? "Environment unassigned" };
  });
  const standalone = scopes.filter(item => item.scope_type === "environment"
    && !applications.some(application => applicationEnvironment(scopes, application)?.safe_ref === item.safe_ref));
  return [...pairs, ...standalone.map(item => ({ value: item.safe_ref, label: `${item.display_name} — environment`, description: "No application assigned" }))];
}
