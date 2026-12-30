"""Hub model routes: Build's choice resolves to a route, Control sees pre-approved or new, Execute fills a routes-stack
slot, the routes document round-trips through AppConfig, the use case's permit and max_tokens cap name the route
target, and Check it's live's cap row. Hermetic: fake AWS clients, no network."""
from __future__ import annotations

import json
import tomllib
from datetime import UTC, datetime
from pathlib import Path

import pytest

from aigp_console_api import native_model_routes as routes
from aigp_console_api import native_settings
from aigp_console_api.native_contracts import BuildNeeds, ModelRouteChoice, NewModelRoute
from aigp_console_api.native_live_check import cap_row
from apps.console.api.tests.aws_shapes import shaped
from tests.support.live_values import require_live_files

require_live_files()  # demo.toml: absent from the public export
ACCOUNT = tomllib.loads((Path(__file__).parents[2] / "infra/config/demo.toml").read_text())["account"]
ARN = f"arn:aws:bedrock-agentcore:us-west-2:{ACCOUNT}:gateway/aigp-demo-gw-abc"
MODEL = "us.anthropic.claude-haiku-5-5-v1:0"
CAP = 1500  # a route cap below NEEDS.max_tokens (a test number, not the hub's model_request.max_tokens)
NEEDS = BuildNeeds(tools=("kb___search",), max_tokens=4096, rpm=60, tpm=20000, target_ref="target:kb")
CONFIG = {"application_id": "app1", "environment_id": "env1", "profile_id": "prof1", "strategy_id": "st1",
          "stack_name": "aigp-demo-model-routes"}
NOW = datetime(2026, 12, 24, tzinfo=UTC)


@shaped("cloudformation")
class FakeCfn:
    def __init__(self, slots, status="UPDATE_COMPLETE"):
        self.slots, self.status, self.updates = dict(slots), status, []

    def describe_stacks(self, StackName):
        return {"Stacks": [{"StackStatus": self.status, "Parameters": [
            {"ParameterKey": "GatewayIdentifier", "ParameterValue": "gw"},
            *({"ParameterKey": key, "ParameterValue": value} for key, value in self.slots.items())]}]}

    def update_stack(self, **kwargs):
        self.updates.append(kwargs)


@shaped("appconfig")
class FakeAppConfig:
    def __init__(self):
        self.versions, self.deployments = [], []

    def create_hosted_configuration_version(self, **kwargs):
        self.versions.append(kwargs["Content"])
        return {"VersionNumber": len(self.versions)}

    def start_deployment(self, **kwargs):
        self.deployments.append(kwargs)
        return {"DeploymentNumber": 1}

    def list_hosted_configuration_versions(self, **kwargs):
        return {"Items": [{"VersionNumber": len(self.versions)}] if self.versions else []}

    def get_hosted_configuration_version(self, **kwargs):
        return {"Content": self.versions[kwargs["VersionNumber"] - 1]}


def _route():
    return routes.new_route(MODEL, CAP).model_copy(update={"status": "live"})


def _artifact(route):
    return native_settings.render_use_case("use-case:simple-rag", "client1", NEEDS, {}, ARN, route)


def test_choice_resolves_an_existing_route_or_names_a_stable_new_one():
    live = _route()
    assert routes.resolve(ModelRouteChoice(route_ref=live.route_ref), (live,)) == live
    with pytest.raises(routes.RouteRefused):
        routes.resolve(ModelRouteChoice(route_ref="route:missing"), ())
    new = routes.resolve(ModelRouteChoice(new=NewModelRoute(model_id=MODEL, max_tokens=CAP)), ())
    assert (new.route_ref, new.status) == (live.route_ref, "pending")  # same model and cap: the same route
    with pytest.raises(ValueError):
        ModelRouteChoice()


