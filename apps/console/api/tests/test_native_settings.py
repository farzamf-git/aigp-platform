"""Lane P5: renderer, settings artifact, Controls that apply, Control check, approval, audit chain, runner and the
AppConfig PRE_START_DEPLOYMENT extension with its own restore. Hermetic: fake AWS clients, no network."""
from __future__ import annotations

import base64
import hashlib
import json
import re
import tomllib
from pathlib import Path
from types import SimpleNamespace

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from aigp.shared.identity import PrincipalIdentity, PrincipalType
from aigp_console_api import audit_chain, native_settings, settings_extension, settings_runner
from aigp_console_api.auth import ConsolePrincipal, resolve_principal
from aigp_console_api.control_configuration_contracts import (
    ControlLevel,
    ControlSetVersion,
    SignedControlSet,
)
from aigp_console_api.native_contracts import BuildNeeds, HubModelRoute, UseCaseStackArtifactRef
from aigp_console_api.native_routes import native_router
from aigp_console_api.registry_visibility import required_metadata
from aigp_console_api.spokes import PROMPT_ATTACK_STRENGTH, RETENTION_DAYS
from aigp_console_api.state import ConsoleState
from apps.console.api.tests.aws_shapes import shaped
from tests.support.live_values import require_live_files

require_live_files()  # demo.toml: absent from the public export
ACCOUNT = tomllib.loads((Path(__file__).parents[2] / "infra/config/demo.toml").read_text())["account"]
ARN = f"arn:aws:bedrock-agentcore:us-west-2:{ACCOUNT}:gateway/aigp-demo-gw-abc"
ENV = {"AIGP_GATEWAY_ARN": ARN}
UC = "use-case:simple-rag"
NEEDS = BuildNeeds(tools=("kb___search",), models=("model-a",), max_tokens=1024, rpm=60, tpm=20000, model_target="kb-model",
                   target_ref="target:kb")
TAGS = "\n      Tags: [{Key: aigp:use-case-ref, Value: !Ref UseCaseRef}]"
# A Runtime whose logs go to a CloudWatch log group of the template and whose traces go to X-Ray, all tagged.
TEMPLATE = f"""Parameters:
  UseCaseRef: {{Type: String, Default: "{UC}"}}
Resources:
  Runtime:
    Type: AWS::BedrockAgentCore::Runtime
    Properties: {{AgentRuntimeName: simple_rag}}
  RuntimeLogGroup:
    Type: AWS::Logs::LogGroup
    Properties:
      RetentionInDays: 30{TAGS}
  LogSource:
    Type: AWS::Logs::DeliverySource
    Properties:
      LogType: APPLICATION_LOGS
      ResourceArn: !GetAtt Runtime.AgentRuntimeArn{TAGS}
  TraceSource:
    Type: AWS::Logs::DeliverySource
    Properties:
      LogType: TRACES
      ResourceArn: !GetAtt Runtime.AgentRuntimeArn{TAGS}
  LogDestination:
    Type: AWS::Logs::DeliveryDestination
    Properties:
      DestinationResourceArn: !GetAtt RuntimeLogGroup.Arn{TAGS}
  TraceDestination:
    Type: AWS::Logs::DeliveryDestination
    Properties:
      DeliveryDestinationType: XRAY{TAGS}
  LogDelivery:
    Type: AWS::Logs::Delivery
    Properties:
      DeliverySourceName: !Ref LogSource
      DeliveryDestinationArn: !GetAtt LogDestination.Arn{TAGS}
  TraceDelivery:
    Type: AWS::Logs::Delivery
    Properties:
      DeliverySourceName: !Ref TraceSource
      DeliveryDestinationArn: !GetAtt TraceDestination.Arn{TAGS}
  Record:
    Type: AWS::AgentRegistry::RegistryRecord
    Properties:
      RegistryId: abcdefghijkl
      Name: simple-rag.agent
      DisplayName: Simple RAG
      Description: The simple RAG agent (the hub record design's required fields and metadata).
      RecordType: AGENT
      Descriptors: {{}}
      CustomMetadata:
        use_case: !Ref UseCaseRef
        {{metadata}}
""".replace("{metadata}", "\n        ".join(f"{key}: x" for key in required_metadata() if key != "use_case"))
STACK = UseCaseStackArtifactRef(use_case_ref=UC, stack_name="aigp-demo-simple-rag", template_ref="s3://b/t.yaml",
                                template_digest="sha256:" + hashlib.sha256(TEMPLATE.encode()).hexdigest())
CONFIG = dict.fromkeys(settings_runner.KEYS, "x") | {"account": ACCOUNT}


def control_set(scope_ref: str, controls: dict, version: int = 1) -> SignedControlSet:
    level = ControlLevel.HUB if scope_ref == "hub" else ControlLevel.SPOKE
    record = ControlSetVersion.model_construct(level=level, scope_ref=scope_ref, version=version)
    return SignedControlSet.model_construct(record=record, controls=controls)


def make_state(client_id: str | None = "client1", hub: dict | None = None) -> ConsoleState:
    state = ConsoleState()
    state.use_cases["simple-rag"] = SimpleNamespace(use_case=SimpleNamespace(
        id="simple-rag", use_case_ref=UC, spoke_ref="spoke:team-a", gateway_client_id=client_id))
    if hub is not None:
        state.control_sets["hub@1"] = control_set("hub", hub)
    return state


def test_the_renderer_is_deterministic_and_names_the_client_the_gateway_and_the_prefix():
    one = native_settings.render_use_case(UC, "client1", NEEDS, {}, ARN)
    two = native_settings.render_use_case(UC, "client1", NEEDS, {}, ARN)
    assert one == two and one.digest == native_settings.artifact_digest(one)
    assert all(p.name.startswith("aigp_usecase_simple_rag_") and len(p.name) <= 48 for p in one.cedar_policies)
    permit = one.cedar_policies[0].definition
    assert 'AgentCore::OAuthUser::"client1"' in permit and ARN in permit and '"kb___search"' in permit
    assert [(r.name, r.entries[0].values, r.entries[0].limit) for r in one.rate_limits] == [
        ("rl-uc-rpm", ("client1",), 60), ("rl-uc-tpm", ("client1",), 20000)]
    assert native_settings.render_use_case(UC, "client2", NEEDS, {}, ARN).digest != one.digest


def test_the_max_tokens_and_model_caps_render_on_the_inference_targets_actions_only():
    """The caps name the model target's action group (only its actions carry context.input); without one, none."""
    agent = NEEDS.model_copy(update={"tools": ("simple-rag-agent___POST:/invocations",), "model_target": None})
    names = [p.name for p in native_settings.render_use_case(UC, "client1", agent, {}, ARN).cedar_policies]
    assert names == ["aigp_usecase_simple_rag_permit"]
    routed = agent.model_copy(update={"model_target": "simple-rag-model"})
    policies = native_settings.render_use_case(UC, "client1", routed, {"max_tokens": 512}, ARN).cedar_policies
    permit, *caps = (p.definition for p in policies)
    assert 'AgentCore::Action::"simple-rag-model"' in permit and len(caps) == 2
    assert all('action in AgentCore::Action::"simple-rag-model"' in item for item in caps)
    assert "context.input.max_tokens > 512" in caps[0]  # the hub's cap below the need of 1024
    artifact = native_settings.render_use_case(UC, "client1", routed, {}, ARN)
    assert native_settings.needs_of(artifact).model_target == "simple-rag-model"
    assert native_settings.needs_of(artifact).tools == routed.tools


