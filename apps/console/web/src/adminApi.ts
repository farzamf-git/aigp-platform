// Admin (Owner) API client: the /v1/admin routes for users, groups, identity providers and settings.
import { api } from "./api";
import type * as Wire from "./contracts.generated";

// Admin screens (plan WP CON-3): users, personas and spokes in the existing AIGP pool, identity providers, settings.
export const adminUsers = () => api<Wire.AdminDirectory>("/v1/admin/users");
export const createAdminUser = (body: Wire.CreateUserRequest) =>
  api<Wire.CreateUserResult>("/v1/admin/users", { method: "POST", body: JSON.stringify(body) });
export const changeAdminGroups = (username: string, body: Wire.MembershipRequest) =>
  api<Wire.MembershipResult>(`/v1/admin/users/${encodeURIComponent(username)}/groups`, { method: "PUT", body: JSON.stringify(body) });
// Disable or enable sign-in for a user in a console-* group; never the caller or the last enabled Super user. The
// Console changes nothing in the shared pool: it returns the owner's commands (an owner step).
export const setAdminUserEnabled = (username: string, body: Wire.EnabledRequest) =>
  api<Wire.EnabledOwnerStep>(`/v1/admin/users/${encodeURIComponent(username)}/enabled`, { method: "PUT", body: JSON.stringify(body) });
// Control > Identity (A28): the pool, its Console groups and the Gateway's JWT authorizer, read only, no secrets.
export type IdentitySummary = { pool: { pool_id: string; region: string }; groups: string[]; groups_complete: boolean;
  gateway_authorizer: { type: string | null; allowed_audience: string[]; allowed_clients: string[]; allowed_scopes: string[]; discovery_url: string | null; read: string } };
export const identitySummary = () => api<IdentitySummary>("/v1/control/identity-summary");
export const identityProviders = () => api<Wire.IdentityProvider[]>("/v1/admin/identity-providers");
export const adminSettings = () => api<Wire.SettingsView>("/v1/admin/settings");
export const saveAdminSettings = (body: Wire.SaveSettingsRequest) =>
  api<Wire.SettingsView>("/v1/admin/settings", { method: "PUT", body: JSON.stringify(body) });

// The groups a membership edit adds and removes; unchanged groups are never sent.
export function membershipChange(current: readonly string[], wanted: readonly string[]): Wire.MembershipRequest {
  return { add: wanted.filter(group => !current.includes(group)), remove: current.filter(group => !wanted.includes(group)) };
}
