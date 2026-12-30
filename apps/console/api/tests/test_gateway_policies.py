"""CTL-5: hub and spoke Gateway policies, LOG_ONLY then ACTIVE (gap 45, race fix P3, F2.4)."""

from types import SimpleNamespace

import pytest
from botocore.exceptions import ClientError
from fastapi import HTTPException

from aigp.core import ControlProfileManifest
from aigp_console_api.contracts import JobState, utc_now
from aigp_console_api.control_bundles import ControlBundlePublisher
from aigp_console_api.policy_routes import (
    AgentCorePolicyEngine,
    GatewayPolicyService,
    policy_engine_from_environment,
)
from aigp_console_api.services import ControlService
from aigp_console_api.state import ConsoleState
from aigp_testing.aws_shapes import shaped
from apps.console.api.tests.test_control_bundles import Signer

HUB, SPOKE = "organisation:hub", "application:spoke-a"
REASON = "ticket T10.11 test change"
KEY = "arn:aws:kms:us-west-2:111122223333:key/11111111-1111-1111-1111-111111111111"


class CreateOnlyS3:
    """Fake create-only object store."""
    def __init__(self):
        self.objects = {}

    def put_create_only(self, key, content):
        """Store the object, failing on different content for the same key."""
        assert self.objects.setdefault(key, content) == content
        return f"v-{len(self.objects)}"

    def read(self, key):
        """Return the stored object."""
        return self.objects[key]


def manifest(version, *, scope_ref=HUB):
    """A control profile manifest for the scope at the given version."""
    return ControlProfileManifest(
        profile_id=f"control:{scope_ref.split(':')[1]}", version=version, scope_ref=scope_ref,
        identity_profile_ref="identity:strict@1", policy_profile_refs=("policy:baseline@1",),
        contract_profile_refs=("contracts:strict@1",), observability_profile_ref="observability:e2e@1",
        health_profile_ref="health:production@1", ci_profile_ref="ci:release@1", cd_profile_ref="cd:production@1",
    )


def enforce(control, profile):
    """Create a draft for the profile and activate it."""
    draft = control.create_draft(profile)
    return control.activate(draft.draft_ref, expected_digest=draft.effective_digest,
                            activated_by_ref="actor:admin", authorization_decision_ref="auth:test")
GATEWAY = 'resource == AgentCore::Gateway::"arn:aws:bedrock-agentcore:us-west-2:111122223333:gateway/g"'


def cedar(effect, tool):
    """A Cedar statement with the given effect on one gateway tool."""
    return f'{effect} (principal, action == AgentCore::Action::"{tool}", {GATEWAY});'


def dogwood(tool, *windows):
    """A temporal permit on one tool that needs an approval within each window."""
    conditions = " && ".join(f'formerly within {window} AgentCore::Action::"approve"::response{{}}' for window in windows)
    return f'permit (principal, action == AgentCore::Action::"{tool}", {GATEWAY}) when temporal {{ {conditions} }};'


class FakeEngine:
    """The shared engine: deny by default, forbid wins, only ACTIVE policies decide under ENFORCE."""

    def __init__(self, mode="ENFORCE"):
        self.mode, self.policies, self.error, self.validating, self.waits = mode, {}, None, 0, []

    def apply(self, policies, *, wait_seconds, remove=()):
        """Record the wait, raise the configured error, else store the policies."""
        self.waits.append(wait_seconds)
        if self.error:
            raise self.error
        self.policies.update({item.name: item for item in policies})
        for name in remove:
            self.policies.pop(name, None)
        if self.validating:  # the engine re-validates (~25-35 s demo, 14 Nov): longer than one bounded wait
            from aigp.governance.policies.backends.agentcore.control_plane import (
                PolicyNotActiveError,
            )

            self.validating -= 1
            raise PolicyNotActiveError("still validating", [{"status": "UPDATING"} for _ in policies])
        return {item.name: f"arn:aws:bedrock-agentcore:us-west-2:111122223333:policy-engine/e/policy/{item.name}"
                for item in policies}

    def listed(self, names):
        """ListPolicies entries as the engine holds them (a validating engine lists the entry UPDATING)."""
        return {name: {"name": name, "status": "UPDATING" if self.validating else "ACTIVE",
                       "enforcementMode": self.policies[name].enforcement_mode,
                       "definition": {"cedar": {"statement": self.policies[name].statement}}}
                for name in names if name in self.policies}

    def decide(self, tool):
        """ALLOW in LOG_ONLY mode or when only active permits match the tool, else DENY."""
        effects = {item.statement.split(" ", 1)[0] for item in self.policies.values()
                   if item.enforcement_mode == "ACTIVE" and f'"{tool}"' in item.statement}
        return "ALLOW" if self.mode == "LOG_ONLY" or effects == {"permit"} else "DENY"


