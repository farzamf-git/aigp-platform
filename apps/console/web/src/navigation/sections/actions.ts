// Menu section "Controls in action" (/actions), one file per section so the registry reads it as data. Listed for: executor, controller.
import type { MenuSection } from "../registry";

export const section: MenuSection = { id: "actions", label: "Controls in action", group: "operate", order: 45, href: "/actions", access: "Execute or Control access", plane: "execute",
  actions: ["execute:resilience", "control:activate"],
  personas: ["executor", "controller"] };
