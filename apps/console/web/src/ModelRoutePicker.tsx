// Model routes: Gateway inference targets in the hub routes stack, listed in the hub AppConfig document. Build picks an
// existing route or suggests a new one (model ID and max tokens); the choice goes into the settings artifact. Control
// sees whether the candidate's route is pre-approved (already in the hub list) or new (approved with the candidate).
import { useQuery } from "@tanstack/react-query";
import { Alert, Badge, Box, ColumnLayout, FormField, Input, Select, SpaceBetween } from "@cloudscape-design/components";
import type * as Wire from "./contracts.generated";
import * as native from "./nativeApi";
import { ErrorMessage, Ref } from "./ui";

export type RouteDraft = { mode: "existing" | "new"; routeRef: string; modelId: string; maxTokens: string };
export const EMPTY_ROUTE: RouteDraft = { mode: "existing", routeRef: "", modelId: "", maxTokens: "" };

// The settings artifact's model_route: an existing route by ref, a new one by model ID and max tokens, or none yet.
export function modelRouteOf(draft: RouteDraft): Wire.ModelRouteChoice | null {
  if (draft.mode === "existing") return draft.routeRef ? { route_ref: draft.routeRef, new: null } : null;
  const maxTokens = draft.maxTokens.trim();
  if (!draft.modelId || !/^\d+$/.test(maxTokens) || Number(maxTokens) < 1) return null;
  return { route_ref: null, new: { model_id: draft.modelId, max_tokens: Number(maxTokens) } };
}

// The route picker of Build > New build; `models` are the model IDs the build names in its needs.
export function ModelRoutePicker({ draft, onChange, models }: { draft: RouteDraft; onChange: (next: RouteDraft) => void; models: string[] }) {
  const routes = useQuery({ queryKey: ["model-routes"], queryFn: native.modelRoutes, retry: false });
  return <>
    <ErrorMessage error={routes.error} />
    <ModelRouteFields routes={routes.data} loading={routes.isLoading} draft={draft} onChange={onChange} models={models} />
  </>;
}

export function ModelRouteFields({ routes, loading, draft, onChange, models }: { routes?: Awaited<ReturnType<typeof native.modelRoutes>>; loading: boolean;
  draft: RouteDraft; onChange: (next: RouteDraft) => void; models: string[] }) {
  const list = routes?.status === "available" ? routes.data.routes : [];
  const routeOptions = list.map(item => ({ label: item.route_ref, value: item.route_ref, description: `${item.model_id} · max tokens ${item.max_tokens}` }));
  const modelOptions = [...new Set([...list.map(item => item.model_id), ...models])].map(value => ({ label: value, value }));
  const tokens = draft.maxTokens.trim();
  // Item 18: one drop-down of the approved routes plus "+ Suggest a new route", which needs Control's approval.
  const NEW = "+new";
  const options = [...routeOptions, { label: "+ Suggest a new route", value: NEW, description: "Control approves it with this build; Execute creates it at deploy." }];
  return <SpaceBetween size="s">
    {routes?.status === "unavailable" && <Alert type="info" header="Model routes unavailable">{routes.reason}</Alert>}
    <Select ariaLabel="Route" selectedOption={draft.mode === "new" ? options.at(-1)! : routeOptions.find(item => item.value === draft.routeRef) ?? null} options={options}
      placeholder={loading ? "Loading routes" : "Choose an approved route…"} filteringType="auto"
      onChange={({ detail }) => onChange(detail.selectedOption.value === NEW ? { ...draft, mode: "new" } : { ...draft, mode: "existing", routeRef: detail.selectedOption.value ?? "" })} />
    <Box variant="small" color="text-body-secondary">Routes the hub approved. None fits? Choose + Suggest a new route.</Box>
    {draft.mode === "new" && <>
      <Alert type="warning">This needs Control's approval before the use case can go through. Candidate reviews shows it as a new route.</Alert>
      <ColumnLayout columns={2}>
          <FormField label="Model ID" description="A model the hub lists.">
            <Select ariaLabel="Model ID" selectedOption={modelOptions.find(item => item.value === draft.modelId) ?? null} options={modelOptions}
              placeholder="Choose a model" empty="No model is listed yet." onChange={({ detail }) => onChange({ ...draft, modelId: detail.selectedOption.value ?? "" })} /></FormField>
          <FormField label="Max tokens" description="Per call." errorText={tokens && !/^\d+$/.test(tokens) ? "A whole number of 1 or more." : undefined}>
            <Input ariaLabel="Route max tokens" inputMode="numeric" value={draft.maxTokens} onChange={({ detail }) => onChange({ ...draft, maxTokens: detail.value })} /></FormField>
      </ColumnLayout></>}
  </SpaceBetween>;
}

// Candidate reviews: the candidate's route and what approving it means, in plain words.
export function CandidateRoute({ route }: { route?: Wire.CandidateModelRoute | null }) {
  if (!route) return <Box variant="small" color="text-body-secondary">This candidate names no model route.</Box>;
  const pre = route.state === "pre-approved";
  return <SpaceBetween direction="horizontal" size="xs" alignItems="center">
    <Badge color={pre ? "green" : "blue"}>{pre ? "Route pre-approved" : "New route"}</Badge>
    {pre ? <Box>Model route <Ref value={route.route_ref} /> is pre-approved: it is already in the hub routes list.</Box>
      : <Box>Model route <Ref value={route.route_ref} /> is new: approving this candidate approves the route too, and Execute creates it at deploy.</Box>}
  </SpaceBetween>;
}
