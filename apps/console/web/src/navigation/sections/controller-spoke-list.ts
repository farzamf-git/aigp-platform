// Menu section "Spokes" (/controller/spoke-list), one file per section so the registry reads it as data. Listed for: controller.
import type { MenuSection } from "../registry";
import { personaLabels } from "../personas";

export const section: MenuSection = { id: "controller-spoke-list", label: "Spokes", group: "govern", order: 32.5, href: "/controller/spoke-list", access: personaLabels.controller, plane: "control",
  actions: ["control:read"],
  personas: ["controller"] };