def test_hub_and_spoke_levels_render_forbids_only_and_a_spoke_without_clients_renders_nothing():
    hub = native_settings.render_level("hub", "hub", {"tools.allowed": ["kb___search"], "max_tokens": 4096,
                                                      "rate.hub_tpm": 100000}, ARN)
    assert all(p.definition.startswith("forbid") for p in hub.cedar_policies) and hub.gateway_target is None
    assert hub.rate_limits[0].name == "rl-hub-tpm" and hub.rate_limits[0].entries[0].values == ("*",)
    # No every-action max_tokens forbid (the engine refuses it, W5c): the use case's route forbid carries the cap.
    assert not any(p.name.endswith("_max_tokens") for p in hub.cedar_policies)
    spoke_controls = {"tools.allowed": ["kb___search"], "max_tokens": 10}
    assert native_settings.render_level("spoke", "spoke:team-a", spoke_controls, ARN).cedar_policies == ()
    spoke = native_settings.render_level("spoke", "spoke:team-a", spoke_controls, ARN, clients=("c1",))
    assert '[AgentCore::OAuthUser::"c1"].contains(principal)' in spoke.cedar_policies[0].definition


def test_the_request_limits_document_holds_the_hub_default_and_each_clients_tighter_limits():
    """A3: ``*`` is the hub's limits; a use case client gets the values in effect (a spoke may only lower them), and
    its artifact carries them, so a limits save changes the digest and re-runs the use case."""
    hub = {f"gateway.model_request.{name}": value for name, value in (
        ("system_chars", 100000), ("history_turns", 20), ("history_turn_chars", 99999), ("request_turn_chars", 100000))}
    state = make_state(hub=hub)
    state.control_sets["spoke:team-a@1"] = control_set("spoke:team-a", {"gateway.model_request.system_chars": 2000})
    clients = native_settings.request_limits_document(state).clients
    assert (clients["*"].system_chars, clients["client1"].system_chars) == (100000, 2000)
    assert clients["client1"].request_turn_chars == 100000
    controls = native_settings.controls_in_effect(state, state.use_cases["simple-rag"])
    artifact = native_settings.render_use_case(UC, "client1", NEEDS, controls, ARN)
    assert artifact.request_limits == clients["client1"]
    assert artifact.digest != native_settings.render_use_case(UC, "client1", NEEDS, hub, ARN).digest
    with pytest.raises(native_settings.RenderRefused, match="gateway.model_request"):
        native_settings.request_limits(hub | {"gateway.model_request.history_turns": 21})


GUARDED = {"guardrails.enabled": True, "guardrails.prompt_attack.threshold": 0.4,
           "guardrails.content_filter.threshold": 0.2}


def test_guardrails_in_effect_render_when_guardrails_rules_and_refuse_without_a_threshold():
    with pytest.raises(native_settings.RenderRefused, match="prompt_attack.threshold"):
        native_settings.render_use_case(UC, "client1", NEEDS, {"guardrails.enabled": True}, ARN)
    artifact = native_settings.render_use_case(UC, "client1", NEEDS.model_copy(update={"guardrail_input": "query"}),
                                               GUARDED, ARN)
    rule = artifact.guardrail_rules[0].definition
    assert "when guardrails" in rule and "PromptAttack" in rule and "context.input.query" in rule
    assert native_settings.needs_of(artifact).guardrail_input == "query"  # a re-render keeps the checked field


def test_guardrails_on_screen_the_model_route_input_at_the_hub_thresholds():
    route = HubModelRoute(route_ref="route:r-1", target_name="aigp-route-r-1", model_id="us.anthropic.m",
                          max_tokens=4096)
    rules = {item.name: item.definition for item in
             native_settings.render_use_case(UC, "client1", NEEDS, GUARDED, ARN, route).guardrail_rules}
    group = 'action in AgentCore::Action::"aigp-route-r-1"'
    attack, content_in = (rules["aigp_usecase_simple_rag_guard_in_promptattack"],
                          rules["aigp_usecase_simple_rag_guard_in_contentfilter"])
    assert attack.startswith("forbid") and group in attack and '"PROMPT_LEAKAGE"' in attack
    assert '"$.messages[*].content[*].text"' in attack and "$.system" not in attack and 'decimal("0.4")' in attack
    assert content_in.startswith("forbid") and group in content_in and 'decimal("0.2")' in content_in
    assert len(rules) == 2  # input rules only (no output rule); Build named no guardrail_input: no tool rule
    # The call and its score on one line: a line break before .maxConfidenceScore() fails every live evaluation.
    assert all(re.search(r"\]\)\.maxConfidenceScore\(\)\.greaterThan\(decimal", rule) for rule in (attack, content_in))


def test_guardrails_off_or_unset_render_no_guardrail_policy():
    for controls in ({}, GUARDED | {"guardrails.enabled": False}):
        assert native_settings.render_use_case(UC, "client1", NEEDS, controls, ARN).guardrail_rules == ()


def test_controls_that_apply_flag_each_hub_cap_or_catalog_that_denies_a_need():
    state = make_state(hub={"tools.allowed": ["other___tool"], "max_tokens": 512})
    found = native_settings.preview(state, UC, NEEDS, STACK, ENV).conflicts
    assert {(c.level, c.policy_name, c.need) for c in found} == {
        ("hub", "aigp_hub_all_catalog", "kb___search"), ("hub", "aigp_hub_all_max_tokens", "max_tokens")}


def test_a_proposed_use_case_value_that_loosens_the_hub_shows_in_build():
    state = make_state(hub={RETENTION_DAYS: 90, PROMPT_ATTACK_STRENGTH: "MEDIUM"})
    proposed = {RETENTION_DAYS: 30, PROMPT_ATTACK_STRENGTH: "HIGH"}
    found = native_settings.preview(state, UC, NEEDS, STACK, ENV, proposed=proposed).conflicts
    assert [(c.level, c.need) for c in found] == [("hub", RETENTION_DAYS)]


def test_preview_fails_closed_without_the_owner_client_id_or_gateway_arn():
    assert "Cognito client" in native_settings.preview(make_state(None), UC, NEEDS, STACK, ENV).reason
    assert "AIGP_GATEWAY_ARN" in native_settings.preview(make_state(), UC, NEEDS, STACK, {}).reason
    assert native_settings.preview(make_state(), UC, NEEDS, STACK, ENV).settings_artifact is not None


def test_the_audit_chain_verifies_and_any_altered_record_fails():
    state = ConsoleState()
    for index in range(3):
        audit_chain.append(state, scope_ref=UC, action="a", subject_ref="s", actor_ref="actor:x", payload={"i": index})
    assert audit_chain.verify(state, UC).outcome == "PASS"
    assert audit_chain.verify(state, "use-case:none").outcome == "UNKNOWN"
    key = sorted(state.audit_records)[1]
    state.audit_records[key] = state.audit_records[key].model_copy(update={"actor_ref": "actor:mallory"})
    result = audit_chain.verify(state, UC)
    assert result.outcome == "FAIL" and result.first_broken_sequence == 1