@pytest.fixture
def wired():
    state, store, signer, engine = ConsoleState(), CreateOnlyS3(), Signer(), FakeEngine()
    # Lookups: a publish that carries a catalog forward re-checks it (T10.6).
    publisher = ControlBundlePublisher(store=store, signer=signer, environment="environment:demo",
                                       lookups=SimpleNamespace(describe=lambda arn: None))
    control = ControlService(state, bundle_publisher=publisher)
    enforce(control, manifest(1))
    enforce(control, manifest(1, scope_ref=SPOKE))
    return state, store, signer, engine, control, GatewayPolicyService(state, engine=engine, publisher=publisher)


def publish(state, service, scope_ref, **policies):
    """Seed the named policies (LOG_ONLY) through the service's one write path and return the view."""
    from aigp.core.gateway_policies import GatewayPolicy

    with state.lock:
        current = service._settled(scope_ref)
        current.update({name: GatewayPolicy(name=name, language="dogwood" if "temporal" in text else "cedar",
                                            statement=text) for name, text in policies.items()})
        operation = service._submit(scope_ref, tuple(current.values()), "actor:test", REASON)
    assert operation.state is JobState.SUCCEEDED, operation
    return service.view(scope_ref)


def activate(state, service, scope_ref, *names):
    """Commit the named policies ACTIVE (the settled set, their mode switched) and return the new view. The Console
    has no activate route (the native settings run writes use-case policies); pause tests start from ACTIVE permits."""
    with state.lock:
        current = service._settled(scope_ref)
        version = state.control_bundle_heads[scope_ref].version
        for name in names:
            current[name] = current[name].model_copy(update={"enforcement_mode": "ACTIVE",
                                                             "shadow_tested_version": version})
        operation = service._submit(scope_ref, tuple(current.values()), "actor:test", REASON)
    assert operation.state is JobState.SUCCEEDED, operation
    return service.view(scope_ref)


def refused(call, status):
    """Run the call, check it is refused with the status, and return the detail."""
    with pytest.raises(HTTPException) as error:
        call()
    assert error.value.status_code == status
    return error.value.detail


def test_zero_policies_permit_no_tool(wired):
    engine = wired[3]
    assert engine.decide("search_docs") == "DENY"  # F2.4: a schema with no policies is a denial set


def test_the_owners_route_names_each_policy_s_scope_for_the_scopes_the_caller_may_read(wired):
    from aigp_console_api.policy_routes import gateway_policy_router

    state, service = wired[0], wired[5]
    publish(state, service, HUB, hub_search=cedar("permit", "search_docs"))
    publish(state, service, SPOKE, spoke_tool=cedar("permit", "spoke_tool"))

    def authorize_scope(principal, action, scope_ref):
        assert action == "control:read"
        if scope_ref not in principal.scopes:
            raise HTTPException(403, "not permitted")

    router = gateway_policy_router(authorize_scope, service)
    route = next(item for item in router.routes if item.path == "/v1/control/policies/owners")
    assert route.endpoint(principal=SimpleNamespace(scopes={HUB, SPOKE})).owners == {
        "hub_search": HUB, "spoke_tool": SPOKE}
    assert route.endpoint(principal=SimpleNamespace(scopes={SPOKE})).owners == {"spoke_tool": SPOKE}


