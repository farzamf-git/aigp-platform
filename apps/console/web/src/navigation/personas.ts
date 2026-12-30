// Persona mapping: session role names to the five Console personas, and the one owner of their display names.
import { personaOfGroup } from "./personas.generated";
import type { Persona } from "./registry";

// Adapter from session role names to personas. The API reports `console_roles` (identity-admin, admin, builder,
// operator, superuser); the API role `admin` is the Controller. The console-* group map is generated from
// config/roles.json `personas` (personas.generated.ts, wire_contract.py). The Owner (platform) persona is the
// console-identity-admin group (CON-3). Unknown roles map to no persona: fail closed.
const personaOfRole: Record<string, Persona> = {
  ...personaOfGroup,
  "identity-admin": "admin",
  admin: "controller", administrator: "controller",
  builder: "builder",
  operator: "executor",
  superuser: "superuser",
};

// The one owner of persona display names (owner decision 12 Dec): chips, menu headings, assistant and welcome copy
// all read these. Keys follow config/roles.json console_persona.
export const personaLabels: Record<Persona, string> = {
  admin: "Owner (platform)", controller: "Control", builder: "Build", executor: "Execute", superuser: "Super user",
};

const allPersonas: Persona[] = ["admin", "controller", "builder", "executor", "superuser"];

// A wildcard ("*") principal and the super user see every persona's menu; actions still gate each route.
export function personasOf(roles: readonly string[] | undefined, actions: readonly string[] = []): Persona[] {
  const personas = [...new Set((roles ?? []).map(role => personaOfRole[role]).filter((persona): persona is Persona => Boolean(persona)))];
  return actions.includes("*") || personas.includes("superuser") ? allPersonas : personas;
}