def test_an_audit_chain_page_is_the_newest_records_before_a_sequence():
    state = ConsoleState()
    for index in range(7):
        audit_chain.append(state, scope_ref=UC, action="a", subject_ref="s", actor_ref="actor:x", payload={"i": index})
    sequences = lambda **page: [item.sequence for item in audit_chain.chain(state, UC, **page).records]  # noqa: E731
    assert sequences() == list(range(7))
    assert sequences(limit=5) == [2, 3, 4, 5, 6]
    assert sequences(limit=5, before=2) == [0, 1]
    assert sequences(limit=5, before=0) == [] and audit_chain.chain(state, "use-case:none", limit=5).records == ()


def approved_state():
    state = make_state()
    artifact = native_settings.preview(state, UC, NEEDS, STACK, ENV).settings_artifact
    state.settings_changes[artifact.digest] = artifact
    result = native_settings.check(state, artifact, STACK, None, TEMPLATE)
    approval = native_settings.approve(state, artifact, STACK, result, actor="actor:c", reason="first")
    return state, artifact, approval


def test_the_observability_row_fails_unless_the_runtime_delivers_tagged_logs_and_traces():
    state = make_state()
    artifact = native_settings.preview(state, UC, NEEDS, STACK, ENV).settings_artifact

    def row(template):
        found = native_settings.check(state, artifact, STACK, None, template).rows
        return next((item.outcome, item.detail) for item in found if item.name == "observability")

    assert row(TEMPLATE)[0] == "PASS"
    assert row(None) == ("FAIL", "The candidate carries no template text to check")
    no_traces = TEMPLATE.replace("DeliveryDestinationType: XRAY", "DeliveryDestinationType: S3")
    assert row(no_traces) == ("FAIL", "Runtime: no TRACES delivery to X-Ray")
    untagged = TEMPLATE.replace(f'Default: "{UC}"', 'Default: "use-case:other"')
    outcome, detail = row(untagged)
    assert outcome == "FAIL" and "LogDelivery: not tagged" in detail and "RuntimeLogGroup: not tagged" in detail


def test_one_approval_record_names_both_digests_and_a_failing_check_refuses():
    state, artifact, approval = approved_state()
    record = audit_chain.chain(state, UC).records[-1]
    payload = audit_chain.payload(state, record)["approval"]
    assert (payload["settings_artifact_digest"], payload["stack_template_digest"]) == (artifact.digest,
                                                                                       STACK.template_digest)
    assert approval.audit_ref == f"audit:{UC}@00000000" and approval.stack_artifact == STACK
    bad = make_state(hub={"max_tokens": 1})
    failing = native_settings.check(bad, artifact, STACK, None, TEMPLATE)
    assert not failing.passed
    with pytest.raises(ValueError, match="check row fails"):
        native_settings.approve(bad, artifact, STACK, failing, actor="actor:c", reason="r")


@shaped("appconfig")
class FakeAppConfig:
    def __init__(self, state="COMPLETE"):
        self.calls, self.state = [], state

    def create_hosted_configuration_version(self, **kwargs):
        self.calls.append(("version", kwargs["ConfigurationProfileId"], kwargs["Content"]))
        return {"VersionNumber": len(self.calls)}

    def start_deployment(self, **kwargs):
        self.calls.append(("deploy", kwargs["ConfigurationProfileId"], kwargs["ConfigurationVersion"]))
        return {"DeploymentNumber": 7}

    def get_deployment(self, **_):
        return {"State": self.state, "EventLog": [{"Description": "extension failed: CREATE_FAILED: bad"}]}


STS = SimpleNamespace(get_caller_identity=lambda: {"Account": ACCOUNT})


def test_the_runner_refuses_an_unapproved_digest_or_another_account_and_deploys_nothing():
    state = make_state()
    artifact = native_settings.preview(state, UC, NEEDS, STACK, ENV).settings_artifact
    appconfig = FakeAppConfig()
    with pytest.raises(settings_runner.RunRefused, match="No approval"):
        settings_runner.run(state, artifact, appconfig=appconfig, sts=STS, config=CONFIG, actor="actor:e")
    other = SimpleNamespace(get_caller_identity=lambda: {"Account": str(int(ACCOUNT) + 1)})
    with pytest.raises(settings_runner.RunRefused, match="account"):
        settings_runner.run(state, artifact, appconfig=appconfig, sts=other, config=CONFIG, actor="actor:e")
    assert appconfig.calls == []


def test_an_approved_run_is_effective_audited_and_publishes_the_projection_a_failed_one_is_not():
    state, artifact, _ = approved_state()
    appconfig = FakeAppConfig()
    result = settings_runner.run(state, artifact, appconfig=appconfig, sts=STS, config=CONFIG, actor="actor:e",
                                 sleep=lambda _: None)
    assert result.outcome == "effective" and result.audit_digest == audit_chain.chain(state, UC).records[-1].record_digest
    projection = json.loads(appconfig.calls[2][2])
    assert projection["projection_of"] == "approved-audit-record" and projection["monthly_budget_usd"] is None  # unset: unknown, no $200 fallback
    assert projection["max_tokens"] == 1024 and projection["tools"] == ["kb___search"]
    deployed = [profile for kind, profile, _ in appconfig.calls if kind == "deploy"]
    assert deployed[-1] == CONFIG["limits_profile_id"]  # A3 in the run itself: no browser needed for the limits
    failed = settings_runner.run(state, artifact, appconfig=FakeAppConfig("ROLLED_BACK"), sts=STS, config=CONFIG,
                                 actor="actor:e", sleep=lambda _: None)
    assert failed.outcome == "not-effective" and "CREATE_FAILED" in failed.reasons[0]
    assert audit_chain.verify(state, UC).outcome == "PASS"


@shaped("bedrock-agentcore-control")
class FakeAgentCore:
    """ListPolicies/Create/Update/Delete/Get and rate limits; ``fail`` makes new policies CREATE_FAILED."""

    def __init__(self, policies=None, fail=False):
        self.policies = dict(policies or {})
        self.limits, self.fail, self.deleted, self.gone = {}, fail, [], set()

    def can_paginate(self, _operation):
        for name in self.gone:
            self.policies.pop(name, None)
        self.gone = set()
        return True

    def get_paginator(self, operation):
        source = {"list_policies": lambda: {"policies": list(self.policies.values())},
                  "list_policy_summaries": lambda: {"policies": list(self.policies.values())},
                  "list_gateway_rate_limits": lambda: {"rateLimits": list(self.limits.values())}}[operation]
        return SimpleNamespace(paginate=lambda **_: [source()])

    def create_policy(self, **request):
        status = "CREATE_FAILED" if self.fail else "ACTIVE"
        self.policies[request["name"]] = {"name": request["name"], "policyId": request["name"], "status": status,
                                          "statusReasons": ["Overly permissive"] if self.fail else [],
                                          "definition": request["definition"],
                                          "enforcementMode": request.get("enforcementMode", "ACTIVE")}
        return {"policyId": request["name"], "status": "CREATING"}

    def update_policy(self, **request):
        current = self.policies[request["policyId"]]
        current.update(definition=request["definition"], enforcementMode=request["enforcementMode"],
                       status="ACTIVE")
        return {"policyId": request["policyId"]}

    def get_policy(self, policyId, **_):
        return self.policies[policyId]

    def delete_policy(self, policyId, **_):
        self.deleted.append(policyId)
        self.policies[policyId]["status"] = "DELETING"  # the next listing no longer shows it (asynchronous delete)
        self.gone.add(policyId)
        return {"status": "DELETING"}

    def create_gateway_rate_limit(self, **request):
        if any(item.get("dimensionKeys") == request["dimensionKeys"] for item in self.limits.values()):
            raise RuntimeError("ConflictException: a rate limit with the same dimension keys already exists")
        self.limits[request["rateLimitId"]] = {"rateLimitId": request["rateLimitId"], "entries": request["entries"],
                                               "dimensionKeys": request["dimensionKeys"]}

    def update_gateway_rate_limit(self, **request):
        self.limits[request["rateLimitId"]]["entries"] = request["entries"]


