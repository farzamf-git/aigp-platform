// Console shell: the routes, scope picker, side navigation and access guards around every screen.
import { useEffect, useState, type ReactNode } from "react";
import { useIsMutating, useQuery } from "@tanstack/react-query";
import { Link as RouterLink, Navigate, Route, Routes, useLocation, useNavigate } from "react-router-dom";
import { Alert, AppLayout, Box, BreadcrumbGroup, Button, Container, ExpandableSection, Header, HelpPanel, SegmentedControl, SpaceBetween, Spinner, TopNavigation, Select } from "@cloudscape-design/components";
import * as api from "./api";
import { useSession } from "./session";
import { BuildPage } from "./BuildPage";
import { Lineage, Releases } from "./Execution";
import { DASHBOARD_CHOICES, dashboardTab } from "./operationsModel";
import { OperationsDashboard, HumanReviewPlane } from "./OperationsDashboard";
import { AssistantCabinet, assistantSection } from "./AssistantCabinet";
import { AssistantReviewContext } from "./AssistantReview";
import { ScopeContext, UseCaseFilterContext, type UseCaseFilter, Empty, ErrorMessage, usePermission, useScope } from "./ui";
import { DeliveryMap, PlaneMark, PortfolioLink, RequestMap } from "./ConsoleVisuals";
import { AigpDetail, AigpInspectionContext, AigpLink } from "./PlatformExplorer";
import { platformCatalog } from "./platformCatalog";
import { applicationEnvironment, isEnvironmentChild, uniqueScopeRefs, workspaceOptions } from "./workspaceModel";
import { EnterpriseNavigation } from "./EnterpriseNavigation";
import { ObserverPlatform } from "./ObserverPlatform";
import { menuSection, menuSections, personaGroups } from "./navigation/registry";
import { personaLabels, personasOf } from "./navigation/personas";
import { RecentWorkAndHandoffs } from "./WorkspaceActivity";
import { ControlLayers } from "./ControlLayers";
import { BoxedPage } from "./Boxes";
import { ControlsInAction, DurableComingSoon, ExecuteOnboarding, useDeployRunning } from "./ExecuteWorkspace";
import { ControllerWorkspace, type ControllerView } from "./ControllerWorkspace";
import { AdminWorkspace } from "./AdminWorkspace";
import * as controller from "./controllerApi";
import { UseCasesContext } from "./UseCases";
import "./EnterpriseShell.css";
import "./PlaneTheme.css";