def test_forbid_wins_over_a_spoke_permit_and_names_stay_with_their_scope(wired):
    state, _store, _signer, engine, _control, service = wired
    publish(state, service, HUB, hub_no_delete=cedar("forbid", "delete_record"))
    publish(state, service, SPOKE, spoke_delete=cedar("permit", "delete_record"),
            spoke_search=cedar("permit", "search_docs"))
    for scope_ref, name in ((HUB, "hub_no_delete"), (SPOKE, "spoke_delete"), (SPOKE, "spoke_search")):
        activate(state, service, scope_ref, name)
    assert engine.decide("delete_record") == "DENY" and engine.decide("search_docs") == "ALLOW"
    detail = refused(lambda: publish(state, service, SPOKE, spoke_delete=cedar("permit", "delete_record"),
                                     spoke_search=cedar("permit", "search_docs"),
                                     hub_no_delete=cedar("permit", "delete_record")), 409)
    assert "hub_no_delete" in detail


def test_engine_limits_count_every_scope_on_the_shared_engine(wired):
    state, _store, _signer, engine, _control, service = wired
    hub = {f"hub_{index}": dogwood(f"tool{index}", "1h") for index in range(15)}
    publish(state, service, HUB, **hub)
    publish(state, service, SPOKE, **{f"spoke_{index}": dogwood(f"tool{index}", "24h") for index in range(5)})
    detail = refused(lambda: publish(state, service, SPOKE, **{
        f"spoke_{index}": dogwood(f"tool{index}", "24h") for index in range(6)}), 422)
    assert "21 temporal policies" in detail and "spoke_5" not in engine.policies
    big = {f"big_{index}": cedar("permit", "t" * 9_000 + str(index)) for index in range(23)}
    assert "policy bytes" in refused(lambda: publish(state, service, HUB, **hub, **big), 422)


def test_only_a_pause_forbid_ignores_the_native_overly_restrictive_finding():
    # live 15 Nov: a whole-client forbid is CREATE_FAILED "Overly Restrictive" under FAIL_ON_ANY_FINDINGS
    from datetime import UTC, datetime

    from aigp.core.gateway_policies import GatewayPolicy
    from aigp_console_api.policy_routes import pause_forbid_policy

    modes = {}

    class Control:
        def can_paginate(self, _operation):
            return False

        def list_policy_summaries(self, **_kwargs):
            return {"policies": []}

        list_policies = list_policy_summaries

        def create_policy(self, **request):
            modes[request["name"]] = request["validationMode"]
            return {"policyId": request["name"], "policyArn": request["name"]}

        def get_policy(self, **request):
            return {"status": "ACTIVE", "policyArn": request["policyId"]}

    pause = pause_forbid_policy(paused_gateway(), routing_scope=SPOKE, target_ref="*",
                                expires_at=datetime(2026, 11, 15, 8, 30, tzinfo=UTC))
    policies = (GatewayPolicy(name=pause.name, language="cedar", statement=pause.statement),
                GatewayPolicy(name="pause_lookalike", language="cedar", statement=cedar("permit", "x")),
                GatewayPolicy(name="permit_x", language="cedar", statement=cedar("permit", "x")))
    AgentCorePolicyEngine(engine_arn="arn:aws:bedrock-agentcore:us-west-2:1:policy-engine/pe-1", mode="ENFORCE",
                          region="us-west-2", client=Control()).apply(policies)
    assert modes == {pause.name: "IGNORE_ALL_FINDINGS", "pause_lookalike": "FAIL_ON_ANY_FINDINGS",
                     "permit_x": "FAIL_ON_ANY_FINDINGS"}


def test_unconfigured_console_refuses_and_environment_fails_closed(wired):
    state = wired[0]
    service = GatewayPolicyService(state, engine=None, publisher=None)
    refused(lambda: publish(state, service, HUB, hub_search=cedar("permit", "search_docs")), 503)
    assert policy_engine_from_environment({}) is None
    assert policy_engine_from_environment({"AIGP_POLICY_ENGINE": "ENFORCE "}) is None  # no engine ARN set
    arn = "arn:aws:bedrock-agentcore:us-west-2:111122223333:policy-engine/aigp_shared_routes-abc"
    with pytest.raises(RuntimeError, match="profile mode"):
        policy_engine_from_environment({"AIGP_POLICY_ENGINE": f"AUDIT {arn}", "AWS_REGION": "us-west-2"})
    engine = policy_engine_from_environment({"AIGP_POLICY_ENGINE": f"LOG_ONLY {arn}", "AWS_REGION": "us-west-2"})
    assert isinstance(engine, AgentCorePolicyEngine) and engine.mode == "LOG_ONLY"