def on_engine(name: str) -> str:
    """A rendered policy's name on the fake engine (native_settings.engine_name)."""
    return native_settings.engine_name(name, "aigpengine-0123456789")


def applier(fake):
    return settings_extension.Applier(client=fake, engine_id="aigpengine-0123456789", gateway_id="aigp-demo-gw-0123456789", region="us-west-2",
                                      wait_seconds=5, sleep=lambda _: None)


def event(artifact):
    return {"Type": "PreStartDeployment", "Content": base64.b64encode(artifact.model_dump_json().encode()).decode()}


def test_the_applier_writes_policies_with_enforcement_mode_and_merges_rate_entries():
    artifact = native_settings.render_use_case(UC, "client1", NEEDS, {}, ARN)
    fake = FakeAgentCore({"aigp_usecase_simple_rag_old": {"name": "aigp_usecase_simple_rag_old", "policyId":
                          "aigp_usecase_simple_rag_old", "status": "ACTIVE", "definition": {"cedar": {"statement":
                          "forbid (principal, action, resource);"}}}})
    fake.limits["rl-uc-rpm"] = {"rateLimitId": "rl-uc-rpm", "entries": [
        {"dimensions": {"$.context.jwt.client_id": "other"}, "requests": [{"rate": 5, "period": "minute"}]}]}
    applier(fake).apply(artifact)
    assert set(fake.policies) == {on_engine(p.name) for p in artifact.cedar_policies}  # the old one is removed
    assert all(p["enforcementMode"] == "ACTIVE" for p in fake.policies.values())
    assert [e["dimensions"]["$.context.jwt.client_id"] for e in fake.limits["rl-uc-rpm"]["entries"]] == [
        "other", "client1"]


def test_the_per_tool_call_limit_in_effect_renders_one_bucket_per_tool_and_the_applier_writes_it():
    """rate.tool_calls_per_minute: a Gateway rate limit keyed on (client_id, toolName), entry (client, "*")."""
    assert [r.name for r in native_settings.render_use_case(UC, "client1", NEEDS, {}, ARN).rate_limits] == [
        "rl-uc-rpm", "rl-uc-tpm"]  # unset: no limit
    artifact = native_settings.render_use_case(UC, "client1", NEEDS, {"rate.tool_calls_per_minute": 30}, ARN)
    (spec,) = [r for r in artifact.rate_limits if r.name == "rl-tool-calls"]
    assert spec.dimension_keys == ("$.context.jwt.client_id", "toolName")
    assert (spec.entries[0].values, spec.entries[0].limit, spec.entries[0].period_seconds) == (("client1", "*"), 30, 60)
    fake = FakeAgentCore()
    applier(fake).apply(artifact)
    assert fake.limits["rl-tool-calls"]["entries"] == [{"dimensions": {"$.context.jwt.client_id": "client1",
                                                                      "toolName": "*"},
                                                       "requests": [{"rate": 30, "period": "minute"}]}]
    with pytest.raises(native_settings.RenderRefused):
        native_settings.render_use_case(UC, "client1", NEEDS, {"rate.tool_calls_per_minute": 0}, ARN)


def test_the_foundation_star_rate_zero_default_survives_hub_and_use_case_settings_runs():
    star = {"$.context.jwt.client_id": "*"}
    fake = FakeAgentCore()
    fake.limits["aigp-client-requests"] = {"rateLimitId": "aigp-client-requests", "dimensionKeys": [
        "$.context.jwt.client_id"], "entries": [{"dimensions": star, "requests": [{"rate": 0, "period": "minute"}]}]}
    hub = native_settings.render_level("hub", "hub", {"rate.hub_tpm": 50000}, ARN)
    applier(fake).apply(hub)
    applier(fake).apply(native_settings.render_use_case(UC, "client1", NEEDS, {}, ARN))
    assert set(fake.limits) == {"aigp-client-requests"}  # same dimension keys: one limit, no ConflictException
    entries = {e["dimensions"]["$.context.jwt.client_id"]: e for e in fake.limits["aigp-client-requests"]["entries"]}
    assert entries["*"]["requests"] == [{"rate": 0, "period": "minute"}]
    assert entries["*"]["tokens"] == [{"rate": 50000, "period": "minute"}]
    assert entries["client1"]["requests"] == [{"rate": 60, "period": "minute"}]
    assert entries["client1"]["tokens"] == [{"rate": 20000, "period": "minute"}]


def test_the_hub_assistant_rates_give_the_console_client_its_own_entry_through_the_settings_run():
    """Owner 25 Dec: the Console assistant's client had no entry, so the "*" rate 0 throttled it (429)."""
    fake = FakeAgentCore()
    fake.limits["aigp-client-requests"] = {"rateLimitId": "aigp-client-requests", "dimensionKeys": [
        "$.context.jwt.client_id"], "entries": [{"dimensions": {"$.context.jwt.client_id": "*"},
                                                 "requests": [{"rate": 0, "period": "minute"}]}]}
    controls = {"rate.assistant_rpm": 30, "rate.assistant_tpm": 9000}
    console = native_settings.assistant_client({"AIGP_CONSOLE_JWT_AUDIENCE": "consoleclient, other"})
    applier(fake).apply(native_settings.render_use_case(UC, "client1", NEEDS, controls, ARN, assistant=console))
    entries = {e["dimensions"]["$.context.jwt.client_id"]: e for e in fake.limits["aigp-client-requests"]["entries"]}
    assert entries["consoleclient"]["requests"] == [{"rate": 30, "period": "minute"}]
    assert entries["consoleclient"]["tokens"] == [{"rate": 9000, "period": "minute"}]
    assert entries["*"]["requests"] == [{"rate": 0, "period": "minute"}]
    unset = native_settings.render_use_case(UC, "client1", NEEDS, {}, ARN, assistant=console)
    assert {spec.name for spec in unset.rate_limits} == {"rl-uc-rpm", "rl-uc-tpm"}  # unset: no entry, same digest
    with pytest.raises(native_settings.RenderRefused, match="AIGP_CONSOLE_JWT_AUDIENCE"):
        native_settings.render_use_case(UC, "client1", NEEDS, controls, ARN)


def test_the_assistant_client_gets_one_permit_on_the_use_case_runtime_target_only():
    """Owner 25 Dec: under ENFORCE the Console assistant's calls to a use case's agent hit the default deny (403)."""
    needs = NEEDS.model_copy(update={"tools": ("kb___search", "other___tool")})
    rendered = native_settings.render_use_case(UC, "client1", needs, {}, ARN, assistant="consoleclient")
    (permit,) = [spec for spec in rendered.cedar_policies if spec.name.endswith("_assistant")]
    assert permit.definition == (f'permit (\n    principal is AgentCore::OAuthUser,\n'
                                 f'    action in [AgentCore::Action::"kb___search"],\n'
                                 f'    resource == AgentCore::Gateway::"{ARN}"\n)\nwhen {{ principal.hasTag("client_id") '
                                 f'&& principal.getTag("client_id") == "consoleclient" }};')
    unset = native_settings.render_use_case(UC, "client1", needs, {}, ARN)
    assert not [spec for spec in unset.cedar_policies if spec.name.endswith("_assistant")]


