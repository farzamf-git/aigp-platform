// Not in the menu: Universal controls moved to /control. The route stays for links into the controller workspace.
import type { MenuSection } from "../registry";
import { personaLabels } from "../personas";

export const section: MenuSection = { id: "controller-universal", label: "Universal controls", order: 32, href: "/controller/universal", access: personaLabels.controller, plane: "control",
  actions: ["control:read"],
  personas: [] };