def test_permit_and_cap_name_the_route_target_and_the_cap_is_at_most_the_routes():
    artifact = _artifact(_route())
    permit = next(item.definition for item in artifact.cedar_policies if item.name.endswith("_permit"))
    cap = next(item.definition for item in artifact.cedar_policies if item.name.endswith("_max_tokens"))
    target = _route().target_name
    assert f'AgentCore::Action::"{target}"' in permit and f'AgentCore::Action::"{target}"' in cap
    assert f"context.input.max_tokens > {CAP}" in cap  # min(4096 asked, the route cap)
    assert native_settings.needs_of(artifact).max_tokens == CAP
    plain = native_settings.render_use_case("use-case:simple-rag", "client1", NEEDS, {}, ARN)
    assert "model_route" not in json.dumps(plain.model_dump(mode="json", exclude={"model_route"}))
    assert native_settings.artifact_digest(plain) == plain.digest  # no route: the digest it had before routes


def test_a_route_renders_no_model_id_forbid_and_a_plain_model_target_keeps_it():
    # Live 24 Dec: the route call carries the route's inference profile as its model, so a model-ID forbid on the
    # route action denied every Ask. The route target maps only that profile, so the Gateway refuses other models.
    needs = NEEDS.model_copy(update={"models": (MODEL,)})
    routed = native_settings.render_use_case("use-case:simple-rag", "client1", needs, {}, ARN, _route())
    assert not [item for item in routed.cedar_policies if item.name.endswith("_models")]
    assert native_settings.needs_of(routed).models == (MODEL,)  # the route's one model, for conflicts and effective
    plain = native_settings.render_use_case("use-case:simple-rag", "client1",
                                            needs.model_copy(update={"model_target": "uc-models"}), {}, ARN)
    [forbid] = [item.definition for item in plain.cedar_policies if item.name.endswith("_models")]
    assert f'!{json.dumps([MODEL])}.contains(context.input.model)' in forbid  # no route: any other model is denied
    assert native_settings.needs_of(plain).models == (MODEL,)


def test_control_sees_pre_approved_or_new_and_a_ref_never_has_two_meanings():
    artifact = _artifact(_route())
    assert routes.candidate_route(artifact, (_route(),)).state == "pre-approved"
    assert routes.candidate_route(artifact, ()).state == "new"
    assert routes.check_row(artifact, ())[0] == "PASS"
    other = _route().model_copy(update={"max_tokens": 10})
    assert routes.check_row(artifact, (other,))[0] == "FAIL"


def test_a_route_outside_the_allowed_models_fails_and_no_level_renders_a_model_id_forbid():
    """models.allowed gates the route's model (the route sees a profile ARN, so a model-ID forbid denied every call)."""
    artifact = _artifact(_route())
    assert routes.check_row(artifact, (), [MODEL])[0] == "PASS"
    outcome, detail = routes.check_row(artifact, (), ["us.anthropic.claude-opus-5-5"])
    assert outcome == "FAIL" and MODEL in detail
    for level in ("hub", "spoke"):
        assert not native_settings.level_policies(level, "hub", {"models.allowed": [MODEL]}, ARN, ("client",))


UC = "use-case:simple-rag"


def test_execute_fills_the_route_and_the_use_case_slot_in_one_update_and_refuses_while_busy():
    cfn = FakeCfn({"Route1": "aigp-route-hub=us.x.y:0=1000", "Route2": "", "Route3": "",
                   "Route1UseCase1": "other", "Route2UseCase1": "", "Route2UseCase2": ""})
    route = _route()
    assert routes.create(cfn, CONFIG, route, UC) is True
    update = cfn.updates[0]
    assert update["UsePreviousTemplate"] is True
    assert {"ParameterKey": "Route2", "ParameterValue": routes.slot_value(route)} in update["Parameters"]
    assert {"ParameterKey": "Route2UseCase1", "ParameterValue": "simple-rag"} in update["Parameters"]
    assert {"ParameterKey": "Route1UseCase1", "UsePreviousValue": True} in update["Parameters"]
    cfn.slots.update({"Route2": routes.slot_value(route), "Route2UseCase1": "simple-rag"})
    assert routes.create(cfn, CONFIG, route, UC) is False and len(cfn.updates) == 1
    # A second use case on the existing route: only its own slot, on that route.
    assert routes.create(cfn, CONFIG, route, "use-case:second") is True
    assert [item for item in cfn.updates[1]["Parameters"] if "ParameterValue" in item] == [
        {"ParameterKey": "Route2UseCase2", "ParameterValue": "second"}]
    with pytest.raises(routes.RouteRefused, match="UPDATE_IN_PROGRESS"):
        routes.create(FakeCfn({"Route1": ""}, "UPDATE_IN_PROGRESS"), CONFIG, route, UC)
    with pytest.raises(routes.RouteRefused, match="no empty route slot"):
        routes.create(FakeCfn({"Route1": "aigp-route-hub=us.x.y:0=1000"}), CONFIG, route, UC)
    with pytest.raises(routes.RouteRefused, match="no empty use-case slot"):
        routes.create(FakeCfn({"Route1": routes.slot_value(route), "Route1UseCase1": "a"}), CONFIG, route, UC)
    assert [item.status for item in routes.stack_routes(FakeCfn(cfn.slots, "UPDATE_IN_PROGRESS"), CONFIG)] == [
        "pending", "pending"]