def test_the_foundation_template_rate_limit_holds_only_the_star_entry():
    """Per-client entries are written only through the AgentCore API by the settings run or extension, so changing a
    rate needs no redeploy (and a template Entries change would reset them)."""
    import yaml

    loader = type("L", (yaml.SafeLoader,), {})
    loader.add_multi_constructor("!", lambda loader, suffix, node: None)
    template = Path(__file__).parents[2] / "infra/templates/shared-services.yaml"
    resources = yaml.load(template.read_text(), loader)["Resources"]
    limits = [item for item in resources.values() if item["Type"] == "AWS::BedrockAgentCore::GatewayRateLimit"]
    assert limits and all({value for entry in item["Properties"].get("Entries", ())
                           for value in entry["Dimensions"].values()} <= {"*"} for item in limits)


def test_a_failed_apply_restores_the_previous_policy_set():
    artifact = native_settings.render_use_case(UC, "client1", NEEDS, {}, ARN)
    old = {"name": "aigp_usecase_simple_rag_permit", "policyId": "aigp_usecase_simple_rag_permit",
           "status": "ACTIVE", "enforcementMode": "ACTIVE",
           "definition": {"cedar": {"statement": "permit (principal, action, resource == AgentCore::Gateway::\"x\");"}}}
    fake = FakeAgentCore({old["name"]: dict(old)}, fail=True)
    with pytest.raises(settings_extension.SettingsNotApplied, match="CREATE_FAILED"):
        applier(fake).apply(artifact)
    assert set(fake.policies) == {old["name"]}
    assert fake.policies[old["name"]]["definition"] == old["definition"]


def test_a_guardrail_rule_is_sent_as_definition_policy_and_a_plain_rule_as_definition_cedar():
    artifact = native_settings.render_use_case(UC, "client1", NEEDS.model_copy(update={"guardrail_input": "query"}),
                                               GUARDED, ARN)
    fake = FakeAgentCore()
    applier(fake).apply(artifact)
    guards = {item.name for item in artifact.guardrail_rules}
    assert guards and all(set(fake.policies[on_engine(name)]["definition"]) == {"policy"} for name in guards)
    assert all(set(fake.policies[on_engine(item.name)]["definition"]) == {"cedar"} for item in artifact.cedar_policies)


def test_the_restore_waits_while_a_new_policy_is_creating_before_deleting_it():
    """Live 22:09: DeletePolicy on a CREATING policy is a ConflictException, so the restore waits it out."""
    artifact = native_settings.render_use_case(UC, "client1", NEEDS, {}, ARN)
    fake, polls = FakeAgentCore(), []

    def create_policy(**request):  # the first create is accepted and validating, the next one is refused
        if fake.policies:
            raise ValueError("ValidationException: unexpected token")
        fake.policies[request["name"]] = {"name": request["name"], "policyId": request["name"], "status": "CREATING",
                                          "definition": request["definition"], "enforcementMode": "ACTIVE"}
        return {"policyId": request["name"], "status": "CREATING"}

    def delete_policy(policyId, **request):
        if fake.policies[policyId]["status"] == "CREATING":
            raise RuntimeError("ConflictException: Policy cannot be deleted while its status is CREATING")
        return FakeAgentCore.delete_policy(fake, policyId=policyId, **request)

    def sleep(_):
        polls.append(1)
        for item in fake.policies.values():
            item["status"] = "ACTIVE" if item["status"] == "CREATING" else item["status"]

    fake.create_policy, fake.delete_policy = create_policy, delete_policy
    runner = settings_extension.Applier(client=fake, engine_id="aigpengine-0123456789", gateway_id="aigp-demo-gw-0123456789",
                                        region="us-west-2", wait_seconds=5, sleep=sleep, wait=False)
    with pytest.raises(settings_extension.SettingsNotApplied, match=r"ValidationException.*previous set restored"):
        runner.apply(artifact)
    assert polls and fake.deleted == [on_engine("aigp_usecase_simple_rag_permit")]  # the delete is accepted, not a Conflict


def test_the_extension_only_validates_within_appconfigs_5_seconds_and_writes_nothing(monkeypatch):
    """W5c: a PRE_START_DEPLOYMENT action has 5 s; the extension parses and checks, the Console applies."""
    artifact = native_settings.render_use_case(UC, "client1", NEEDS, {}, ARN)
    monkeypatch.setattr(settings_extension, "applier_from_environment", lambda *_: pytest.fail("no writes"))
    assert settings_extension.extension_handler(event(artifact)) is None
    tampered = artifact.model_copy(update={"agent_flags": {"kill": True}})
    with pytest.raises(ValueError, match="digest"):
        settings_extension.extension_handler(event(tampered))


def test_the_consoles_settings_run_applies_as_the_executor_and_answers_pending():
    """W5c: the run applies the approved artifact without waiting, records the AppConfig version, answers PENDING;
    an unapproved digest is refused before anything is written."""
    state, artifact, _ = approved_state()
    fake = FakeAgentCore()
    quick = settings_extension.Applier(client=fake, engine_id="aigpengine-0123456789",
                                       gateway_id="aigp-demo-gw-0123456789", region="us-west-2", wait=False)
    appconfig = SimpleNamespace(create_hosted_configuration_version=lambda **_: {"VersionNumber": 3},
                                start_deployment=lambda **_: {"DeploymentNumber": 7})
    sts = SimpleNamespace(get_caller_identity=lambda: {"Account": ACCOUNT})
    result = settings_runner.run(state, artifact, appconfig=appconfig, sts=sts, config=CONFIG, actor="actor:x",
                                 applier=quick)
    assert result.outcome == "pending" and set(fake.policies) == {on_engine(p.name) for p in artifact.cedar_policies}
    other = native_settings.render_use_case(UC, "client9", NEEDS, {}, ARN)
    with pytest.raises(settings_runner.RunRefused, match="No approval"):
        settings_runner.run(state, other, appconfig=appconfig, sts=sts, config=CONFIG, actor="actor:x", applier=quick)