ID = "-abcdef123456"  # AWS policyId min length is 12


@shaped("bedrock-agentcore-control")
class ConvergedControl:
    """An engine that already holds ``held`` (name -> (statement, mode)), every policy ACTIVE."""

    def __init__(self, held, description="AgentCore Gateway Cedar authorization policy"):
        self.calls, self.description = [], description
        self.held = {name: {"policyId": name + ID, "name": name, "status": "ACTIVE", "enforcementMode": mode,
                            "definition": {"cedar": {"statement": text}}, "description": description,
                            "policyArn": f"arn:policy/{name}"} for name, (text, mode) in held.items()}

    def can_paginate(self, _operation):
        """Report no paginator, so the service pages by hand."""
        return False

    def list_policy_summaries(self, **_kwargs):
        """List the held policy names and IDs."""
        return {"policies": [{"name": name, "policyId": name + ID} for name in self.held]}

    def list_policies(self, **_kwargs):  # ListPolicies carries definition, description, status and mode
        """Record the call and list the held policies."""
        self.calls.append(("list", None))
        return {"policies": [dict(item) for item in self.held.values()]}

    def get_policy(self, **request):
        """Record the call and return the held policy."""
        name = request["policyId"].removesuffix(ID)
        self.calls.append(("get", name))
        return self.held[name]

    def update_policy(self, **request):
        """Record the call and update the held definition and mode."""
        name = request["policyId"].removesuffix(ID)
        self.calls.append(("update", name))
        self.held[name] |= {"definition": request["definition"],
                                           "enforcementMode": request["enforcementMode"]}
        return {"policyId": request["policyId"], "status": "UPDATING"}


def _apply(control, monkeypatch, **statements):
    from aigp.core.gateway_policies import GatewayPolicy
    from aigp.governance.policies.backends.agentcore import control_plane

    sleeps = []
    monkeypatch.setattr(control_plane.time, "sleep", sleeps.append)
    engine = AgentCorePolicyEngine(engine_arn="arn:aws:bedrock-agentcore:us-west-2:1:policy-engine/pe-abcdef123456",
                                   mode="ENFORCE", region="us-west-2", client=control)
    arns = engine.apply(tuple(GatewayPolicy(name=name, language="cedar", statement=text)
                              for name, text in statements.items()))
    return arns, sleeps


def test_a_timeout_on_one_policy_reports_every_status(monkeypatch):
    from aigp.governance.policies.backends.agentcore import control_plane

    control = ConvergedControl({"a": (cedar("permit", "a"), "LOG_ONLY"), "b": (cedar("permit", "b"), "LOG_ONLY")})
    original = control.update_policy

    def slow_update(**request):
        response = original(**request)
        control.held[request["policyId"].removesuffix(ID)]["status"] = "UPDATING"
        return response

    control.update_policy = slow_update
    clock = iter(range(0, 1000, 5))
    monkeypatch.setattr(control_plane, "time", SimpleNamespace(monotonic=lambda: next(clock), sleep=lambda _s: None))
    with pytest.raises(control_plane.PolicyNotActiveError, match="'b'.*UPDATING") as error:
        _apply(control, monkeypatch, a=cedar("permit", "a"), b=cedar("permit", "b2"))
    assert [item["status"] for item in error.value.results] == ["ACTIVE", "UPDATING"]


ARN = "arn:aws:bedrock-agentcore:us-west-2:111122223333:gateway/g"


def paused_gateway():
    """A shared gateway with tool, agent and model routes for the pause tests."""
    tools = [{"name": "docs___search", "target_id": "docs", "route_kind": "tool"},
             {"name": "agent", "target_id": "agent", "route_kind": "a2a"},
             {"name": "primary.model", "target_id": "model-primary", "route_kind": "model"}]
    return {"gateway_arn": ARN, "clients": [
        {"client_id": "client1", "scope_ref": SPOKE, "tools": tools, "agent_client": {"client_id": "agent1"}},
        {"client_id": "other1", "scope_ref": "application:spoke-b", "tools": tools}]}


