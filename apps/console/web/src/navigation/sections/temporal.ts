// Menu section "Durable workflows" (/temporal); the page says "coming soon" this round. Listed for: executor.
import type { MenuSection } from "../registry";

export const section: MenuSection = { id: "temporal", label: "Durable workflows", group: "operate", order: 80, href: "/temporal", access: "Operations grants", plane: "fleet",
  actions: ["temporal:read"],
  personas: ["executor"] };