def test_delete_releases_every_slot_of_the_use_case_and_reads_back_empty():
    route = _route()
    cfn = FakeCfn({"Route1": routes.slot_value(route), "Route1UseCase1": "simple-rag", "Route1UseCase2": "other"})
    assert routes.held_slots(cfn, CONFIG, UC) == ("Route1UseCase1",)
    assert routes.release(cfn, CONFIG, UC) == ("Route1UseCase1",)
    assert {"ParameterKey": "Route1UseCase1", "ParameterValue": ""} in cfn.updates[0]["Parameters"]
    assert {"ParameterKey": "Route1UseCase2", "UsePreviousValue": True} in cfn.updates[0]["Parameters"]
    cfn.slots["Route1UseCase1"] = ""
    assert routes.held_slots(cfn, CONFIG, UC) == () and routes.release(cfn, CONFIG, UC) == ()


def test_routes_document_round_trips_and_unconfigured_reads_empty_with_a_reason():
    appconfig = FakeAppConfig()
    assert routes.read(appconfig, CONFIG).reason
    routes.publish(appconfig, CONFIG, (_route(),))
    assert routes.read(appconfig, CONFIG).routes == (_route(),)
    assert appconfig.deployments[0]["ConfigurationVersion"] == "1"
    assert routes.read(None, None).reason.endswith("(AIGP_MODEL_ROUTES)")
    assert routes.config_from_environment({"AIGP_MODEL_ROUTES": json.dumps(CONFIG)}) == CONFIG
    assert routes.config_from_environment({"AIGP_MODEL_ROUTES": "{}"}) is None


def test_cap_row_passes_only_when_the_gateway_refuses_a_call_above_the_cap():
    artifact = _artifact(_route())
    asked = []
    refused = cap_row(artifact, lambda n: asked.append(n) or {"outcome": "error", "status": 403, "detail": "deny"}, NOW)
    assert refused.outcome == "PASS" and asked == [CAP + 1]
    assert cap_row(artifact, lambda n: {"answer": "OK"}, NOW).outcome == "FAIL"
    assert cap_row(artifact, lambda n: {"outcome": "not_in_sources"}, NOW).outcome == "FAIL"  # the model answered
    # Live 24 Dec: the agent's own model call was denied (403 in a 200 body); that is the forbid working.
    assert cap_row(artifact, lambda n: {"error": "model_call_refused", "status": 403, "detail": "deny"},
                   NOW).outcome == "PASS"
    # simple-rag kit #12: the agent names the outcome of a Gateway 403 on its model call (answer null).
    blocked = {"outcome": "blocked", "policy": "aigp_usecase_simple_rag_max_tokens", "answer": None, "citations": []}
    assert cap_row(artifact, lambda n: blocked, NOW).outcome == "PASS"
    assert cap_row(artifact, lambda n: {**blocked, "outcome": "guard_error", "policy": None}, NOW).outcome == "UNKNOWN"
    for reply in ({"error": "invalid_request", "detail": []}, {"outcome": "error", "status": 424, "detail": "500"},
                  {"error": "model_call_refused", "status": 429, "detail": "throttled"}):
        assert cap_row(artifact, lambda n, reply=reply: reply, NOW).outcome == "UNKNOWN", reply  # proves neither way
    assert cap_row(artifact, None, NOW).outcome == "UNKNOWN"
    assert cap_row(_artifact(None), None, NOW) is None