def test_a_pause_forbid_names_every_client_of_the_scope_until_its_expiry():
    from datetime import UTC, datetime

    from aigp_console_api.policy_routes import pause_forbid_policy

    until = datetime(2026, 11, 15, 8, 30, tzinfo=UTC)
    whole = pause_forbid_policy(paused_gateway(), routing_scope=SPOKE, target_ref="*", expires_at=until)
    assert whole.statement.startswith("forbid (\n    principal,\n    action,\n")
    assert 'context.system.now < datetime("2026-11-15T08:30:00Z")' in whole.statement
    assert ('(principal.getTag("client_id") == "agent1" || principal.getTag("client_id") == "client1")'
            in whole.statement and "other1" not in whole.statement and "resource == AgentCore::Gateway::" in whole.statement)
    actions = {route: pause_forbid_policy(paused_gateway(), routing_scope=SPOKE, target_ref=route,
                                          expires_at=until).statement.split("\n")[2].strip()
               for route in ("docs___search", "agent", "primary.model")}
    assert actions == {"docs___search": 'action == AgentCore::Action::"docs___search",',
                       "agent": 'action == AgentCore::Action::"agent___POST:/invocations",',
                       "primary.model": 'action in AgentCore::Action::"model-primary",'}
    with pytest.raises(ValueError, match="not an approved route"):
        pause_forbid_policy(paused_gateway(), routing_scope=SPOKE, target_ref="nope", expires_at=until)


def test_a_pause_is_an_active_forbid_at_once_and_restore_sets_it_log_only(wired):
    from datetime import UTC, datetime, timedelta

    from aigp_console_api.policy_routes import PauseForbids

    state, _, _, engine, _, service = wired
    publish(state, service, HUB, permit_docs=cedar("permit", "docs___search").replace(
        "principal,", 'principal == AgentCore::OAuthUser::"agent1",'))
    activate(state, service, HUB, "permit_docs")
    assert engine.decide("docs___search") == "ALLOW"
    now = datetime(2026, 11, 14, 9, 0, tzinfo=UTC)
    forbids = PauseForbids(service, paused_gateway, clock=lambda: now)
    forbids.apply(routing_scope=SPOKE, target_ref="docs___search",
                  expires_at=now + timedelta(hours=1), actor="actor:executor")
    [forbid] = [item for item in service.view(HUB).policies if item.name.startswith("pause_")]
    assert forbid.enforcement_mode == "ACTIVE" and engine.decide("docs___search") == "DENY"  # no shadow test
    forbids.lift(routing_scope=SPOKE, target_ref="docs___search", actor="actor:executor")
    [lifted] = [item for item in service.view(HUB).policies if item.name == forbid.name]
    assert lifted.enforcement_mode == "LOG_ONLY" and engine.decide("docs___search") == "ALLOW"
    assert forbids.lift(routing_scope=SPOKE, target_ref="agent", actor="actor:executor") is None  # never paused
    engine.mode = "LOG_ONLY"  # a forbid would apply no decision: the pause is refused, not recorded
    assert "LOG_ONLY" in refused(lambda: forbids.apply(routing_scope=SPOKE, target_ref="*", actor="actor:executor",
                                                       expires_at=now + timedelta(hours=1)), 409)


def test_a_pause_still_applying_settles_on_read_and_is_lifted_only_once_it_lands(wired):
    """demo 15 Nov: a CREATING forbid made restore lift 'nothing' (it landed ACTIVE afterwards), and its RUNNING
    operation, never re-read, refused every later pause with 409."""
    from datetime import UTC, datetime, timedelta

    from aigp_console_api.policy_routes import PauseForbids

    state, _, _, engine, _, service = wired
    publish(state, service, HUB, permit_docs=cedar("permit", "docs___search").replace(
        "principal,", 'principal == AgentCore::OAuthUser::"agent1",'))
    activate(state, service, HUB, "permit_docs")
    now = datetime(2026, 11, 14, 9, 0, tzinfo=UTC)
    forbids = PauseForbids(service, paused_gateway, clock=lambda: now)
    engine.validating = 3  # still CREATING through the pause, one state read and the refused lift
    forbids.apply(routing_scope=SPOKE, target_ref="docs___search", expires_at=now + timedelta(hours=1),
                  actor="actor:executor")
    mode, latest = forbids.state(routing_scope=SPOKE, target_ref="docs___search")
    assert mode is None and latest.state is JobState.RUNNING  # not blocking yet, and said so
    detail = refused(lambda: forbids.lift(routing_scope=SPOKE, target_ref="docs___search", actor="a"), 409)
    assert detail["operation_ref"] == latest.operation_ref  # a restore now would leave it to land ACTIVE
    mode, latest = forbids.state(routing_scope=SPOKE, target_ref="docs___search")  # the read converges it
    assert mode == "ACTIVE" and latest.state is JobState.SUCCEEDED and engine.decide("docs___search") == "DENY"
    forbids.lift(routing_scope=SPOKE, target_ref="docs___search", actor="actor:executor")
    assert forbids.state(routing_scope=SPOKE, target_ref="docs___search")[0] == "LOG_ONLY"