def test_routes_preview_store_list_check_approve_and_audit_end_to_end(monkeypatch):
    monkeypatch.setenv("AIGP_GATEWAY_ARN", ARN)
    state = make_state()
    app = FastAPI()
    app.include_router(native_router(state, None))
    actions = {"actions": frozenset({"build:read", "build:edit", "control:read", "control:activate"})}
    app.dependency_overrides[resolve_principal] = lambda: ConsolePrincipal(PrincipalIdentity(
        principal_type=PrincipalType.HUMAN, subject_key="controller", identity_provider="local",
        security_domain_id="security-domain:reference"), actions["actions"], frozenset({"*"}))
    http = TestClient(app)
    preview = http.post("/v1/build/native/preview", json={
        "use_case_ref": UC, "needs": NEEDS.model_dump(mode="json"), "stack_artifact": STACK.model_dump(mode="json")})
    artifact = preview.json()["settings_artifact"]
    assert preview.status_code == 200 and preview.json()["conflicts"] == []
    assert http.post("/v1/control/native/settings-changes", json=artifact).status_code == 200
    unsubmitted = {"use_case_ref": UC, "settings_artifact_digest": artifact["digest"], "reason": "r"}
    assert http.post("/v1/control/native/approvals", json=unsubmitted).status_code == 409  # no stack: fail closed
    assert http.post("/v1/build/native/candidates", json={"settings_artifact": artifact}).status_code == 422
    submitted = http.post("/v1/build/native/candidates", json={"settings_artifact": artifact, "stack_template": TEMPLATE,
                                                               "stack_artifact": STACK.model_dump(mode="json")})
    assert submitted.status_code == 201
    assert http.get(f"/v1/control/native/candidates?use_case_ref={UC}").json()[0]["stack_artifact"] == \
        STACK.model_dump(mode="json")
    assert [item["digest"] for item in http.get(f"/v1/control/native/settings-changes?use_case_ref={UC}").json()] \
        == [artifact["digest"]]
    check = http.post("/v1/control/native/checks", json={"use_case_ref": UC, "settings_artifact_digest":
                                                         artifact["digest"], "stack_artifact": STACK.model_dump(mode="json")})
    rows = {row["name"]: row["outcome"] for row in check.json()["rows"]}
    assert check.json()["passed"] and rows["cedar-diff"] == "UNKNOWN"
    approval = http.post("/v1/control/native/approvals", json={
        "use_case_ref": UC, "settings_artifact_digest": artifact["digest"], "reason": "first",
        "stack_artifact": STACK.model_dump(mode="json")})
    assert approval.status_code == 201 and approval.json()["approved_by_ref"] == "actor:controller"
    assert approval.json()["approved_by_name"] == "controller"  # development: the subject is the shown name
    assert http.get(f"/v1/control/native/audit/verify?scope_ref={UC}").json()["outcome"] == "PASS"
    actions["actions"] = frozenset({"control:read"})
    assert http.post("/v1/control/native/approvals", json={
        "use_case_ref": UC, "settings_artifact_digest": artifact["digest"], "reason": "x",
        "stack_artifact": STACK.model_dump(mode="json")}).status_code == 403


def test_the_approval_saves_builds_proposal_as_the_use_cases_control_set_and_refuses_a_loosening_one(monkeypatch):
    monkeypatch.setenv("AIGP_GATEWAY_ARN", ARN)
    state, saved = make_state(hub={RETENTION_DAYS: 30}), []
    app = FastAPI()
    app.include_router(native_router(state, None, control_store=SimpleNamespace(
        save=lambda principal, request: saved.append(request))))
    app.dependency_overrides[resolve_principal] = lambda: ConsolePrincipal(PrincipalIdentity(
        principal_type=PrincipalType.HUMAN, subject_key="controller", identity_provider="local",
        security_domain_id="security-domain:reference"), frozenset({"build:read", "build:edit", "control:read",
                                                                    "control:activate"}), frozenset({"*"}))
    http = TestClient(app)

    def approve(proposed):
        artifact = http.post("/v1/build/native/preview", json={
            "use_case_ref": UC, "needs": NEEDS.model_dump(mode="json"), "stack_artifact": STACK.model_dump(mode="json"),
            "proposed_controls": proposed}).json()["settings_artifact"]
        state.native_candidates.clear()  # one candidate per artifact digest: each case submits its own proposal
        assert http.post("/v1/build/native/candidates", json={
            "settings_artifact": artifact, "stack_template": TEMPLATE, "stack_artifact": STACK.model_dump(mode="json"),
            "proposed_controls": proposed}).status_code == 201
        return http.post("/v1/control/native/approvals", json={"use_case_ref": UC, "settings_artifact_digest":
                                                               artifact["digest"], "reason": "r",
                                                               "stack_artifact": STACK.model_dump(mode="json")})

    looser = approve({RETENTION_DAYS: 10})
    assert looser.status_code == 409 and looser.json()["detail"]["code"] == "CONTROL_SET_LOOSENS" and saved == []
    assert approve({RETENTION_DAYS: 90}).status_code == 201
    (request,) = saved
    assert (request.level.value, request.scope_ref, request.controls) == ("use-case", UC, {RETENTION_DAYS: 90})


def test_the_approver_name_comes_from_the_verified_claims_in_hosted_mode(monkeypatch):
    from starlette.requests import Request

    from aigp_console_api.native_routes import _actor_name

    monkeypatch.setenv("AIGP_CONSOLE_AUTH_MODE", "oidc")
    principal = ConsolePrincipal(PrincipalIdentity(principal_type=PrincipalType.HUMAN, subject_key="hash123"),
                                 frozenset(), frozenset())
    claims = lambda value: Request({"type": "http", "aws.event": {"requestContext": {"authorizer": {"jwt": {  # noqa: E731
        "claims": value}}}}})
    assert _actor_name(principal, claims({"username": "ana@example.com", "sub": "hash123"})) == "ana@example.com"
    assert _actor_name(principal, claims({"sub": "hash123"})) is None  # no name claim: no name, never the hash


def test_a_spoke_edit_re_renders_the_use_case_capped_and_restoring_the_cap_restores_builds_needs(monkeypatch):
    """Spoke edit: a new candidate (same stack) capped at the spoke's RPM and tools; restoring returns Build's."""
    from aigp_console_api.native_contracts import NativeCandidate

    monkeypatch.setenv("AIGP_GATEWAY_ARN", ARN)
    state = make_state(hub={"rate.rpm": 120, "rate.tpm": 200000})
    build = native_settings.preview(state, UC, NEEDS, STACK, ENV).settings_artifact
    state.native_candidates[build.digest] = NativeCandidate(settings_artifact=build, stack_artifact=STACK,
                                                            stack_template=TEMPLATE, submitted_by_ref="actor:b",
                                                            submitted_at=audit_chain.utc_now())
    state.control_sets["spoke:team-a@1"] = control_set("spoke:team-a", {"rate.rpm": 2, "tools.allowed": []})
    low = native_settings.rerender(state, UC, "actor:c")
    rates = {spec.name: spec.entries[0].limit for spec in low.settings_artifact.rate_limits}
    assert (low.rendered_from, low.stack_template, rates[native_settings.RATE_IDS["rpm"]]) == (
        build.digest, TEMPLATE, 2)
    assert not [p for p in low.settings_artifact.cedar_policies if p.name.endswith("_permit")]  # no tool: deny all
    state.control_sets["spoke:team-a@2"] = control_set("spoke:team-a", {"rate.rpm": 60}, version=2)
    assert native_settings.rerender(state, UC, "actor:c").settings_artifact.digest == build.digest
    assert native_settings.rerender(state, UC, "actor:c") is None  # nothing changed since


