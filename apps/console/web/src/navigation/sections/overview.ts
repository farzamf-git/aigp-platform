// Menu section "Console assistant" (/), one file per section so the registry reads it as data. Listed for: admin, controller, builder, executor, superuser.
import type { MenuSection } from "../registry";

export const section: MenuSection = { id: "overview", label: "Console assistant", group: "start", order: 10, href: "/", access: "Every persona", plane: "fleet", actions: [],
  personas: ["admin", "controller", "builder", "executor", "superuser"] };
