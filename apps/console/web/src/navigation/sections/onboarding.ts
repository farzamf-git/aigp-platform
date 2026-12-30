import type { MenuSection } from "../registry";

export const section: MenuSection = { id: "onboarding", label: "Onboarding", group: "operate", order: 40, href: "/onboarding", access: "Onboarding grants", plane: "build",
  actions: ["onboarding:read"],
  // Execute > Onboarding: Allowed to deploy, Check it's live, Onboarded (roadmap journey steps 6a to 6c).
  personas: ["executor"] };