def test_a_spoke_save_applies_directly_the_save_is_the_approval_and_a_failing_run_is_reported(monkeypatch):
    """propagate: re-rendered, checked, approved by the saving Controller and run as the executor; no second approval."""
    from aigp_console_api.native_contracts import NativeCandidate

    monkeypatch.setenv("AIGP_GATEWAY_ARN", ARN)
    state = make_state()
    build = native_settings.preview(state, UC, NEEDS, STACK, ENV).settings_artifact
    state.native_candidates[build.digest] = NativeCandidate(settings_artifact=build, stack_artifact=STACK,
                                                            stack_template=TEMPLATE, submitted_by_ref="actor:b",
                                                            submitted_at=audit_chain.utc_now())
    state.control_sets["spoke:team-a@1"] = control_set("spoke:team-a", {"rate.rpm": 2})
    runs = []

    def run(ref, digest, actor):
        runs.append((ref, digest, actor))
        return SimpleNamespace(outcome="pending", reasons=())
    applied = native_settings.propagate(state, UC, "actor:c", "control set spoke:team-a v1: 2 RPM", run, "c@example.com")
    [approval] = state.native_approvals.values()
    assert (applied["outcome"], approval.approved_by_ref, approval.approved_by_name, approval.settings_artifact_digest) == (
        "pending", "actor:c", "c@example.com", applied["settings_artifact_digest"])
    assert runs == [(UC, applied["settings_artifact_digest"], "actor:c")]
    assert native_settings.propagate(state, UC, "actor:c", "again", run)["outcome"] == "unchanged"

    def down(ref, digest, actor):
        raise RuntimeError("AccessDenied")
    state.control_sets["spoke:team-a@2"] = control_set("spoke:team-a", {"rate.rpm": 1}, version=2)
    failed = native_settings.propagate(state, UC, "actor:c", "1 RPM", down)
    assert (failed["outcome"], failed["reason"]) == ("not applied", "RuntimeError: AccessDenied")


def test_after_an_effective_run_a1_then_a2_deploy_one_at_a_time_and_read_back_complete():
    """publish: one step per call; A1 waits for the settings deployment, A2 for A1, A3 (the request limits) for A2;
    all read back COMPLETE."""
    state, artifact, _ = approved_state()
    artifact = artifact.model_copy(update={"agent_flags": {"answer_citations": True}})
    artifact = native_settings.with_digest(artifact)
    state.settings_changes[artifact.digest] = artifact
    native_settings.approve(state, artifact, STACK, native_settings.check(state, artifact, STACK, None, TEMPLATE),
                            actor="actor:c", reason="flags")
    deployments, profiles = {}, []

    def start(**request):
        profiles.append(request["ConfigurationProfileId"])
        deployments[len(deployments) + 7] = "DEPLOYING"
        return {"DeploymentNumber": len(deployments) + 6}
    appconfig = SimpleNamespace(create_hosted_configuration_version=lambda **_: {"VersionNumber": 3},
                                start_deployment=start,
                                get_deployment=lambda DeploymentNumber, **_: {"State": deployments[DeploymentNumber]})
    quick = settings_extension.Applier(client=FakeAgentCore(), engine_id="aigpengine-0123456789",
                                       gateway_id="aigp-demo-gw-0123456789", region="us-west-2", wait=False)
    sts = SimpleNamespace(get_caller_identity=lambda: {"Account": ACCOUNT})
    settings_runner.run(state, artifact, appconfig=appconfig, sts=sts, config=CONFIG, actor="actor:x", applier=quick)
    step = lambda: settings_runner.publish(state, UC, appconfig=appconfig, config=CONFIG, actor="actor:x")  # noqa: E731
    assert step()["effective"] is None and len(profiles) == 1  # the settings deployment is still running
    deployments[7] = "COMPLETE"
    assert (step()["effective"], profiles[-1]) == ("DEPLOYING", CONFIG["effective_profile_id"])
    assert step()["flags"] is None and len(profiles) == 2  # A2 waits for A1
    deployments[8] = "COMPLETE"
    assert step()["flags"] == "DEPLOYING" and profiles[-1] == CONFIG["flags_profile_id"]
    deployments[9] = "COMPLETE"
    assert step()["limits"] == "DEPLOYING" and profiles[-1] == CONFIG["limits_profile_id"]  # A3 after A2
    deployments[10] = "COMPLETE"
    assert step() | {"settings_artifact_digest": None} == {
        "use_case_ref": UC, "settings_artifact_digest": None, "settings": "COMPLETE", "effective": "COMPLETE",
        "flags": "COMPLETE", "limits": "COMPLETE", "complete": True}


def test_an_artifact_that_permits_nothing_passes_compliance_and_the_extension_runs_on_the_settings_profile_only():
    """A spoke that allows no tool renders no permit: it can exceed no control (live, W5c: 'none is not in []').
    The PRE_START extension is tied to the settings profile, so A1 and A2 deploy past it."""
    import yaml

    state = make_state()
    state.control_sets["spoke:team-a@1"] = control_set("spoke:team-a", {"tools.allowed": []})
    artifact = native_settings.render_use_case(UC, "client1", NEEDS, native_settings.controls_in_effect(
        state, state.use_cases["simple-rag"]), ARN)
    rows = {row.name: row for row in native_settings.check(state, artifact, STACK, None, TEMPLATE).rows}
    assert rows["compliance"].outcome == "PASS" and "permits no action" in rows["compliance"].detail
    loader = type("L", (yaml.SafeLoader,), {})
    loader.add_multi_constructor("!", lambda loader, suffix, node: None)
    template = Path(__file__).parents[2] / "infra/templates/shared-services.yaml"
    association = yaml.load(template.read_text(), loader)["Resources"]["SettingsExtensionAssociation"]
    assert association is not None and "configurationprofile/${ProfileId}" in template.read_text()


def test_the_newest_settings_change_is_the_newest_approved_one_not_the_store_key_order(monkeypatch):
    """Live (W5c): restoring a spoke's tools re-approved an earlier digest; Enforce showed another one as newest."""
    from aigp_console_api.native_contracts import NativeCandidate

    monkeypatch.setenv("AIGP_GATEWAY_ARN", ARN)
    state = make_state()
    first = native_settings.preview(state, UC, NEEDS, STACK, ENV).settings_artifact
    state.native_candidates[first.digest] = NativeCandidate(settings_artifact=first, stack_artifact=STACK,
                                                            stack_template=TEMPLATE, submitted_by_ref="actor:b",
                                                            submitted_at=audit_chain.utc_now())
    state.settings_changes[first.digest] = first
    state.control_sets["spoke:team-a@1"] = control_set("spoke:team-a", {"tools.allowed": []})
    run = lambda ref, digest, actor: SimpleNamespace(outcome="pending", reasons=())  # noqa: E731
    none = native_settings.propagate(state, UC, "actor:c", "no tool", run)["settings_artifact_digest"]
    state.control_sets["spoke:team-a@2"] = control_set("spoke:team-a", {"tools.allowed": ["kb___search"]}, version=2)
    assert native_settings.propagate(state, UC, "actor:c", "restore", run)["settings_artifact_digest"] == first.digest
    app = FastAPI()
    app.include_router(native_router(state, None))
    app.dependency_overrides[resolve_principal] = lambda: ConsolePrincipal(PrincipalIdentity(
        principal_type=PrincipalType.HUMAN, subject_key="controller", identity_provider="local",
        security_domain_id="security-domain:reference"), frozenset({"control:read"}), frozenset({"*"}))
    listed = TestClient(app).get(f"/v1/control/native/settings-changes?use_case_ref={UC}").json()
    assert [item["digest"] for item in listed] == [first.digest, none]
    # The Executor reads them too (live, 29 Dec: a 403 hid the approved artifact on a reloaded Onboarding page).
    app.dependency_overrides[resolve_principal] = lambda: ConsolePrincipal(PrincipalIdentity(
        principal_type=PrincipalType.HUMAN, subject_key="executor", identity_provider="local",
        security_domain_id="security-domain:reference"), frozenset({"execute:read"}), frozenset({"*"}))
    listed = TestClient(app).get(f"/v1/control/native/settings-changes?use_case_ref={UC}").json()
    assert [item["digest"] for item in listed] == [first.digest, none]