def test_the_deploy_fills_the_declared_route_parameters_from_the_live_routes_stack_only():
    import hashlib
    from types import SimpleNamespace

    from aigp_console_api.native_contracts import (
        NativeApproval,
        NativeCandidate,
        UseCaseStackArtifactRef,
    )
    from aigp_console_api.native_deploy import DeployRefused, StackDeploy

    route = _route()
    template = ("Parameters:\n  ModelRouteTarget: {Type: String}\n  ModelRouteModelArn: {Type: String}\n"
                "  GatewayCallerProvider: {Type: String}\n"
                "Resources:\n  Topic: {Type: AWS::SNS::Topic}\n")
    digest = "sha256:" + hashlib.sha256(template.encode()).hexdigest()
    stack = UseCaseStackArtifactRef(use_case_ref="use-case:simple-rag", stack_name="aigp-demo-simple-rag",
                                    template_ref="template:x", template_digest=digest)
    artifact = _artifact(route)
    approval = NativeApproval(use_case_ref="use-case:simple-rag", version=1, settings_artifact_digest=artifact.digest,
                              stack_artifact=stack, approved_by_ref="control:a", approved_at=NOW, audit_ref="audit:a")
    candidate = NativeCandidate(settings_artifact=artifact, stack_artifact=stack, stack_template=template,
                                submitted_by_ref="build:a", submitted_at=NOW)
    profile = f"arn:aws:bedrock:us-west-2:{ACCOUNT}:application-inference-profile/abc123"
    routes_cfn = FakeCfn({"Route1": routes.slot_value(route), "Route2": "", "Route1UseCase1": "simple-rag",
                          "Route1UseCase2": ""})
    created = []

    @shaped("cloudformation")
    class Cfn(FakeCfn):
        def describe_stacks(self, StackName):
            if StackName == CONFIG["stack_name"]:
                found = routes_cfn.describe_stacks(StackName=StackName)
                found["Stacks"][0]["Outputs"] = [{"OutputKey": "Route1UseCase1ProfileArn", "OutputValue": profile}]
                return found
            raise RuntimeError("Stack aigp-demo-simple-rag does not exist")

        def create_change_set(self, **kwargs):
            created.append(kwargs)

        def update_stack(self, **kwargs):
            routes_cfn.update_stack(**kwargs)

        def describe_stack_events(self, StackName):
            return routes_cfn.describe_stack_events(StackName)

    deploy = StackDeploy(session=lambda: SimpleNamespace(client=lambda _service: Cfn({})), values=lambda _ref: {"environment": "demo"},
                         tags={}, routes=CONFIG)
    deploy.state = lambda _approval: None
    deploy.create_change_set(approval, candidate)
    assert {"ParameterKey": "ModelRouteTarget", "ParameterValue": route.target_name} in created[0]["Parameters"]
    assert {"ParameterKey": "ModelRouteModelArn", "ParameterValue": profile} in created[0]["Parameters"]
    assert {"ParameterKey": "GatewayCallerProvider", "ParameterValue": "simple-rag-demo-caller"} in created[0]["Parameters"]
    assert created[0]["TemplateBody"] == template  # the approved text; only parameter values are filled
    routes_cfn.status = "UPDATE_IN_PROGRESS"  # the route is being created: typed pending, no change set
    pending = deploy.create_change_set(approval, candidate, poll=True)
    assert (pending.route_pending, pending.route_ref, len(created)) == (True, route.route_ref, 1)
    routes_cfn.slots["Route1UseCase1"], routes_cfn.status = "", "UPDATE_ROLLBACK_COMPLETE"
    routes_cfn.describe_stack_events = lambda StackName: {"StackEvents": [
        {"LogicalResourceId": "Route1Target", "ResourceStatus": "CREATE_FAILED", "ResourceStatusReason": "quota"}]}
    with pytest.raises(DeployRefused, match="Route1Target: quota"):  # a poll never starts another update
        deploy.create_change_set(approval, candidate, poll=True)
    assert routes_cfn.updates == []
    routes_cfn.status = "UPDATE_COMPLETE"  # no profile yet: the first call starts the slot update and answers pending
    started = deploy.create_change_set(approval, candidate)
    assert started.route_pending and len(routes_cfn.updates) == 1 and len(created) == 1