def test_a_pause_submitted_while_a_restore_converges_keeps_the_restore(wired):
    """demo r5-c 11 Dec (CloudTrail): the ``*`` restore (UpdatePolicy LOG_ONLY 09:12:16) was still validating when a
    route disable was submitted; its desired set came from the committed set before the restore committed, so
    UpdatePolicy 09:14:37 re-sent the ``*`` forbid ACTIVE and the Gateway denied every call until its expiry."""
    from datetime import UTC, datetime, timedelta

    from aigp_console_api.policy_routes import PauseForbids, pause_forbid_policy

    state, _, _, engine, _, service = wired
    publish(state, service, HUB, permit_docs=cedar("permit", "docs___search").replace(
        "principal,", 'principal == AgentCore::OAuthUser::"agent1",'))
    activate(state, service, HUB, "permit_docs")
    now = datetime(2026, 12, 11, 9, 11, tzinfo=UTC)
    forbids = PauseForbids(service, paused_gateway, clock=lambda: now)
    forbids.apply(routing_scope=SPOKE, target_ref="*", expires_at=now + timedelta(minutes=15), actor="actor:x")
    star = pause_forbid_policy(paused_gateway(), routing_scope=SPOKE, target_ref="*", expires_at=now).name
    engine.validating = 1  # the restore is still UPDATING when its request answers
    forbids.lift(routing_scope=SPOKE, target_ref="*", actor="actor:x")
    forbids.apply(routing_scope=SPOKE, target_ref="docs___search", expires_at=now + timedelta(minutes=15),
                  actor="actor:x")
    assert engine.policies[star].enforcement_mode == "LOG_ONLY"  # was re-sent ACTIVE
    assert {item.name: item.enforcement_mode for item in service.view(HUB).policies}[star] == "LOG_ONLY"
    assert engine.decide("docs___search") == "DENY"  # the route disable itself still applies


# --- T10.11: add and remove at run time, with a reason and a receipt ------------------------------------------------


def _throttling_control(throttles):
    """A control plane whose first ``throttles`` GetPolicy reads answer ThrottlingException (429), as live r5-b."""
    calls = []

    class Control:
        def can_paginate(self, _operation):
            return False

        def list_policy_summaries(self, **_kwargs):
            return {"policies": []}

        list_policies = list_policy_summaries

        def create_policy(self, **request):
            return {"policyId": request["name"]}

        def get_policy(self, **request):
            calls.append(request["policyId"])
            if len(calls) <= throttles:
                raise ClientError({"Error": {"Code": "ThrottlingException", "Message": "Too Many Requests"},
                                   "ResponseMetadata": {"HTTPStatusCode": 429, "RequestId": f"req-{len(calls)}"}},
                                  "GetPolicy")
            return {"status": "ACTIVE", "policyArn": f"arn:policy/{request['policyId']}"}

    return Control(), calls


