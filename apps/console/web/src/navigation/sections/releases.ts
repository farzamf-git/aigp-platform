// Not in the menu (owner: Releases becomes a Dashboard tab); /releases and the top bar version link still open it.
import type { MenuSection } from "../registry";

export const section: MenuSection = { id: "releases", label: "Releases", order: 110, href: "/releases", access: "Read access", plane: "releases",
  actions: ["releases:read", "build:read"],
  personas: [] };