const controllerViews: ControllerView[] = ["overview", "universal", "spoke-list", "spokes", "registry", "reviews"];
// Section ids come from the menu registry (navigation/sections), so a new section is a new file.
type Section = string;
export function visibleSections(principal: Awaited<ReturnType<typeof api.session>> | undefined): Section[] {
  if (!principal) return [];
  const actions = new Set(principal.actions);
  const result: Section[] = principal.visible_sections?.length
    ? principal.visible_sections.filter(section => ["overview", "control", "build", "fleet", "releases", "dashboard", "observability", "hitl"].includes(section)) as Section[]
    : ["overview", "releases"];
  if (!principal.visible_sections?.length) {
    if (actions.has("*") || actions.has("control:activate")) result.push("control");
    if (actions.has("*") || actions.has("build:edit")) result.push("build");
  }
  if (actions.has("*") || actions.has("control:read")) result.push("control", ...controllerViews.map(view => `controller-${view}`));
  if (actions.has("*") || actions.has("build:read")) result.push("build");
  if (actions.has("*") || actions.has("execute:read") || actions.has("fleet:read")) result.push("fleet", "dashboard", "observability", "hitl");
  if (actions.has("*") || actions.has("build:read") || actions.has("control:read")) result.push("dashboard");
  if (actions.has("*") || actions.has("onboarding:read")) result.push("onboarding");
  if (actions.has("*") || actions.has("execute:resilience") || actions.has("control:activate")) result.push("actions");
  if (actions.has("*") || actions.has("temporal:read")) result.push("temporal");
  if (actions.has("*") || actions.has("identity:read")) result.push("admin-users", "admin-personas", "admin-identity");
  if (actions.has("*") || actions.has("settings:read")) result.push("admin-settings");
  return [...new Set(result)];
}
// Execute > Controls in action (A33, A41): the controls in effect, read only, for the hub or a spoke (the use case
// from the scope picker), then the Traffic box (Pause, Drain, Disable tool, Roll back; Resume is Controller-only).
function ControlsInActionPage() {
  const [level, setLevel] = useState<"hub" | "spoke">("hub");
  return <SpaceBetween size="l"><Header variant="h1" description="The controls in effect, read only, and live traffic controls for each running use case. Each action writes a Cedar rule and shows pending until it reads back ACTIVE. Resume stays Controller-only.">Controls in action</Header>
    <SegmentedControl label="Controls at" selectedId={level} onChange={({ detail }) => setLevel(detail.selectedId as "hub" | "spoke")}
      options={[{ id: "hub", text: "Hub" }, { id: "spoke", text: "Spoke" }]} />
    <BoxedPage><ControlLayers key={level} level={level} readOnly /></BoxedPage>
    <ControlsInAction /></SpaceBetween>;
}
function Guard({ allowed, children, unscoped = false }: { allowed: boolean; children: ReactNode; unscoped?: boolean }) {
  const scope = useScope();
  if (!scope.ref && !unscoped) return <Alert type="info">No use case exists yet, or none is assigned to you. This page fills in once a use case is onboarded (Build &gt; New build) or an administrator grants you access.</Alert>;
  return allowed ? children : <Container header={<Header variant="h1">Access restricted</Header>}><SpaceBetween size="m">
    <div className="restricted-journey"><PlaneMark plane="control" /><div><strong>This workspace requires an assigned role</strong><span>Your role does not include this workspace. No privileged data was requested.</span></div></div>
    <RouterLink to="/">Return to overview</RouterLink>
  </SpaceBetween></Container>;
}
// The start page is the Console assistant and nothing else (owner items 5 and 13): the chat box with permission tasks.
function AssistantStart({ assistant }: { assistant: ReactNode }) {
  return <section aria-label="Console assistant" className="assistant-start"><h1 className="visually-hidden">Console assistant</h1>{assistant ?? <Alert type="info">No use case is visible to you yet, so the assistant has nothing to read.</Alert>}</section>;
}
function ArchitectureCabinet() {
  const [view, setView] = useState("lifecycle");
  return <HelpPanel header={<Header variant="h2">Architecture</Header>}><SpaceBetween size="l">
    <div className="cabinet-tabs" aria-label="Architecture views">{[
      ["lifecycle", "Lifecycle"], ["request", "Request"], ["evidence", "Evidence"],
    ].map(([id, label]) => <button type="button" key={id} aria-pressed={view === id} onClick={() => setView(id)}>{label}</button>)}</div>
    {view === "lifecycle" && <><ol className="architecture-flow" aria-label="AIGP architecture">
      <li data-plane="control"><strong>Control</strong><span>Enterprise bindings, application profiles, approvals</span></li>
      <li data-plane="build"><strong>Build</strong><span>Agent composition, contracts, validation, signed CI</span></li>
      <li data-plane="execute"><strong>Execute</strong><span>Nomination, reviewed plan, deployment, verification</span></li>
      <li data-plane="fleet"><strong>Fleet</strong><span>Verified releases and adopter runtime observations</span></li>
    </ol><DeliveryMap /></>}
    {view === "request" && <RequestMap compact />}
    {view === "evidence" && <SpaceBetween size="m"><Header variant="h3">Separate evidence planes</Header>
      <ol className="architecture-flow">
        <li><AigpLink aigp="observability">Operational telemetry</AigpLink><span>Linked traces, logs, metrics, and freshness</span></li>
        <li><AigpLink aigp="identity">Authority audit</AigpLink><span>Unsampled authentication, authorization, delegation, and review facts</span></li>
        <li><AigpLink aigp="testing">Certification evidence</AigpLink><span>Capability, artifact, scenario, and provider-bound proofs</span></li>
        <li><AigpLink aigp="aws">Provider activity</AigpLink><span>Service API actors and bounded resource/request references</span></li>
      </ol><p>A trace or journey reference does not grant authority. An installed capability does not prove configuration, wiring, testing, or a live provider outcome.</p></SpaceBetween>}
    <div className="architecture-foundation"><strong>Provider-neutral SDK and adopter ports</strong><p>Identity · authorization · capability profiles · CI · deployment · evidence · runtime inventory</p></div>
    <ExpandableSection headerText="Inspect ownership and adoption">
      <p>The Console composes owner capabilities. AWS hosting and the reference worker are adapters; they do not define the enterprise's agents.</p>
      <div className="aigp-link-list"><AigpLink aigp="core">Composition core</AigpLink><AigpLink aigp="config">Configuration</AigpLink>
        <AigpLink aigp="testing">Certification</AigpLink></div>
    </ExpandableSection><PortfolioLink />
  </SpaceBetween></HelpPanel>;
}
function GuidesCabinet({ section }: { section: string }) {
  const content: Record<string, { title: string; steps: string[] }> = {
    control: { title: "Govern a capability", steps: ["Select a capability and its owner profile references.", "Save the universal controls that application profiles must retain.", "Create, resolve, and simulate an application profile draft.", "Activate its exact digest. Existing builds must rebind and recertify."] },
    build: { title: "Build and nominate", steps: ["Inspect the locked inherited controls.", "Apply a use case, owner, registered runtime, SDK, orchestration, identity, budget and required gates.", "Compose agents, connections and their contracts.", "Review editable configuration and the starter bundle.", "Validate and submit to CI. Certification binds the applied setup and every required gate.", `Nominate the signed candidate for a target. The ${personaLabels.executor} persona owns execution.`] },
    execute: { title: "Deploy an exact plan", steps: ["Select a nominated candidate and its target.", "Prepare and inspect readiness, effects, source, and controls.", "Approve the exact unexpired plan.", "Execute and inspect independent verification.", "Use Dashboards to distinguish deployment evidence from current activity.", "Retire an unused nomination to withdraw it from promotion; existing deployments remain in the lineage."] },
    dashboard: { title: "Inspect architecture and health", steps: ["Choose a dashboard. Fleet architecture starts with no group selected.", "Choose an architectural group, then a capability.", "Select an instance to inspect its version, original owner, use case and cost provenance.", "Follow linked events and evidence in the resource inspector.", "Switch to Health & attention, FinOps or Models for focused observations.", "Missing or expired evidence requires an adopter observation; it is not a healthy result."] },
    observability: { title: "Follow operational evidence", steps: ["Find an authorized resource by name, capability or reference.", "Inspect persisted events, bounded trace spans, redacted logs and verification evidence.", "Follow source, observation time and lineage before interpreting a result.", "Native traces and logs require an adopter telemetry adapter."] },
    hitl: { title: "Resolve human decisions", steps: ["Inspect waiting reviews, expiry and escalation.", "Select a review and inspect its exact digest and lineage.", "Review a reason and decision before applying it.", `The ${personaLabels.executor} persona needs explicit decision authority and a configured adopter resolver.`, "A stale decision requires a fresh review; no helper response resolves it automatically."] },
    fleet: { title: "Inspect a deployment", steps: ["Identify the current release, target, owner, and source.", "Check observation time and freshness.", "Inspect the certified setup and immutable lineage.", "Unknown runtime activity requires an adopter inventory connection."] },
    releases: { title: "Inspect platform and agents", steps: ["AIGP platform lists immutable signed SDK packages.", "Deployed agents shows verified system releases and superseded versions.", "Inspect source, controls, owner, environment, and evidence."] },
  };
  const guide = content[section] ?? { title: "Choose your workspace", steps: [`${personaLabels.admin}: manage users, personas, spokes, identity providers and settings.`, `${personaLabels.controller}: govern universal controls, spoke controls and candidate reviews.`, `${personaLabels.builder}: compose, validate, certify, and nominate.`, `${personaLabels.executor}: review, approve, promote, execute, and verify.`, `${personaLabels.superuser}: sees every persona menu; each action still needs its grant.`, "Choose one application/environment pair. Your granted scopes determine access."] };
  const aigpCapabilities: Record<string, string[]> = {
    control: ["gateway", "identity", "policies", "contracts", "guardrails", "context", "finops", "hitl", "observability", "health"],
    build: ["core", "config", "registry", "prompts", "orchestration", "inference", "memory", "ci", "testing"],
    execute: ["cd", "deployment", "iam", "health", "testing"],
    fleet: ["health", "observability", "agentcore_runtime"],
    dashboard: ["core", "gateway", "registry", "identity", "health", "finops", "inference"],
    observability: ["observability", "health", "testing"],
    hitl: ["hitl", "identity", "policies"],
    releases: ["ci", "cd", "testing"],
  };
  return <HelpPanel header={<Header variant="h2">Guides</Header>}><SpaceBetween size="m"><Header variant="h3">{guide.title}</Header><ol className="guide-steps">{guide.steps.map(step => <li key={step}>{step}</li>)}</ol>
    <ExpandableSection headerText="Explore the owning capabilities"><div className="aigp-link-list">{(aigpCapabilities[section] ?? ["core", "identity", "testing"]).map(aigp =>
      <AigpLink key={aigp} aigp={aigp}>{aigp.replaceAll("_", " ")}</AigpLink>)}</div></ExpandableSection>
  </SpaceBetween></HelpPanel>;
}
function LineageCabinet() {
  return <HelpPanel header={<Header variant="h2">Lineage</Header>}><SpaceBetween size="m">
    <Lineage refs={[{ label: "Source", value: "Exact revision" }, { label: "Controls", value: "Active profile + universal digest" }, { label: "Build", value: "Certified system snapshot" }, { label: "Nomination", value: "Builder + target" }, { label: "Decision", value: "Human approval + exact plan" }, { label: "Execution", value: "Provider operation + evidence" }]} />
    <ExpandableSection headerText="Inspect lineage rules"><p>Select a deployment in Execute or Fleet to inspect its actual references, certified setup, actor, and evidence. Cleanup preserves this history.</p>
      <div className="aigp-link-list"><AigpLink aigp="ci">Artifact binding</AigpLink><AigpLink aigp="cd">Promotion history</AigpLink><AigpLink aigp="identity">Decision authority</AigpLink></div>
    </ExpandableSection>
  </SpaceBetween></HelpPanel>;
}
// The Dashboard's breadcrumb: Execute › Dashboards, then the open section or ?tab= page.
function dashboardCrumbs(search: string) {
  const tab = new URLSearchParams(search).get("tab"), section = dashboardTab(search);
  const last = tab === "releases" ? "Releases" : tab === "controls" ? "Controls in action"
    : section && section !== "overview" ? DASHBOARD_CHOICES.find(choice => choice.id === section)?.label : undefined;
  return [{ text: "Execute", href: "/dashboard" }, { text: "Dashboards", href: "/dashboard" },
    ...(last ? [{ text: last, href: `/dashboard?${search.replace(/^\?/, "")}` }] : [])];
}
// The signed-in Console: loads scopes and the session, then renders the shell and routes.
export function App() {
  const location = useLocation(), navigate = useNavigate(), session = useSession();
  const scopes = useQuery({ queryKey: ["scopes"], queryFn: api.scopes });
  const principal = useQuery({ queryKey: ["session"], queryFn: api.session });
  const [selected, setSelected] = useState(new URLSearchParams(location.search).get("application") ?? sessionStorage.getItem("aigp.console.scope") ?? "");
  const [navigationOpen, setNavigationOpen] = useState(window.innerWidth >= 688);
  const [drawerId, setDrawerId] = useState<string | null>(null);
  const [inspectedAigp, setInspectedAigp] = useState("core");
  const [assistantReview, setAssistantReview] = useState<api.AssistantProposal | null>(null);
  const [assistantSystemRef, setAssistantSystemRef] = useState<string | null>(null);
  const dispatching = useIsMutating() > 0;
  const sections = visibleSections(principal.error ? undefined : principal.data);
  const authorizedScopes = uniqueScopeRefs(scopes.data ?? []);
  const options = workspaceOptions(authorizedScopes);
  // Default is the whole platform (owner item 6); a deep link to one use case, or the reader's earlier choice this session, narrows it.
  const [filter, setFilter] = useState<UseCaseFilter>(() => { const saved = JSON.parse(sessionStorage.getItem("aigp.console.search") ?? "{}") as Partial<UseCaseFilter>;
    return new URLSearchParams(location.search).has("application") ? { mode: "use-case", ref: selected }
      : saved.mode === "spoke" || saved.mode === "use-case" ? { mode: saved.mode, ref: saved.ref ?? "" } : { mode: "platform", ref: "" }; });
  // One spoke (owner item 19): the spokes, and each spoke's use cases from their records (use_case.spoke_ref).
  const spokes = useQuery({ queryKey: ["spokes"], queryFn: controller.spokes, enabled: filter.mode === "spoke" });
  const records = useQuery({ queryKey: ["use-case-records"], queryFn: api.useCaseRecords, enabled: filter.mode === "spoke" });
  const spokeOptions = (spokes.data ?? []).map(item => ({ value: item.scope_ref, label: item.display_name, description: item.scope_ref }));
  const spokeApplications = (ref: string) => new Set((records.data ?? []).filter(item => item.use_case.spoke_ref === ref).map(item => item.use_case.application_ref));
  // Every page lists only the chosen spoke's use cases (and their environments); other scope types stay.
  const spokeRef = filter.mode === "spoke" ? filter.ref || spokeOptions[0]?.value || "" : "";  // the first spoke until one is picked
  const inSpoke = filter.mode === "spoke" ? spokeApplications(spokeRef) : undefined;
  const spokeScopes = inSpoke && authorizedScopes.filter(item => inSpoke.has(item.safe_ref) || Boolean(item.parent_ref && inSpoke.has(item.parent_ref)));
  const visibleScopes = spokeScopes ? authorizedScopes.filter(item => spokeScopes.includes(item) || spokeScopes.some(child => child.parent_ref === item.safe_ref)
    || !["application", "environment"].includes(item.scope_type)) : authorizedScopes;
  // A use case's environment scope (live type "application", a child of the application) selects its use case, so its
  // grants (held on the application) still gate the menu.
  const chosenScope = authorizedScopes.find(item => item.safe_ref === selected);
  const selectedScope = chosenScope && isEnvironmentChild(chosenScope, authorizedScopes)
    ? authorizedScopes.find(item => item.safe_ref === chosenScope.parent_ref) : chosenScope;
  const selectedApplication = selectedScope?.scope_type === "application" ? selectedScope : selectedScope?.scope_type === "environment"
    ? authorizedScopes.find(item => item.scope_type === "application" && applicationEnvironment(authorizedScopes, item)?.safe_ref === selectedScope.safe_ref)
    : undefined;
  const scope = selectedApplication ?? authorizedScopes.find(item => item.safe_ref === options[0]?.value);
  const application = scope?.scope_type === "application" ? scope : undefined;
  const environment = applicationEnvironment(authorizedScopes, application) ?? (scope?.scope_type === "environment" ? scope : undefined);
  const canonicalApplication = application?.safe_ref ?? "";
  const canonicalEnvironment = environment?.safe_ref ?? "";
  const current = location.pathname.split("/")[1] || "overview";
  // The page takes the colour of the one persona whose menu lists it (Owner, Control, Build, Execute); shared pages stay neutral.
  const page = menuSections.find(section => section.href !== "/" && (location.pathname === section.href || location.pathname.startsWith(`${section.href}/`))) ?? menuSection(current);
  const pagePlane = page?.personas.length === 1 ? personaGroups.find(group => group.persona === page.personas[0])?.plane
    : page && !page.personas.length ? page.plane : "overview";
  const legacyFleetParameters = new URLSearchParams(location.search);
  if (!legacyFleetParameters.has("dashboard")) legacyFleetParameters.set("dashboard", "fleet");
  // /releases is the Dashboard's Releases tab (the top bar version link opens it).
  const releasesParameters = new URLSearchParams(location.search); releasesParameters.set("tab", "releases");
  const actions = new Set((principal.error ? [] : principal.data?.actions ?? []).filter(action => {
    const grants = principal.data?.action_scope_refs;
    if (!grants) return true;
    // No use case or scope selected (Whole platform, or none granted yet): an action granted on any scope counts, so
    // the unscoped pages (hub, spokes, reviews, admin, dashboards) enable what the session may do; the server
    // authorizes each call against its own scope.
    if (!application && !scope) return Boolean(grants[action]?.length);
    const onboardingAction = action.startsWith("onboarding:") || action.startsWith("contracts:") || action.startsWith("configuration:");
    const required = action.startsWith("execute:") || action.startsWith("hitl:") || action.startsWith("temporal:") || onboardingAction || action === "fleet:read" || action === "build:nominate"
        ? [application?.safe_ref, canonicalEnvironment] : [application?.safe_ref ?? scope?.safe_ref];
    // One permission per use case: the use case's environment scope is covered by its application grant (the server's
    // authorize_scope does the same), so a granted application also grants its own environment.
    const granted = (ref: string) => grants[action]?.includes(ref) || grants[action]?.includes("*")
      || (ref === canonicalEnvironment && environment?.parent_ref === application?.safe_ref && Boolean(application && grants[action]?.includes(application.safe_ref)));
    return required.every(ref => ref && granted(ref));
  }));
  function selectUseCase(safeRef: string) {
    if (dispatching || principal.error || scopes.error || !options.some(item => item.value === safeRef)) return;
    if (safeRef === scope?.safe_ref) {
      setSelected(safeRef);
      sessionStorage.setItem("aigp.console.scope", safeRef);
      return;
    }
    setAssistantReview(null);
    setAssistantSystemRef(null);
    setDrawerId(null);
    setSelected(safeRef);
    sessionStorage.setItem("aigp.console.scope", safeRef);
    const query = new URLSearchParams(location.search);
    const nextApplication = authorizedScopes.find(item => item.safe_ref === safeRef);
    const nextEnvironment = applicationEnvironment(authorizedScopes, nextApplication)?.safe_ref ?? "";
    query.set("application", safeRef);
    if (nextEnvironment) query.set("environment", nextEnvironment); else query.delete("environment");
    for (const field of ["resource", "asset", "review", "nomination", "service", "namespace", "queue", "workflow", "run", "system"])
      query.delete(field);
    if (query.toString() !== new URLSearchParams(location.search).toString())
      navigate({ pathname: location.pathname, search: query.toString(), hash: location.hash }, { replace: true });
  }
  // Pages that still read one scope follow the search: the chosen use case, or the first use case in the chosen scope.
  function chooseFilter(next: UseCaseFilter) {
    if (dispatching) return;
    setFilter(next);
    sessionStorage.setItem("aigp.console.search", JSON.stringify(next));
    const target = next.mode === "use-case" ? next.ref : next.mode === "spoke"
      ? options.find(item => spokeApplications(next.ref).has(item.value))?.value : undefined;
    if (target) selectUseCase(target);
  }
  // The spoke's records arrive after the switch: then select its first use case, so pages that read one scope follow it.
  const firstInSpoke = inSpoke && !(scope && inSpoke.has(scope.safe_ref)) ? options.find(item => inSpoke.has(item.value))?.value : undefined;
  useEffect(() => { if (firstInSpoke) selectUseCase(firstInSpoke); }, [firstInSpoke]);  // eslint-disable-line react-hooks/exhaustive-deps
  const filterLabel = filter.mode === "platform" ? "Whole platform" : filter.mode === "spoke"
    ? spokeOptions.find(item => item.value === spokeRef)?.label ?? "No spoke selected" : application?.display_name ?? "No use case selected";
  const principalActions = new Set(principal.error ? [] : principal.data?.actions ?? []);
  const allowed = (section: Section) => {
    // Unscoped workspaces (their API reads take no scope) check the session's actions, not the selected scope's grants.
    // Build is reachable without a use case: a Builder starts there with New use case.
    // Every Control page too: the Controller saves hub v1, makes spokes and approves the first record of a use case
    // with only a hub scope, before any use case exists (the server still authorizes each call).
    const sectionAuthority = section === "dashboard" || section === "build" || section.startsWith("controller-")
      || section.startsWith("admin-") ? principalActions : actions;
    return sections.includes(section) && (section === "overview"
      || sectionAuthority.has("*") || (menuSection(section)?.actions ?? []).some(action => sectionAuthority.has(action)));
  };
  const personas = personasOf(principal.error ? [] : principal.data?.console_roles, principal.error ? [] : principal.data?.actions);
  const deployRunning = useDeployRunning(allowed("onboarding"));
  useEffect(() => {
    const root = document.querySelector("main");
    if (!root) return;
    const correctNavigation = () => root.querySelectorAll("nav[aria-orientation]").forEach(node => node.removeAttribute("aria-orientation"));
    correctNavigation(); const observer = new MutationObserver(correctNavigation);
    observer.observe(root, { childList: true, subtree: true }); return () => observer.disconnect();
  }, []);
  useEffect(() => { setAssistantReview(null); }, [scope?.safe_ref, session.name]);
  // A persona's left menu lists only its own sections; the action grants still decide each route.
  const navigation = menuSections.filter(section => section.group && allowed(section.id)
    && section.personas.some(persona => personas.includes(persona))).map(section => ({ section: section.id, label: section.label, href: section.href }));
  useEffect(() => { setDrawerId(null); }, [location.pathname, location.search]);
  const aigpEntry = platformCatalog.find(entry => entry.name === inspectedAigp)!;
  const helperSection = assistantSection(location.pathname, location.search);
  const assistant = application && !principal.error ? <AssistantCabinet key={`${scope?.safe_ref}:${helperSection}:${assistantSystemRef}:${session.name}`} section={helperSection} applicationRef={canonicalApplication} environment={canonicalEnvironment} systemRef={assistantSystemRef ?? undefined} actions={[...principalActions]} onReview={proposal => {
          if (!proposal.can_apply || !["control", "build"].includes(proposal.section) || proposal.application_ref !== canonicalApplication)
            return "This proposal is not applicable to your current workspace. Ask again in the selected application.";
          if (proposal.section === "build" && (!assistantSystemRef || proposal.system_ref !== assistantSystemRef))
            return "The selected source system changed. Request a fresh Build proposal.";
          setAssistantReview(proposal); setDrawerId(null);
          navigate(`/${proposal.section}`);
        }} /> : null;
  return <AigpInspectionContext.Provider value={allowed("releases") ? aigp => {
    setInspectedAigp(aigp); setDrawerId("aigp");
  } : null}><div className="enterprise-console" data-plane={pagePlane}><div id="console-header"><TopNavigation identity={{ href: "/", title: "AIGP", onFollow: event => { event.preventDefault(); navigate("/"); } }}
    i18nStrings={{ overflowMenuTriggerText: "More options", overflowMenuTitleText: "Console options", overflowMenuDismissIconAriaLabel: "Close options", overflowMenuBackIconAriaLabel: "Back to options" }}
    utilities={[...(deployRunning ? [{ type: "button" as const, iconName: "status-in-progress" as const, ariaLabel: `Deploy running: ${deployRunning.label}. Open Onboarding`,
        text: `Deploy running · ${deployRunning.label}${deployRunning.count > 1 ? ` (+${deployRunning.count - 1} more)` : ""}`, href: "/onboarding",
        onFollow: (event: CustomEvent) => { event.preventDefault(); navigate("/onboarding"); } }] : []),
      { type: "button", text: session.config.mode === "development" ? "Local development" : `Console ${session.config.version}`, href: "/releases", onFollow: event => { event.preventDefault(); navigate("/releases"); } },
      ...(session.config.mode === "development" ? [] : [{ type: "menu-dropdown" as const, text: session.name, ariaLabel: `Account menu ${session.name}`, iconName: "user-profile" as const, items: [{ id: "logout", text: "Sign out" }], onItemClick: () => { void session.logout(); } }])]} /></div>
    <AppLayout headerSelector="#console-header" minContentWidth={0} navigationOpen={navigationOpen} onNavigationChange={({ detail }) => setNavigationOpen(detail.open)}
      ariaLabels={{ navigation: "Console navigation", navigationToggle: "Open navigation", navigationClose: "Close navigation", drawers: "Knowledge cabinets", drawersOverflow: "More cabinets" }}
      activeDrawerId={drawerId} onDrawerChange={({ detail }) => setDrawerId(detail.activeDrawerId)}
      drawers={[
        ...(assistant && current !== "overview" ? [{ id: "assistant", content: assistant, trigger: { iconName: "gen-ai" as const }, defaultSize: 430, resizable: true, ariaLabels: { drawerName: "Console assistant", triggerButton: "Console assistant", closeButton: "Close Console assistant", resizeHandle: "Resize Console assistant" } }] : []),
        { id: "architecture", content: <ArchitectureCabinet />, trigger: { iconName: "share" }, defaultSize: 360, resizable: true, ariaLabels: { drawerName: "Architecture cabinet", triggerButton: "Architecture cabinet", closeButton: "Close architecture cabinet", resizeHandle: "Resize architecture cabinet" } },
        { id: "guides", content: <GuidesCabinet section={current} />, trigger: { iconName: "status-info" }, defaultSize: 360, resizable: true, ariaLabels: { drawerName: "Guides cabinet", triggerButton: "Guides cabinet", closeButton: "Close guides cabinet", resizeHandle: "Resize guides cabinet" } },
        { id: "lineage", content: <LineageCabinet />, trigger: { iconName: "search" }, defaultSize: 360, resizable: true, ariaLabels: { drawerName: "Lineage cabinet", triggerButton: "Lineage cabinet", closeButton: "Close lineage cabinet", resizeHandle: "Resize lineage cabinet" } },
        ...(allowed("releases") ? [{ id: "aigp", content: <div className="aigp-cabinet"><AigpDetail key={aigpEntry.name} entry={aigpEntry} /></div>, trigger: { iconName: "folder" as const }, defaultSize: 500, resizable: true, ariaLabels: { drawerName: "Capability details cabinet", triggerButton: "Capability details cabinet", closeButton: "Close capability details cabinet", resizeHandle: "Resize capability details cabinet" } }] : []),
      ]}
      navigation={<EnterpriseNavigation items={navigation} personas={personas} scope={filterLabel}
        currentPath={location.pathname} onNavigate={() => { if (window.innerWidth < 688) setNavigationOpen(false); }} />}
      breadcrumbs={<BreadcrumbGroup ariaLabel="Breadcrumbs" items={current === "overview" ? [{ text: "Console assistant", href: "/" }]
        : current === "dashboard" ? dashboardCrumbs(location.search)
        : [{ text: "AIGP", href: "/" }, { text: menuSection(current)?.label ?? current, href: location.pathname }]} onFollow={event => { event.preventDefault(); navigate(event.detail.href); }} />}
      content={<UseCaseFilterContext.Provider value={{ ...filter, choose: chooseFilter }}><SpaceBetween className="console-content" size="l">
        {/* The Dashboard shows this search as its scope menu (top right of the page), so the bar is hidden there. */}
        {location.pathname !== "/dashboard" && <div className="enterprise-workspace-bar" aria-label="Use case search"><div><Box variant="awsui-key-label">Use cases</Box><SpaceBetween size="xs" direction="horizontal">
          <SegmentedControl label="Search mode" selectedId={filter.mode} onChange={({ detail }) => {
            const mode = detail.selectedId as UseCaseFilter["mode"];
            chooseFilter({ mode, ref: mode === "spoke" ? spokeOptions[0]?.value ?? "" : mode === "use-case" ? scope?.safe_ref ?? options[0]?.value ?? "" : "" });
          }} options={[{ id: "platform", text: "Whole platform" }, { id: "spoke", text: "One spoke" }, { id: "use-case", text: "Single use case" }]} />
          {filter.mode !== "platform" && <Select ariaLabel={filter.mode === "spoke" ? "Select spoke" : "Authorized scope"} filteringType="auto" disabled={dispatching || Boolean(principal.error || scopes.error)}
            selectedOption={(filter.mode === "spoke" ? spokeOptions : options).find(item => item.value === (filter.mode === "spoke" ? spokeRef : scope?.safe_ref)) ?? null}
            options={principal.error || scopes.error ? [] : filter.mode === "spoke" ? spokeOptions : options}
            onChange={({ detail }) => chooseFilter({ mode: filter.mode, ref: detail.selectedOption.value! })}
            loadingText={filter.mode === "spoke" ? "Loading spokes" : "Loading use cases"} statusType={(filter.mode === "spoke" ? spokes.isLoading : scopes.isLoading) ? "loading" : "finished"}
            placeholder={filter.mode === "spoke" ? "Select a spoke" : "Select a use case"} />}
        </SpaceBetween></div>
        <div className="use-case-context" aria-label="Use case context">
          <strong>{filterLabel}</strong>
          {filter.mode === "platform" && <small>Everything you may see, across {options.length} use case{options.length === 1 ? "" : "s"}</small>}
          {filter.mode === "spoke" && <small>{spokeRef} · {inSpoke?.size ?? 0} use case{inSpoke?.size === 1 ? "" : "s"}</small>}
          {filter.mode === "spoke" && <ErrorMessage error={spokes.error ?? records.error} />}
          {filter.mode === "use-case" && application && !principal.error && !scopes.error && <>
            <span className="use-case-context-environment">Environment: {environment?.display_name ?? application.environment ?? "unassigned"}</span>
            <small>{canonicalApplication}</small></>}
          {allowed("dashboard") && <RouterLink to="/dashboard?dashboard=usecases">View use cases</RouterLink>}
        </div>
        {principal.data && <div className="role-label"><span>Persona</span><div className="role-assignments">{personas.map(persona => <strong key={persona} data-role={persona}>{personaLabels[persona]}</strong>)}</div></div>}</div>}
        <ErrorMessage error={scopes.error ?? principal.error} retry={() => { void scopes.refetch(); void principal.refetch(); }} />
        {scopes.isLoading || principal.isLoading ? <Spinner /> : scopes.error || principal.error ? null :
          <ScopeContext.Provider value={{ ref: environment?.safe_ref ?? scope?.safe_ref ?? "", applicationRef: canonicalApplication,
            authorityApplicationRef: canonicalApplication, environmentRef: canonicalEnvironment, actions }}>
            <UseCasesContext.Provider value={{ scopes: visibleScopes, selectedScopeRef: scope?.safe_ref ?? "", onSelect: selectUseCase, disabled: dispatching, principal: principal.data }}>
            <AssistantReviewContext.Provider value={{ proposal: assistantReview, clear: () => setAssistantReview(null), setSystemRef: setAssistantSystemRef }}><Routes key={scope?.safe_ref ?? "allocation"}>
              <Route path="/" element={<Guard allowed={allowed("overview")} unscoped><AssistantStart assistant={assistant} /></Guard>} />
              <Route path="/onboarding" element={<Guard allowed={allowed("onboarding")}><ExecuteOnboarding /></Guard>} />
              <Route path="/temporal" element={<Guard allowed={allowed("temporal")} unscoped><DurableComingSoon /></Guard>} />
              <Route path="/dashboard" element={<Guard allowed={allowed("dashboard")} unscoped><OperationsDashboard activitiesContent={<RecentWorkAndHandoffs />} pages={{ releases: <Releases />, controls: <ControlsInAction /> }} /></Guard>} />
              <Route path="/control" element={<Guard allowed={allowed("control")} unscoped><ControllerWorkspace view="universal" /></Guard>} />
              {controllerViews.map(view => <Route key={view} path={`/controller/${view}`}
                element={<Guard allowed={allowed(`controller-${view}`)} unscoped><ControllerWorkspace view={view} /></Guard>} />)}
              <Route path="/build" element={<Guard allowed={allowed("build")} unscoped><BuildPage /></Guard>} />
              {/* 2.K: the old Onboard a build page is gone; Build is one page (2.C). */}
              <Route path="/build/onboard" element={<Navigate replace to="/build" />} />
              <Route path="/fleet" element={<Guard allowed={allowed("fleet")} unscoped><Navigate replace to={{ pathname: "/dashboard", search: legacyFleetParameters.toString(), hash: location.hash }} /></Guard>} />
              <Route path="/observer" element={<Navigate replace to="/observability" />} />
              <Route path="/observability" element={<Guard allowed={allowed("observability")}><ObserverPlatform /></Guard>} />
              <Route path="/actions" element={<Guard allowed={allowed("actions")} unscoped><ControlsInActionPage /></Guard>} />
              <Route path="/hitl" element={<Guard allowed={allowed("hitl")}><HumanReviewPlane /></Guard>} />
              <Route path="/releases" element={<Guard allowed={allowed("releases")} unscoped><Navigate replace to={{ pathname: "/dashboard", search: releasesParameters.toString(), hash: location.hash }} /></Guard>} />
              {(["users", "personas", "identity", "settings"] as const).map(view => <Route key={view} path={`/admin/${view}`}
                element={<Guard allowed={allowed(`admin-${view}`)} unscoped><AdminWorkspace view={view} /></Guard>} />)}
              <Route path="*" element={<Container><Empty>This page does not exist. <RouterLink to="/">Open the overview</RouterLink>.</Empty></Container>} />
            </Routes></AssistantReviewContext.Provider>
            </UseCasesContext.Provider>
          </ScopeContext.Provider>}
      </SpaceBetween></UseCaseFilterContext.Provider>} />
    {/* A34: the assistant on every page, minimised at the bottom right; it opens the assistant drawer, which knows the page. */}
    {assistant && current !== "overview" && drawerId !== "assistant" && <button type="button" className="assistant-launcher" onClick={() => setDrawerId("assistant")}>Ask the assistant</button>}
  </div></AigpInspectionContext.Provider>;
}