def test_approving_the_same_settings_and_template_again_returns_the_existing_approval():
    """Live W5c: a second approval of unchanged digests bumped the version (v10, v11 for the same artifacts)."""
    state, artifact, first = approved_state()
    again = native_settings.approve(state, artifact, STACK, native_settings.check(state, artifact, STACK, None, TEMPLATE),
                                    actor="actor:c", reason="again")
    assert again == first and len(state.native_approvals) == 1


def _build_client(monkeypatch):
    monkeypatch.setenv("AIGP_GATEWAY_ARN", ARN)
    state = make_state()
    app = FastAPI()
    app.include_router(native_router(state, None))
    app.dependency_overrides[resolve_principal] = lambda: ConsolePrincipal(PrincipalIdentity(
        principal_type=PrincipalType.HUMAN, subject_key="builder", identity_provider="local",
        security_domain_id="security-domain:reference"), frozenset({"build:read", "build:edit", "control:read"}),
        frozenset({"*"}))
    return state, TestClient(app)


def test_submit_is_refused_while_a_control_check_is_missing(monkeypatch):
    """A35: Build runs Control's candidate check; a missing row (no registry record) refuses Submit, saves nothing."""
    state, http = _build_client(monkeypatch)
    template = TEMPLATE.split("  Record:\n")[0]
    stack = STACK.model_copy(update={"template_digest": "sha256:" + hashlib.sha256(template.encode()).hexdigest()})
    preview = http.post("/v1/build/native/preview", json={"use_case_ref": UC, "needs": NEEDS.model_dump(mode="json"),
                                                         "stack_artifact": stack.model_dump(mode="json"),
                                                         "stack_template": template}).json()
    rows = {row["name"]: row["outcome"] for row in preview["check"]["rows"]}
    assert rows["registry-record-design"] == "FAIL" and not preview["check"]["passed"]
    assert {item["rule"]: item["status"] for item in preview["record_design"]} == {"Registry record": "missing"}
    refused = http.post("/v1/build/native/candidates", json={"settings_artifact": preview["settings_artifact"],
                                                             "stack_template": template,
                                                             "stack_artifact": stack.model_dump(mode="json")})
    assert refused.status_code == 409 and refused.json()["detail"]["code"] == "CHECK_MISSING"
    assert not state.native_candidates and not state.native_evidence


def test_the_submit_evidence_is_immutable_and_bound_to_both_digests(monkeypatch):
    """A35: one evidence record at Submit: the check rows and the agent notes, bound to both digests, never changed."""
    from pydantic import ValidationError

    from aigp_console_api.native_contracts import NativeBuildEvidence

    state, http = _build_client(monkeypatch)
    preview = http.post("/v1/build/native/preview", json={"use_case_ref": UC, "needs": NEEDS.model_dump(mode="json"),
                                                         "stack_artifact": STACK.model_dump(mode="json"),
                                                         "stack_template": TEMPLATE}).json()
    assert preview["check"]["passed"] and all(item["status"] == "met" for item in preview["record_design"])
    artifact = preview["settings_artifact"]
    assert http.post("/v1/build/native/candidates", json={
        "settings_artifact": artifact, "stack_template": TEMPLATE, "stack_artifact": STACK.model_dump(mode="json"),
        "agent_notes": [{"row": "cedar-diff", "note": "Live policies were not read."}]}).status_code == 201
    read = http.get(f"/v1/control/native/evidence/{UC}", params={"digest": artifact["digest"]})
    assert read.status_code == 200
    evidence = NativeBuildEvidence.model_validate(read.json())
    assert (evidence.settings_artifact_digest, evidence.stack_template_digest) == (artifact["digest"],
                                                                                 STACK.template_digest)
    assert [row.name for row in evidence.rows] == [row["name"] for row in preview["check"]["rows"]]
    assert evidence.agent_notes[0].row == "cedar-diff"
    with pytest.raises(ValidationError):
        evidence.stack_template_digest = "sha256:" + "0" * 64  # frozen
    with pytest.raises(ValidationError, match="digest does not match"):
        NativeBuildEvidence.model_validate({**read.json(), "stack_template_digest": "sha256:" + "0" * 64})
    assert http.get("/v1/control/native/evidence/use-case:other", params={"digest": artifact["digest"]}).status_code == 404


def test_a_build_carries_its_own_kit_commit_into_the_candidate_and_the_evidence_digest(monkeypatch):
    """Item 20: the build (not the use-case record) names its kit and runtime target; the evidence digest binds them."""
    from aigp_console_api.native_contracts import NativeBuildEvidence

    state, http = _build_client(monkeypatch)
    preview = http.post("/v1/build/native/preview", json={"use_case_ref": UC, "needs": NEEDS.model_dump(mode="json"),
                                                         "stack_artifact": STACK.model_dump(mode="json"),
                                                         "stack_template": TEMPLATE}).json()
    artifact, commit = preview["settings_artifact"], "b" * 40
    kit = {"repository": "https://example.com/orders.git", "commit": commit, "path": "kit", "local_path": None}
    body = {"settings_artifact": artifact, "stack_template": TEMPLATE, "stack_artifact": STACK.model_dump(mode="json"),
            "kit": kit, "runtime_target": "kit:orders/main.py"}
    created = http.post("/v1/build/native/candidates", json=body)
    assert created.status_code == 201 and created.json()["kit"]["commit"] == commit
    assert state.native_candidates[artifact["digest"]].runtime_target == "kit:orders/main.py"
    evidence = state.native_evidence[artifact["digest"]]
    assert evidence.kit.commit == commit
    other = {**evidence.model_dump(mode="json"), "kit": {**kit, "commit": "c" * 40}}
    assert NativeBuildEvidence.digest_of(other) != evidence.digest  # another commit is another evidence digest
    # The same settings digest cannot be resubmitted from another commit.
    assert http.post("/v1/build/native/candidates", json={**body, "kit": other["kit"]}).status_code == 409


def test_universal_policies_render_the_hub_values_without_a_use_case(monkeypatch):
    """Item 14: Universal controls > Policies lists the templates every use case gets, with the hub values."""
    monkeypatch.setenv("AIGP_GATEWAY_ARN", ARN)
    state = make_state(hub={"max_tokens": 512, "guardrails.enabled": True, "guardrails.prompt_attack.threshold": 0.4})
    app = FastAPI()
    app.include_router(native_router(state, None))
    app.dependency_overrides[resolve_principal] = lambda: ConsolePrincipal(PrincipalIdentity(
        principal_type=PrincipalType.HUMAN, subject_key="controller", identity_provider="local",
        security_domain_id="security-domain:reference"), frozenset({"control:read"}), frozenset({"*"}))
    reply = TestClient(app).get("/v1/control/native/universal-policies")
    rows = {item["key"]: item for item in reply.json()}
    assert list(rows) == ["permit", "max_tokens", "guard_in_promptattack", "guard_in_contentfilter", "default_deny"]
    assert "context.input.max_tokens > 512" in rows["max_tokens"]["definition"] and ARN in rows["permit"]["definition"]
    assert 'decimal("0.4")' in rows["guard_in_promptattack"]["definition"] and rows["guard_in_promptattack"]["applied"]
    assert not rows["guard_in_contentfilter"]["applied"] and rows["default_deny"]["definition"] is None
    monkeypatch.delenv("AIGP_GATEWAY_ARN")
    assert TestClient(app).get("/v1/control/native/universal-policies").status_code == 503