def test_a_throttle_past_the_budget_answers_429_with_the_aws_error_unmasked():
    from aigp.core.gateway_policies import GatewayPolicy
    from aigp_console_api.policy_routes import _aws_error

    control, calls = _throttling_control(throttles=99)
    slept = []
    engine = AgentCorePolicyEngine(engine_arn="arn:aws:bedrock-agentcore:us-west-2:1:policy-engine/pe-1",
                                   mode="ENFORCE", region="us-west-2", client=control, sleep=slept.append)
    with pytest.raises(ClientError) as raised:
        engine.apply((GatewayPolicy(name="c", language="cedar", statement=cedar("permit", "x")),))
    assert len(calls) == 3 and slept == [1.0, 2.0]  # bounded: 3 attempts, 3 s of backoff
    refusal = _aws_error(raised.value)
    assert refusal.status_code == 429
    assert refusal.detail == {"aws_error_code": "ThrottlingException", "message": "Too Many Requests",
                              "request_id": "req-3"}


def test_a_policy_validation_refusal_is_not_retried():
    from aigp.core.gateway_policies import GatewayPolicy

    class Control:
        def can_paginate(self, _operation):
            return False

        def list_policy_summaries(self, **_kwargs):
            return {"policies": []}

        list_policies = list_policy_summaries

        def create_policy(self, **_request):
            raise ClientError({"Error": {"Code": "ValidationException", "Message": "bad"},
                               "ResponseMetadata": {"HTTPStatusCode": 400}}, "CreatePolicy")

    slept = []
    engine = AgentCorePolicyEngine(engine_arn="arn:aws:bedrock-agentcore:us-west-2:1:policy-engine/pe-1",
                                   mode="ENFORCE", region="us-west-2", client=Control(), sleep=slept.append)
    with pytest.raises(ClientError, match="ValidationException"):
        engine.apply((GatewayPolicy(name="c", language="cedar", statement=cedar("permit", "x")),))
    assert slept == []


def test_the_pause_view_reads_the_engine_so_a_forbid_rearmed_under_a_restore_still_blocks(wired, monkeypatch):
    """demo r5-c 11 Dec: a lost update re-armed the ``*`` forbid ACTIVE while its record said RESTORE; the view showed
    nothing blocking and the Gateway denied every call for 10 minutes. The view now reads the engine (ListPolicies)."""
    from aigp_console_api.policy_routes import PauseForbids, pause_forbid_policy
    from apps.console.api.tests import test_executor_routes as er

    state, _, _, engine, _, service = wired
    publish(state, service, HUB, permit_docs=cedar("permit", "docs___search").replace(
        "principal,", 'principal == AgentCore::OAuthUser::"agent1",'))
    activate(state, service, HUB, "permit_docs")
    forbids = PauseForbids(service, paused_gateway)
    monkeypatch.setattr("aigp_console_api.policy_routes.pause_forbids_from_environment", lambda _service: forbids)
    client, console, _, _ = er._console(monkeypatch)
    assert client.post("/v1/execute/pause", json=er.body(), headers={"Idempotency-Key": "p"}).status_code == 200
    star = pause_forbid_policy(paused_gateway(), routing_scope=SPOKE, target_ref="*", expires_at=utc_now()).name
    armed = engine.policies[star]
    restored = client.post("/v1/execute/restore", json={"routing_scope": SPOKE, "target_ref": "*",
                                                        "expected_version": 1}, headers={"Idempotency-Key": "r"})
    assert restored.json()["blocking_target_refs"] == [] and engine.policies[star].enforcement_mode == "LOG_ONLY"
    engine.policies[star] = armed  # the lost update: the engine holds the ACTIVE forbid again
    view = client.get("/v1/execute/pause", params={"routing_scope": SPOKE}).json()
    assert [item["action"] for item in view["overrides"]] == ["restore"]
    assert view["blocking_target_refs"] == ["*"] and view["engine_active_without_override"] == ["*"]
    assert view["engine_state"]["*"]["mode"] == "ACTIVE"
    again = client.post("/v1/execute/restore", json={"routing_scope": SPOKE, "target_ref": "*"},
                        headers={"Idempotency-Key": "r2"}).json()  # restore lifts it again, with no new record
    assert again["blocking_target_refs"] == [] == again["engine_active_without_override"]
    assert engine.policies[star].enforcement_mode == "LOG_ONLY" and len(console.overrides) == 1
    engine.validating = 1  # the engine lists the forbid UPDATING: it may still enforce, so it still blocks
    engine.policies[star] = engine.policies[star].model_copy(update={"enforcement_mode": "LOG_ONLY"})
    assert forbids.engine_active(routing_scope=SPOKE) == ("*",)
