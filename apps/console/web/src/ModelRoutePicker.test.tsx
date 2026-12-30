// The model route choice Build writes into the settings artifact, the picker's two modes, and the plain words
// Candidate reviews shows for a pre-approved or a new route.
import { describe, expect, it } from "vitest";
import { renderToStaticMarkup } from "react-dom/server";
import { CandidateRoute, EMPTY_ROUTE, ModelRouteFields, modelRouteOf } from "./ModelRoutePicker";

const routes = { status: "available" as const, data: { reason: null, routes: [
  { route_ref: "route:claude-4k", model_id: "anthropic.claude-x", max_tokens: 4096, target_name: "claude-4k", status: "live" as const }] } };
const noop = () => undefined;

describe("model route picker", () => {
  it("writes an existing route by ref, a new route by model and max tokens, and nothing while incomplete", () => {
    expect(modelRouteOf(EMPTY_ROUTE)).toBeNull();
    expect(modelRouteOf({ ...EMPTY_ROUTE, routeRef: "route:claude-4k" })).toEqual({ route_ref: "route:claude-4k", new: null });
    expect(modelRouteOf({ mode: "new", routeRef: "", modelId: "m", maxTokens: "1500" })).toEqual({ route_ref: null, new: { model_id: "m", max_tokens: 1500 } });
    expect(modelRouteOf({ mode: "new", routeRef: "", modelId: "m", maxTokens: "0" })).toBeNull();
    expect(modelRouteOf({ mode: "new", routeRef: "", modelId: "", maxTokens: "1500" })).toBeNull();
  });
  it("lists the existing routes and offers a new route", () => {
    const html = renderToStaticMarkup(<ModelRouteFields routes={routes} loading={false} draft={{ ...EMPTY_ROUTE, routeRef: "route:claude-4k" }} onChange={noop} models={[]} />);
    expect(html).toContain("route:claude-4k");
    expect(html).toContain("Suggest a new route");
  });
  it("shows the model ID and max tokens fields for a new route, and an unavailable list with its reason", () => {
    const html = renderToStaticMarkup(<ModelRouteFields routes={{ status: "unavailable", reason: "Not on this API yet" }} loading={false}
      draft={{ ...EMPTY_ROUTE, mode: "new" }} onChange={noop} models={["anthropic.claude-x"]} />);
    expect(html).toContain("Model ID");
    expect(html).toContain("Max tokens");
    expect(html).toContain("Not on this API yet");
  });
  it("says whether the candidate's route is pre-approved or new", () => {
    expect(renderToStaticMarkup(<CandidateRoute route={{ route_ref: "route:a", state: "pre-approved" }} />)).toContain("already in the hub routes list");
    expect(renderToStaticMarkup(<CandidateRoute route={{ route_ref: "route:b", state: "new" }} />)).toContain("approving this candidate approves the route too");
    expect(renderToStaticMarkup(<CandidateRoute />)).toContain("names no model route");
  });
});
