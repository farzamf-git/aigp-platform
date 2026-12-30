// Menu section "Universal controls" (/control, the one Control page), one file per section so the registry reads it as data. Listed for: controller.
import type { MenuSection } from "../registry";
import { personaLabels } from "../personas";

export const section: MenuSection = { id: "control", label: "Universal controls", group: "govern", order: 30, href: "/control", access: personaLabels.controller, plane: "control", actions: ["control:read"],
  personas: ["controller"] };
