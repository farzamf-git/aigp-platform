"""Lane P6: native Execute (forbids, resume, rollback, Onboarding), Check it's live, the size interceptor and the
automatic-pause violation read. Fakes only; no AWS."""
import base64
import json
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace

import pytest
from fastapi import FastAPI, HTTPException
from fastapi.testclient import TestClient

from aigp.shared.identity import PrincipalIdentity, PrincipalType
from aigp_console_api import native_execute_routes as native_routes
from aigp_console_api.auth import ConsolePrincipal, resolve_principal
from aigp_console_api.native_contracts import (
    CedarPolicySpec,
    DeployStep,
    ForbidAction,
    GatewayTargetSpec,
    NativeApproval,
    NativeLiveCheckKind,
    NativeRollbackRequest,
    PauseForbidRequest,
    PauseForbidStatus,
    RateLimitEntry,
    RateLimitSpec,
    SettingsChangeArtifact,
    SettingsSaveResult,
    UseCaseStackArtifactRef,
)
from aigp_console_api.native_execute import HashChainAudit, NativeExecute, forbid_name
from aigp_console_api.native_live_check import control_rows, native_rows
from aigp_console_api.native_wiring import binding_from
from aigp_console_api.onboarding_contracts import LiveCheckOutcome
from aigp_console_api.providers.aws import size_interceptor
from aigp_console_api.providers.aws.automatic_pause_trigger import CloudWatchViolations
from aigp_console_api.providers.aws.native_agentcore import (
    client_peak_requests_per_minute,
    rate_limit_entries,
    span_decisions,
)
from aigp_console_api.spokes import CONTENT_FILTER_STRENGTH, PROMPT_ATTACK_STRENGTH, RETENTION_DAYS
from apps.console.api.tests.aws_shapes import shaped

NOW = datetime(2026, 12, 22, tzinfo=UTC)
UC = "use-case:simple-rag"
ARN = "arn:aws:bedrock-agentcore:us-west-2:" + "1" * 12 + ":gateway/aigp-demo-gw-abc"  # no account literal
D = ["sha256:" + c * 64 for c in "0123456789"]
LIMIT = RateLimitSpec(name="aigp-rpm", dimension_keys=("$.context.jwt.client_id",), entries=(
    RateLimitEntry(values=("client-1",), metric="requests", limit=60, period_seconds=60),
    RateLimitEntry(values=("*",), metric="requests", limit=0, period_seconds=60)))
POLICY = CedarPolicySpec(name="aigp_uc_permit", definition="permit (principal, action, resource);")


def version(number: int, settings_digest: str):
    stack = UseCaseStackArtifactRef(use_case_ref=UC, stack_name="aigp-demo-uc-simple-rag", template_ref="s3:t",
                                    template_digest=D[number])
    approval = NativeApproval(use_case_ref=UC, version=number, settings_artifact_digest=settings_digest,
                              stack_artifact=stack, approved_by_ref="controller:a", approved_at=NOW, audit_ref="a:1")
    settings = SettingsChangeArtifact(use_case_ref=UC, digest=settings_digest, rate_limits=(LIMIT,),
                                      cedar_policies=(POLICY,),
                                      gateway_target=GatewayTargetSpec(name="simple-rag", target_ref="t:1"))
    return approval, settings


APPROVED = [version(1, D[8]), version(2, D[9])]


@shaped("bedrock-agentcore-control")
class FakePolicies:
    def __init__(self, status="CREATING"):
        self.items, self.status, self.calls = {}, status, []

    def list_policies(self, **kwargs):
        return {"policies": [{"name": name, "policyId": item["policyId"]} for name, item in self.items.items()]}

    def create_policy(self, **kwargs):
        self.calls.append(("create", kwargs))
        self.items[kwargs["name"]] = {"policyId": "aigppolicy" + kwargs["name"][-6:], "status": self.status, **kwargs}
        return self.items[kwargs["name"]]

    def get_policy(self, **kwargs):
        return next(item for item in self.items.values() if item["policyId"] == kwargs["policyId"])

    def delete_policy(self, **kwargs):
        self.calls.append(("delete", kwargs))
        self.items = {k: v for k, v in self.items.items() if v["policyId"] != kwargs["policyId"]}


def service(policies=None, runner=None, deploy_steps=lambda _digest: ()):
    approvals = lambda ref: APPROVED if ref == UC else ()  # noqa: E731
    return NativeExecute(policies or FakePolicies(), binding=binding_from(approvals, lambda: ARN, lambda: "aigp_demo_engine-1a2b3c"),
                         audit=HashChainAudit(lambda: NOW), approvals=approvals, runner=runner, clock=lambda: NOW,
                         deploy_steps=deploy_steps)


def test_a_forbid_is_pending_until_active_then_paused_and_each_write_is_audited():
    policies = FakePolicies()
    execute = service(policies)
    request = PauseForbidRequest(use_case_ref=UC, action=ForbidAction.DISABLE_TOOL, tool_name="search", reason="x")
    pending = execute.forbid(request, "actor:executor")
    assert pending.state is PauseForbidStatus.PENDING and pending.audit_digest
    created = policies.calls[0][1]
    statement = created["definition"]["cedar"]["statement"]
    assert created["validationMode"] == "IGNORE_ALL_FINDINGS" and statement.startswith("forbid")
    assert 'AgentCore::Action::"simple-rag___search"' in statement and '"client-1"' in statement
    assert '"*"' not in statement  # the default entry names no client
    policies.items[created["name"]]["status"] = "ACTIVE"
    assert execute.state(UC, ForbidAction.DISABLE_TOOL, "search").state is PauseForbidStatus.PAUSED
    execute.forbid(request, "actor:executor")  # idempotent on the name
    assert [call[0] for call in policies.calls] == ["create"]
    resumed = execute.resume(request, "actor:controller")
    assert resumed.state is PauseForbidStatus.RUNNING and len(execute.audit.records) == 3
    assert execute.audit.records[1].previous_digest == execute.audit.records[0].record_digest


def test_an_unreadable_forbid_is_unknown_and_only_the_trigger_writes_an_automatic_pause():
    @shaped("bedrock-agentcore-control")
    class Broken(FakePolicies):
        def list_policies(self, **kwargs):
            raise RuntimeError("AccessDeniedException: no")
    assert service(Broken()).state(UC).state is PauseForbidStatus.UNKNOWN
    with pytest.raises(HTTPException) as refused:
        service().forbid(PauseForbidRequest(use_case_ref=UC, action=ForbidAction.AUTOMATIC_PAUSE, reason="x"), "a")
    assert refused.value.status_code == 403
    pause, drain = (forbid_name(UC, action) for action in (ForbidAction.PAUSE, ForbidAction.DRAIN))
    assert pause != drain and len(pause) <= 48


def test_rollback_runs_the_earlier_approved_settings_artifact_and_the_plan_prints_both_artifacts():
    ran = []

    def runner(ref, digest, actor):
        ran.append(digest)
        return SettingsSaveResult(use_case_ref=ref, settings_artifact_digest=digest, outcome="effective",
                                  audit_digest=D[0], observed_at=NOW)
    execute = service(runner=runner)
    execute.rollback(NativeRollbackRequest(use_case_ref=UC, from_version=2, to_version=1, reason="bad"), "a")
    assert ran == [D[8]]
    with pytest.raises(HTTPException):
        execute.rollback(NativeRollbackRequest(use_case_ref=UC, from_version=3, to_version=2, reason="x"), "a")
    plan = execute.plan(UC, 1)
    text = " ".join(item.command for item in plan.commands)
    assert text.startswith(f"POST /v1/execute/native/deploys/{UC}/change-set")  # the Console deploys it
    assert f'"settings_artifact_digest": "{D[8]}"' in text and f"POST /v1/execute/native/ask/{UC}" in text
    assert "cognito-idp" not in text  # Build > New use case prints the Cognito command, before the render
    assert [item.step for item in plan.commands] == [1, 2, 3, 4]


def test_the_plan_prints_the_candidates_own_deploy_steps_with_the_approval_filled_in():
    steps = (DeployStep(description="deploy", command="aws cloudformation deploy --stack-name {{stack_name}} "
                                                     "--tags {{approved_tags}}"),
             DeployStep(description="ask", command="./ask.sh {{use_case_ref}}", phase="verify"),
             DeployStep(description="load", command="./load.sh {{use_case_ref}} {{template_digest}}"))
    plan = service(deploy_steps=lambda digest: steps if digest == D[8] else ()).plan(UC, 1)
    stack = APPROVED[0][0].stack_artifact
    commands = [item.command for item in plan.commands]
    assert commands[:2] == [
        f"aws cloudformation deploy --stack-name {stack.stack_name} --tags aigp:use-case-ref={UC} "
        f"aigp:approved-digest={D[1]}", f"./load.sh {UC} {D[1]}"]
    assert commands[2].startswith("POST /v1/execute/native/settings-runs") and commands[3] == f"./ask.sh {UC}"
    with pytest.raises(ValueError, match="Unknown deploy-step placeholders"):
        DeployStep(description="x", command="echo {{secret}}")


class FakeReads:
    def __init__(self, **override):
        self.data = {"stack": {"Tags": [{"Key": "aigp:approved-digest", "Value": D[2]}], "Outputs": [
            {"OutputKey": "AgentRuntimeId", "OutputValue": "rt-1"}, {"OutputKey": "AgentRuntimeVersion",
                                                                      "OutputValue": "3"}]},
            "gateway": {"authorizerType": "CUSTOM_JWT", "policyEngineConfiguration": {"arn": "e", "mode": "ENFORCE"},
                        "interceptorConfigurations": [{"interceptor": {"lambda": {"arn": "arn:size:live"}},
                                                       "interceptionPoints": ["REQUEST"]}]},
            "policies": {POLICY.name: {"status": "ACTIVE", "enforcementMode": "ACTIVE",
                                       "statement": POLICY.definition}},
            "rate_limits": {LIMIT.name: {"dimension_keys": list(LIMIT.dimension_keys),
                                         "entries": [item.model_dump(mode="json") for item in LIMIT.entries]}},
            "targets": {"simple-rag": {"status": "READY"}}, "runtime": "3", "telemetry": (1, 1),
            "registry": {"name": "simple-rag-agent", "status": "DRAFT", "registryArn": "arn:r"}, **override}

    def stack(self, name): return self.data["stack"]
    def gateway(self): return self.data["gateway"]
    def policies(self): return self.data["policies"]
    def rate_limits(self): return self.data["rate_limits"]
    def targets(self): return self.data["targets"]
    def telemetry(self, stack, runtime_id, since): return self.data["telemetry"]
    def registry_record(self, stack): return self.data["registry"]

    def runtime_live_version(self, runtime_id):
        if isinstance(self.data["runtime"], Exception):
            raise self.data["runtime"]
        return self.data["runtime"]


def outcomes(reads):
    approval, settings = APPROVED[1]
    return {row.kind: row.outcome for row in native_rows(approval, settings, reads, NOW)}


def test_check_its_live_passes_on_the_approved_state_and_fails_or_is_unknown_otherwise():
    assert set(outcomes(FakeReads()).values()) == {LiveCheckOutcome.PASS}
    drifted = FakeReads(policies={POLICY.name: {"status": "ACTIVE", "statement": POLICY.definition + " "}},
                        gateway={"authorizerType": "CUSTOM_JWT", "policyEngineConfiguration": {"mode": "LOG_ONLY"}},
                        targets={"simple-rag": {"status": "FAILED"}}, runtime=RuntimeError("throttled"))
    found = outcomes(drifted)
    assert found[NativeLiveCheckKind.POLICIES_ACTIVE_AND_EQUAL] is LiveCheckOutcome.FAIL
    assert found[NativeLiveCheckKind.GATEWAY_ENFORCED] is LiveCheckOutcome.FAIL
    assert found[NativeLiveCheckKind.TARGET_READY] is LiveCheckOutcome.FAIL
    assert found[NativeLiveCheckKind.RUNTIME_ON_APPROVED_VERSION] is LiveCheckOutcome.UNKNOWN
    assert outcomes(FakeReads(telemetry=(1, 0)))[NativeLiveCheckKind.TELEMETRY_SEEN] is LiveCheckOutcome.UNKNOWN
    merged = FakeReads(rate_limits={"aigp-client-requests": {"dimension_keys": list(LIMIT.dimension_keys), "entries": [
        *[item.model_dump(mode="json") for item in LIMIT.entries],
        {"values": ["*"], "metric": "requests", "limit": 0, "period_seconds": 60}]}})
    assert outcomes(merged)[NativeLiveCheckKind.RATE_LIMITS_EQUAL] is LiveCheckOutcome.PASS  # merged, beside others
    assert outcomes(FakeReads(registry=None))[NativeLiveCheckKind.REGISTRY_RECORD] is LiveCheckOutcome.FAIL
    no_interceptor = FakeReads(gateway={"authorizerType": "CUSTOM_JWT",
                                        "policyEngineConfiguration": {"arn": "e", "mode": "ENFORCE"}})
    assert outcomes(no_interceptor)[NativeLiveCheckKind.GATEWAY_ENFORCED] is LiveCheckOutcome.FAIL
    rejected = FakeReads(registry={"name": "r", "status": "REJECTED"})
    assert outcomes(rejected)[NativeLiveCheckKind.REGISTRY_RECORD] is LiveCheckOutcome.FAIL
    wrong = FakeReads(stack={"Tags": [{"Key": "aigp:approved-digest", "Value": D[5]}]})
    assert outcomes(wrong)[NativeLiveCheckKind.STACK_DIGEST_MATCH] is LiveCheckOutcome.FAIL


def test_live_rate_limit_entries_normalise_to_the_contract_shape():
    live = {"dimensionKeys": ["$.context.jwt.client_id"], "entries": [
        {"dimensions": {"$.context.jwt.client_id": "client-1"}, "requests": [{"rate": 60.0, "period": "MINUTE"}]}]}
    assert rate_limit_entries(live) == [LIMIT.entries[0].model_dump(mode="json")]


def event(size: int, client="client-1"):
    claims = base64.urlsafe_b64encode(json.dumps({"client_id": client}).encode()).decode().rstrip("=")
    body = {"jsonrpc": "2.0", "id": 7, "method": "tools/call", "params": {"arguments": {"q": "x" * size}}}
    return {"interceptorInputVersion": "1.0", "mcp": {
        "rawGatewayRequest": {"body": json.dumps(body)},
        "gatewayRequest": {"headers": {"Authorization": f"Bearer h.{claims}.s"}, "body": body}}}


def test_the_size_interceptor_refuses_over_the_cap_and_fails_closed():
    environ = {"AIGP_REQUEST_SIZE_CAPS": json.dumps({"client-1": 500, "*": 100})}
    passed = size_interceptor.handler(event(10), None, environ=environ)
    assert passed["mcp"]["transformedGatewayRequest"]["body"]["id"] == 7
    refused = size_interceptor.handler(event(1000), None, environ=environ)["mcp"]["transformedGatewayResponse"]
    assert refused["statusCode"] == 413 and refused["body"]["error"]["message"] == "REQUEST_TOO_LARGE"
    assert refused["body"]["id"] == 7
    other = size_interceptor.handler(event(200, client="client-2"), None, environ=environ)  # the * default cap
    assert other["mcp"]["transformedGatewayResponse"]["body"]["error"]["message"] == "REQUEST_TOO_LARGE"
    for broken in ({}, {"AIGP_REQUEST_SIZE_CAPS": "{}"}):  # no settings, no cap: refuse
        answer = size_interceptor.handler(event(1), None, environ=broken)["mcp"]["transformedGatewayResponse"]
        assert answer["body"]["error"]["message"] == "INTERCEPTOR_FAILED_CLOSED"
    guards = {**environ, "AIGP_GUARD_FUNCTIONS": "aigp-guard-pii"}
    blocked = size_interceptor.handler(event(1), None, environ=guards, invoke=lambda name, e: {"allow": False})
    assert blocked["mcp"]["transformedGatewayResponse"]["body"]["error"]["message"] == "GUARDRAIL_DENIED"
    assert "transformedGatewayRequest" in size_interceptor.handler(
        event(1), None, environ=guards, invoke=lambda name, e: {"allow": True})["mcp"]


def model_event(body: dict, client="client-1"):
    claims = base64.urlsafe_b64encode(json.dumps({"client_id": client}).encode()).decode().rstrip("=")
    return {"interceptorInputVersion": "1.0", "http": {"gatewayRequest": {
        "path": "/inference/model/r%2Fp/invoke", "headers": {"Authorization": f"Bearer h.{claims}.s"},
        "body": base64.b64encode(json.dumps(body).encode()).decode()}}}


def test_the_size_interceptor_measures_a_model_request_against_the_clients_limits_and_fails_closed():
    """The kit's InvokeModel body (system a string, one user turn of text blocks) passes; each measured limit over
    by one refuses 413 naming the field; no limits for the client (no document, no "*") refuses."""
    from aigp_console_api.native_contracts import RequestLimits

    environ = {"AIGP_REQUEST_SIZE_CAPS": json.dumps({"*": 4_000_000})}
    limits = RequestLimits(system_chars=10, history_turns=1, history_turn_chars=5, request_turn_chars=20)
    turn = lambda role, text: {"role": role, "content": [{"type": "text", "text": text}]}  # noqa: E731
    kit = {"anthropic_version": "bedrock-2023-05-31", "max_tokens": 1024, "system": "s" * 10,
           "messages": [turn("user", "q" * 20)]}
    answer = size_interceptor.handler(model_event(kit), None, environ=environ, limits=lambda client, env: limits)
    assert "transformedGatewayRequest" in answer["http"]
    for field, body in (("system_chars", kit | {"system": [{"type": "text", "text": "s" * 11}]}),
                        ("history_turns", kit | {"messages": [turn("user", "a"), turn("assistant", "b"),
                                                              turn("user", "c")]}),
                        ("history_turn_chars", kit | {"messages": [{"role": "user", "content": "a" * 6},
                                                                   turn("user", "c")]}),
                        ("request_turn_chars", kit | {"messages": [turn("user", "q" * 21)]})):
        refused = size_interceptor.handler(model_event(body), None, environ=environ,
                                           limits=lambda client, env: limits)["http"]["transformedGatewayResponse"]
        message = json.loads(base64.b64decode(refused["body"]))["error"]["message"]
        assert (refused["statusCode"], message) == (413, f"MODEL_REQUEST_TOO_LARGE: {field}")

    def none(client, env):
        raise ValueError(f"no request limits for client {client}")
    refused = size_interceptor.handler(model_event(kit), None, environ=environ, limits=none)
    assert json.loads(base64.b64decode(refused["http"]["transformedGatewayResponse"]["body"]))["error"][
        "message"] == "INTERCEPTOR_FAILED_CLOSED"
    # An MCP tool call carries no model request: the limits are not read.
    assert "transformedGatewayRequest" in size_interceptor.handler(event(1), None, environ=environ, limits=none)["mcp"]



def test_the_size_interceptor_uses_the_last_good_limits_past_the_staleness_bound(monkeypatch):
    """Past the bound the last valid copy applies (one warning); never loaded valid still fails closed."""
    from aigp_console_api.native_contracts import RequestLimits, RequestLimitsDocument
    from aigp_console_api.providers.aws.override_reader import OverridesStale

    limits = RequestLimits(system_chars=10, history_turns=1, history_turn_chars=5, request_turn_chars=20)

    class Stale:
        def __init__(self, document):
            self.document, self.invalid = document, False

        def current(self):
            raise OverridesStale("AppConfig document is older than the staleness bound")

    document = RequestLimitsDocument.model_construct(clients={"*": limits})
    monkeypatch.setattr(size_interceptor, "_limits", Stale(document))
    assert size_interceptor.limits_for("client-1", {}) == limits
    monkeypatch.setattr(size_interceptor, "_limits", Stale(None))
    with pytest.raises(OverridesStale):
        size_interceptor.limits_for("client-1", {})


@shaped("cloudwatch")
class FakeCloudWatch:
    def __init__(self, status="Complete"):
        self.status = status

    def list_metrics(self, **kwargs):
        return {"Metrics": [{"MetricName": kwargs["MetricName"], "Dimensions": [
            {"Name": "ToolName", "Value": value}]} for value in ("simple-rag___search", "other___search")]}

    def get_metric_data(self, **kwargs):
        return {"MetricDataResults": [{"Id": query["Id"], "StatusCode": self.status, "Values": [2.0]}
                                      for query in kwargs["MetricDataQueries"]]}


def test_violations_are_the_native_denials_of_the_use_cases_target_and_unknown_stays_none():
    now = NOW
    read = CloudWatchViolations(client=FakeCloudWatch(), target_name=lambda ref: "simple-rag")
    assert read("application:x", now - timedelta(hours=1), now) == 4  # Deny + NoDetermining on its own target only
    assert CloudWatchViolations(client=FakeCloudWatch("PartialData"), target_name=lambda r: "simple-rag")(
        "a", now, now) is None
    assert CloudWatchViolations(client=FakeCloudWatch(), target_name=lambda r: None)("a", now, now) is None
    # No series naming the target: unknown (None), never 0 (live W5c: 0 shown beside real traffic).
    assert CloudWatchViolations(client=FakeCloudWatch(), target_name=lambda r: "no-such-target")("a", now, now) is None


def app_with(actions):
    class Access:
        def authorize_scope(self, principal, action, scope):
            return "decision:1"

    app = FastAPI()
    app.include_router(native_routes.native_execute_router(service(), Access(), state=object(), clock=lambda: NOW))
    identity = PrincipalIdentity(principal_type=PrincipalType.HUMAN, subject_key="actor:x", identity_provider="local",
                                 security_domain_id="security-domain:reference")
    app.dependency_overrides[resolve_principal] = lambda: ConsolePrincipal(identity, frozenset(actions),
                                                                           frozenset({UC}))
    return TestClient(app, raise_server_exceptions=False)


def test_routes_executor_pauses_only_a_controller_resumes():
    body = {"use_case_ref": UC, "action": "pause", "reason": "incident"}
    executor = app_with({"execute:read", "execute:resilience"})
    assert executor.post("/v1/execute/native/forbids", json=body).json()["state"] == "pending"
    assert executor.post("/v1/execute/native/forbids/resume", json=body).status_code == 403
    controller = app_with({"control:activate"})
    assert controller.post("/v1/execute/native/forbids/resume", json=body).status_code == 200
    metrics = executor.get("/v1/execute/native/metrics", params={"use_case_ref": UC}).json()
    assert metrics["status"] == "unavailable" and metrics["deny_decisions"] is None
    # The Controller's Native use cases panel (Candidate reviews) reads with control:read alone; no read is a 403.
    reader = app_with({"control:read"})
    assert reader.get("/v1/execute/native/pause", params={"use_case_ref": UC}).status_code == 200
    assert reader.get("/v1/execute/native/metrics", params={"use_case_ref": UC}).status_code == 200
    assert app_with(set()).get("/v1/execute/native/metrics", params={"use_case_ref": UC}).status_code == 403


def test_execute_agent_hooks_answer_sse_or_json_and_never_block(monkeypatch):
    proposal = native_routes.run_helper_agent  # the one-shot runner behind the hook

    def failing(*args, **kwargs):
        raise HTTPException(502, "model answer invalid")
    monkeypatch.setattr(native_routes, "run_helper_agent", failing)
    client = app_with({"execute:read"})
    body = {"persona": "execute", "scope_ref": UC, "question": "plan?"}
    streamed = client.post("/v1/execute/native/agents/onboarding/deployment_planning", json=body,
                           headers={"Accept": "text/event-stream"})
    assert streamed.status_code == 200 and streamed.text.startswith("event: error")
    assert client.post("/v1/execute/native/agents/onboarding/observability_triage", json=body).status_code == 404
    assert proposal is not failing


def test_the_native_automatic_pause_forbids_over_budget_and_only_control_resumes(monkeypatch):
    """Budget (owner decision 3): over the monthly budget, the trigger writes the automatic-pause Cedar forbid, with no
    override record; an Executor cannot resume it, a Controller deletes the forbid."""
    from decimal import Decimal
    from types import SimpleNamespace

    from aigp_console_api.automatic_pause import AutomaticPauses
    from aigp_console_api.native_execute import UseCaseBinding
    from aigp_console_api.state import ConsoleState

    monkeypatch.setenv("AIGP_CONSOLE_AUTH_MODE", "development")
    state, policies = ConsoleState(), FakePolicies(status="ACTIVE")
    ref = "use-case:alpha"
    state.use_cases["alpha"] = SimpleNamespace(status="approved", environments=("demo",), use_case=SimpleNamespace(
        use_case_ref=ref, application_ref="application:alpha", spoke_ref=None,
        environment_scope_ref=lambda name: f"application-environment:alpha-{name}"))
    native = NativeExecute(policies, binding=lambda _ref: UseCaseBinding(ARN, "aigp_demo_engine-1a2b3c", ("client-1",),
                                                                         "alpha"),
                           audit=HashChainAudit(lambda: NOW), approvals=lambda _ref: (), clock=lambda: NOW)

    def authorize(principal, action, scope):
        principal.require(action)
        return "decision:1"
    pauses = AutomaticPauses(state, SimpleNamespace(clock=None), None, authorize_scope=authorize, native=native)
    monkeypatch.setattr(pauses, "monthly_budget", lambda _ref: Decimal(200))
    monkeypatch.setattr(pauses._levels, "_governing_scope", lambda level, scope: scope)
    outcome = pauses.evaluate(ref, "application:alpha", violations=lambda *_: 0, cost=lambda _ref: Decimal(250))
    assert outcome.status == "paused" and not state.overrides
    [created] = [call[1] for call in policies.calls if call[0] == "create"]
    assert created["name"] == forbid_name(ref, ForbidAction.AUTOMATIC_PAUSE) and '"client-1"' in \
        created["definition"]["cedar"]["statement"]

    def person(*actions):
        identity = PrincipalIdentity(principal_type=PrincipalType.HUMAN, subject_key="actor:x",
                                     identity_provider="local", security_domain_id="security-domain:reference")
        return ConsolePrincipal(identity, frozenset(actions), frozenset({"*"}))
    with pytest.raises(HTTPException) as refused:
        pauses.resume(person("execute:resilience"), ref, cost=lambda _ref: Decimal(0))
    assert refused.value.status_code == 403 and policies.items  # the forbid stays
    pauses.resume(person("control:activate"), ref, cost=lambda _ref: Decimal(0))
    assert [call[0] for call in policies.calls] == ["create", "delete"] and not policies.items


class CostUnknown:
    """live_onboarding.LiveOnboarding's two reused reads: hub Security passes, cost is UNKNOWN (Cost Explorer lag)."""
    target = staticmethod(lambda ref: None)

    def _security(self, *args):
        return SimpleNamespace(outcome=LiveCheckOutcome.PASS, detail="encrypted")

    def _cost(self, ref, now):
        return SimpleNamespace(outcome=LiveCheckOutcome.UNKNOWN, detail="no cost under the tag yet")

    def _list_every_stack(*args):
        raise AssertionError("listing every stack needs cloudformation:ListStacks; read the approved stack by name")

    reader = SimpleNamespace(stacks=_list_every_stack, resources=lambda name: [])


@pytest.mark.parametrize("deployed_hours_ago", [1, 24, 24 * 30])
def test_cost_unknown_is_a_warning_never_a_blocker(deployed_hours_ago):
    from aigp_console_api.native_live_check import check_live

    approval, settings = APPROVED[1]
    stack = {**FakeReads().data["stack"], "LastUpdatedTime": NOW - timedelta(hours=deployed_hours_ago)}
    result = check_live(approval, settings, FakeReads(stack=stack), CostUnknown(), "actor:x", NOW,
                        controls={"budget.monthly_use_case_usd": 200})
    assert (result.live, result.cost_pending) == (True, True)


def test_budget_and_retention_in_effect_rows():
    approval, _settings = APPROVED[1]
    stack = {**FakeReads().data["stack"], "Parameters": [{"ParameterKey": "LogRetentionDays", "ParameterValue": "30"}]}

    def outcomes(controls, reads=None):
        return {row.kind: row.outcome for row in control_rows(approval, controls, reads or FakeReads(stack=stack), NOW)}

    assert set(outcomes({"budget.monthly_use_case_usd": 50, RETENTION_DAYS: 30}).values()) == {LiveCheckOutcome.PASS}
    assert outcomes({RETENTION_DAYS: 90})[NativeLiveCheckKind.RETENTION_IN_EFFECT] is LiveCheckOutcome.FAIL
    assert outcomes({"budget.monthly_use_case_usd": 0})[NativeLiveCheckKind.BUDGET_IN_EFFECT] is LiveCheckOutcome.FAIL
    assert set(outcomes(None).values()) == {LiveCheckOutcome.UNKNOWN}  # unknown is never a pass
    assert outcomes({})[NativeLiveCheckKind.BUDGET_IN_EFFECT] is LiveCheckOutcome.UNKNOWN  # no level sets a budget
    from apps.console.api.tests.support.cost_rows import row, table

    state = SimpleNamespace(usage_cost_daily=table(row(approval.use_case_ref, NOW.date())))
    [budget, _retention] = control_rows(approval, {"budget.monthly_use_case_usd": 50}, None, NOW, state)
    assert "month to date 1.5 USD (estimate, list price)" in budget.detail


def test_only_cost_pending_and_telemetry_awaiting_a_call_are_expected_unknowns():
    from aigp_console_api.native_contracts import NativeLiveCheckKind as K
    from aigp_console_api.native_contracts import NativeLiveCheckRow
    from aigp_console_api.native_live_check import check_live

    approval, settings = APPROVED[1]
    result = check_live(approval, settings, FakeReads(telemetry=(0, 1)), CostUnknown(), "actor:x", NOW)
    assert {row.kind for row in result.rows if row.expected} == {K.COST_MEASURED, K.TELEMETRY_SEEN}
    assert not result.live  # expected is not a pass: telemetry still blocks
    errored = check_live(approval, settings, FakeReads(telemetry=RuntimeError("denied")), CostUnknown(), "actor:x", NOW)
    assert not next(row for row in errored.rows if row.kind == K.TELEMETRY_SEEN).expected
    with pytest.raises(ValueError, match="Only an UNKNOWN cost or telemetry row is expected"):
        NativeLiveCheckRow(kind=K.TARGET_READY, outcome=LiveCheckOutcome.UNKNOWN, detail="d", observed_at=NOW, expected=True)


@shaped("cloudformation")
class FakeCfn:
    def __init__(self):
        self.calls = []

    def describe_stacks(self, StackName):
        if StackName.endswith("-identity"):
            return {"Stacks": [{"Outputs": [{"OutputKey": "Issuer", "OutputValue": "https://issuer"}]}]}
        raise RuntimeError(f"Stack with id {StackName} does not exist")

    def create_change_set(self, **kwargs):
        self.calls.append(kwargs)


def test_deploy_approved_stack_refuses_another_template_and_fills_the_parameters():
    from aigp_console_api.native_contracts import StackParameter
    from aigp_console_api.native_deploy import DeployRefused, StackDeploy

    cfn = FakeCfn()
    deploy = StackDeploy(session=lambda: SimpleNamespace(client=lambda _service: cfn),
                         values=lambda _ref: {"identity_stack": "aigp-demo-identity", "gateway_id": "gw-1"},
                         tags={"aigp:environment": "demo"})
    approval = APPROVED[0][0]
    candidate = SimpleNamespace(stack_template="Resources: {}", stack_parameters=(
        StackParameter(key="GatewayId", value="{{gateway_id}}"), StackParameter(key="Issuer", value="{{identity:Issuer}}")))
    with pytest.raises(DeployRefused, match="not the approved template digest"):
        deploy.create_change_set(approval, candidate)
    assert cfn.calls == []  # nothing was created
    assert deploy.parameters(candidate, UC) == [{"ParameterKey": "GatewayId", "ParameterValue": "gw-1"},
                                                {"ParameterKey": "Issuer", "ParameterValue": "https://issuer"}]
    unknown = SimpleNamespace(stack_parameters=(StackParameter(key="X", value="{{secret}}"),))
    with pytest.raises(DeployRefused, match="secret"):
        deploy.parameters(unknown, UC)


def test_deploy_state_reads_the_stack_progress_while_it_deploys():
    from aigp_console_api.native_deploy import StackDeploy

    approval = APPROVED[0][0]
    name = approval.stack_artifact.stack_name
    cfn = SimpleNamespace(
        describe_stacks=lambda StackName: {"Stacks": [{"StackStatus": "CREATE_IN_PROGRESS"}]},
        describe_change_set=lambda **_: {"Status": "CREATE_COMPLETE", "ExecutionStatus": "EXECUTE_IN_PROGRESS",
                                         "Changes": [{"ResourceChange": {"Action": "Add", "LogicalResourceId": f"R{n}",
                                                                         "ResourceType": "AWS::S3::Bucket"}}
                                                     for n in range(3)]},
        describe_stack_resources=lambda StackName: {"StackResources": [
            {"LogicalResourceId": "R0", "ResourceStatus": "CREATE_COMPLETE"},
            {"LogicalResourceId": "R1", "ResourceStatus": "CREATE_IN_PROGRESS"}]},
        describe_stack_events=lambda StackName: {"StackEvents": [
            {"LogicalResourceId": "R1", "ResourceStatus": "CREATE_IN_PROGRESS", "Timestamp": NOW},
            {"LogicalResourceId": name, "ResourceStatus": "CREATE_IN_PROGRESS", "Timestamp": NOW}]})
    deploy = StackDeploy(session=lambda: SimpleNamespace(client=lambda _service: cfn), values=lambda _ref: {},
                         tags={}, clock=lambda: NOW)
    progress = deploy.state(approval).progress
    assert (progress.resources_total, progress.resources_complete, progress.in_progress) == (3, 1, ("R1",))
    assert (progress.latest_event.logical_id, progress.latest_event.status) == ("R1", "CREATE_IN_PROGRESS")
    cfn.describe_stacks = lambda StackName: {"Stacks": [{"StackStatus": "CREATE_COMPLETE"}]}
    # A finished stack keeps its last events (bounded to 100), so the tiles keep their durations.
    assert [item.logical_id for item in deploy.state(approval).progress.events] == ["R1", name]
    cfn.describe_stacks = lambda StackName: {"Stacks": [{"StackStatus": "REVIEW_IN_PROGRESS"}]}
    assert deploy.state(approval).progress is None  # nothing has run yet: no extra reads


def test_deploy_state_reads_an_executed_change_set_that_cloudformation_dropped_as_complete():
    """Live (29 Dec): after the deploy CloudFormation deleted the executed change set, so a reloaded Onboarding page
    read no execution status and did not resume the settings run and Check it's live."""
    from aigp_console_api.native_deploy import StackDeploy

    approval = APPROVED[0][0]

    def missing(**_):
        raise RuntimeError("ChangeSetNotFound: ChangeSet [x] does not exist")

    tagged = lambda status, digest: lambda StackName: {"Stacks": [  # noqa: E731
        {"StackStatus": status, "Tags": [{"Key": "aigp:approved-digest", "Value": digest}]}]}
    cfn = SimpleNamespace(describe_stacks=tagged("CREATE_COMPLETE", approval.stack_artifact.template_digest),
                          describe_change_set=missing, describe_stack_resources=lambda StackName: {"StackResources": []},
                          describe_stack_events=lambda StackName: {"StackEvents": []})
    deploy = StackDeploy(session=lambda: SimpleNamespace(client=lambda _service: cfn), values=lambda _ref: {},
                         tags={}, clock=lambda: NOW)
    assert deploy.state(approval).execution_status == "EXECUTE_COMPLETE"
    cfn.describe_stacks = tagged("UPDATE_COMPLETE", "sha256:" + "0" * 64)  # an older template: nothing to resume
    assert deploy.state(approval).execution_status is None
    cfn.describe_stacks = tagged("REVIEW_IN_PROGRESS", approval.stack_artifact.template_digest)  # never executed
    assert deploy.state(approval).execution_status is None


def test_custom_functions_name_the_lambda_of_each_service_token():
    from aigp_console_api.native_deploy import custom_functions

    template = """
Resources:
  Fn: {Type: AWS::Lambda::Function}
  Seed: {Type: Custom::Seed, Properties: {ServiceToken: !GetAtt Fn.Arn}}
  Sub: {Type: AWS::CloudFormation::CustomResource,
        Properties: {ServiceToken: !Sub "arn:${AWS::Partition}:lambda:${AWS::Region}:${AWS::AccountId}:function:hook"}}
  Lit: {Type: Custom::X, Properties: {ServiceToken: "arn:aws-cn:lambda:cn-north-1:111122223333:function:lit:live"}}
  Imp: {Type: Custom::Y, Properties: {ServiceToken: !ImportValue shared-hook}}
"""
    assert custom_functions(template, {}) == ("Lit lit", "Sub hook")  # GetAtt waits for the physical ID
    assert custom_functions(template, {"Fn": "uc-orders-Fn-abc"}) == ("Lit lit", "Seed uc-orders-Fn-abc", "Sub hook")
    assert custom_functions(None, {}) == () and custom_functions("Resources: [unclosed", {}) == ()


def test_deploy_raises_retention_and_guardrail_strength_to_the_values_in_effect():
    from aigp_console_api.native_contracts import StackParameter
    from aigp_console_api.native_deploy import StackDeploy

    template = "Parameters: {LogRetentionDays: {Type: Number}, GuardrailPromptAttackStrength: {Type: String}}"
    deploy = StackDeploy(session=lambda: None, values=lambda _ref: {}, tags={}, controls=lambda _ref: {
        RETENTION_DAYS: 45, PROMPT_ATTACK_STRENGTH: "HIGH", CONTENT_FILTER_STRENGTH: "LOW"})
    candidate = SimpleNamespace(stack_parameters=(StackParameter(key="LogRetentionDays", value="30"),
                                                  StackParameter(key="GuardrailPromptAttackStrength", value="MEDIUM")))
    # 45 rounds up to CloudWatch's 60; the content strength is not declared, so it is not passed
    assert deploy._in_effect(template, candidate, UC) == {"LogRetentionDays": "60",
                                                          "GuardrailPromptAttackStrength": "HIGH"}


def _span(span_id, kind="SERVER", parent=None, **attributes):
    """A Gateway span shaped as aws/spans holds it (live read, 24 Dec 2026)."""
    return {"spanId": span_id, "parentSpanId": parent, "kind": kind, "startTimeUnixNano": 1_798_087_770_241_000_000,
            "attributes": attributes}


SPANS = [
    _span("r1", **{"url.path": "/simple-rag/invocations", "aws.agentcore.gateway.throttle.customer.evaluated":
                   ["aigp-rpm:requests:client-1|client-1"]}),
    _span("p1", kind="CLIENT", parent="r1", **{"aws.agentcore.policy.authorization_decision": "ALLOW",
                                               "aws.agentcore.policy.determining_policies": ["permit-1"]}),
    _span("r2", **{"url.path": "/simple-rag/invocations", "aws.agentcore.gateway.throttle.customer.decision":
                   "throttled", "aws.agentcore.gateway.throttle.customer.evaluated":
                   ["aigp-rpm:requests:client-1|client-1"]}),
    _span("r3", **{"tool.name": "other___x"}),
    _span("p3", kind="CLIENT", parent="r3", **{"aws.agentcore.policy.authorization_decision": "DENY"}),
]


def test_metrics_count_one_outcome_per_question_over_the_agent_and_its_model_route_calls():
    """Live 28 Dec 2026: every agent invocation was ALLOW, but its model-route call was refused by policy (403 with no
    AuthorizeAction span: an evaluation error) or by the request interceptor (no decision at all)."""
    def question(trace, route_status=200, route_decision=None):
        agent = {"traceId": trace, **_span(f"{trace}-a", **{"url.path": "/simple-rag/invocations"})}
        allow = {"traceId": trace, **_span(f"{trace}-ap", kind="CLIENT", parent=f"{trace}-a",
                                           **{"aws.agentcore.policy.authorization_decision": "ALLOW",
                                              "aws.agentcore.policy.determining_policies": ["permit-1"]})}
        route = {"traceId": trace, **_span(f"{trace}-r", **{"url.path": "/inference/model/aigp-route-r-1/invoke",
                                                             "http.response.status_code": route_status,
                                                             "aws.agentcore.gateway.policy.mode": "ENFORCE"})}
        decision = [{"traceId": trace, **_span(f"{trace}-rp", kind="CLIENT", parent=f"{trace}-r", **{
            "aws.agentcore.policy.authorization_decision": route_decision})}] if route_decision else []
        return [agent, allow, route, *decision]

    spans = (question("answered", route_decision="ALLOW") + question("policy-error", route_status=403)
             + question("interceptor") + question("other", route_decision="ALLOW")[2:])
    assert span_decisions(spans, "simple-rag") == {"AllowDecisions": 1, "DenyDecisions": 1,
                                                   "NoDeterminingPolicies": 0, "Throttles": 0}


def test_metrics_count_the_targets_spans_and_no_span_at_all_is_unknown():
    assert span_decisions(SPANS, "simple-rag") == {"AllowDecisions": 1, "DenyDecisions": 0,
                                                   "NoDeterminingPolicies": 0, "Throttles": 1}
    assert span_decisions(SPANS, "other")["NoDeterminingPolicies"] == 1
    assert span_decisions(SPANS, "absent") == dict.fromkeys(("AllowDecisions", "DenyDecisions",
                                                             "NoDeterminingPolicies", "Throttles"), 0)
    assert span_decisions([], "simple-rag") is None and client_peak_requests_per_minute([], "client-1") is None
    assert client_peak_requests_per_minute(SPANS, "client-1") == 2

    class Access:
        def authorize_scope(self, principal, action, scope):
            return "decision:1"

    def get(spans):
        reads = SimpleNamespace(gateway_spans=lambda start, end: spans)
        app = FastAPI()
        app.include_router(native_routes.native_execute_router(service(), Access(), reads=reads, state=object(),
                                                               clock=lambda: NOW))
        identity = PrincipalIdentity(principal_type=PrincipalType.HUMAN, subject_key="actor:x",
                                     identity_provider="local", security_domain_id="security-domain:reference")
        app.dependency_overrides[resolve_principal] = lambda: ConsolePrincipal(identity, frozenset({"execute:read"}),
                                                                               frozenset({UC}))
        return TestClient(app).get("/v1/execute/native/metrics", params={"use_case_ref": UC}).json()

    assert (get(SPANS)["allow_decisions"], get(SPANS)["throttles"]) == (1, 1)
    assert get([])["status"] == "unavailable" and get([])["throttles"] is None


def test_blocked_by_policy_rows_come_from_one_cloudwatch_read_of_the_active_gateway_and_engine():
    """Per-Policy DenyDecisions, PolicyMismatch and MismatchErrors (dimensions read live 29 Dec 2026), the use case's
    policies only, versions merged by friendly name; a fault is a separate row, and a failed read is unknown."""
    from aigp_console_api.providers.aws.native_agentcore import (
        policy_block_rows,
        policy_metric_sums,
    )

    calls = []

    class CloudWatch:
        def get_metric_data(self, **kwargs):
            calls.append(kwargs)
            series = {"q0": {"aigp_usecase_simple_rag_max_tokens-a1": [1, 2], "aigp_usecase_simple_rag_max_tokens-b2":
                             [1], "aigp_usecase_simple_rag_models-c3": [], "aigp_probe_x-d4": [9]},
                      "q1": {"aigp_usecase_simple_rag_guard_in_promptattack-e5": [39]},
                      "q2": {"aigp_usecase_simple_rag_guard_in_promptattack-e5": [39]}}
            return {"MetricDataResults": [{"Id": query, "Label": label, "StatusCode": "Complete", "Values": values}
                                          for query, found in series.items() for label, values in found.items()]}

    sums = policy_metric_sums(CloudWatch(), "gw-1", "engine-1", NOW - timedelta(days=1), NOW)
    assert len(calls) == 1 and all('TargetResource="gw-1" PolicyEngine="engine-1"' in query["Expression"]
                                   for query in calls[0]["MetricDataQueries"])
    assert policy_block_rows(sums, UC) == [
        {"label": "Model permit", "kind": "blocked", "count": 0},
        {"label": "max_tokens cap", "kind": "blocked", "count": 4},
        {"label": "Prompt attack guardrail: could not be evaluated", "kind": "not_evaluated", "count": 39}]

    class Access:
        def authorize_scope(self, principal, action, scope):
            return "decision:1"

    def get(policy_metric_sums):
        reads = SimpleNamespace(gateway_spans=lambda start, end: SPANS, policy_metric_sums=policy_metric_sums)
        app = FastAPI()
        app.include_router(native_routes.native_execute_router(service(), Access(), reads=reads, state=object(),
                                                               clock=lambda: NOW))
        identity = PrincipalIdentity(principal_type=PrincipalType.HUMAN, subject_key="actor:x",
                                     identity_provider="local", security_domain_id="security-domain:reference")
        app.dependency_overrides[resolve_principal] = lambda: ConsolePrincipal(identity, frozenset({"execute:read"}),
                                                                               frozenset({UC}))
        return TestClient(app).get("/v1/execute/native/metrics", params={"use_case_ref": UC}).json()

    assert get(lambda start, end: sums)["policy_blocks"][1] == {"label": "max_tokens cap", "kind": "blocked",
                                                                "count": 4}

    def broken(start, end):
        raise RuntimeError("AccessDenied")

    failed = get(broken)
    assert (failed["policy_blocks"], failed["policy_blocks_reason"]) == (None, "RuntimeError: AccessDenied")
    assert failed["allow_decisions"] == 1  # the span counts stand


def test_an_execute_forbid_counts_as_a_tool_block_of_its_use_case():
    """A forbid's hashed name has no use-case prefix: forbid_labels maps pause, drain, automatic pause and each
    approved tool's disable-tool name back to the use case, and another use case's forbid stays out."""
    from aigp_console_api.native_execute import forbid_labels, forbid_name
    from aigp_console_api.providers.aws.native_agentcore import policy_block_rows

    permit = CedarPolicySpec(name="aigp_uc_tools", definition='permit (principal, action == '
                             'AgentCore::Action::"simple-rag___search", resource);')
    settings = version(1, D[8])[1].model_copy(update={"cedar_policies": (permit,)})
    labels = forbid_labels(UC, settings)
    tool = forbid_name(UC, ForbidAction.DISABLE_TOOL, "search")
    assert labels[tool] == "Tool disabled: search" and labels[forbid_name(UC, ForbidAction.PAUSE)] == "Paused (every tool)"
    other = forbid_name("use-case:other", ForbidAction.DISABLE_TOOL, "search")
    sums = {"DenyDecisions": {f"{tool}-a1": 3, f"{other}-b2": 7}, "PolicyMismatch": {}, "MismatchErrors": {}}
    assert policy_block_rows(sums, UC, labels) == [{"label": "Tool disabled: search", "kind": "tool", "count": 3}]


def test_catalogue_lists_only_readable_use_cases_records_with_their_spoke(monkeypatch):
    """A26: one row per stack-owned record of a use case the caller may read, with its spoke and whole record."""
    monkeypatch.setattr(native_routes.registry_visibility, "allowed_kinds", lambda _state: frozenset({"AGENT"}))
    other = "use-case:hidden"
    state = SimpleNamespace(
        native_approvals={"a": SimpleNamespace(use_case_ref=UC), "b": SimpleNamespace(use_case_ref=other)},
        use_cases={"simple-rag": SimpleNamespace(use_case=SimpleNamespace(spoke_ref="spoke:rag-team-2"))})

    class Access:
        def permitted_scope(self, principal, action, scope):
            return scope == UC

    record = {"name": "simple-rag.agent", "recordType": "AGENT", "status": "APPROVED",
              "customMetadata": {"use_case": UC, "artifact_digest": D[3]}}
    reads = FakeReads(registry=record)
    app = FastAPI()
    app.include_router(native_routes.native_execute_router(service(), Access(), reads=reads, state=state,
                                                           clock=lambda: NOW))
    identity = PrincipalIdentity(principal_type=PrincipalType.HUMAN, subject_key="actor:x",
                                 identity_provider="local", security_domain_id="security-domain:reference")
    app.dependency_overrides[resolve_principal] = lambda: ConsolePrincipal(identity, frozenset({"control:read"}),
                                                                           frozenset({UC}))
    rows = TestClient(app).get("/v1/control/native/catalogue").json()
    assert [(row["name"], row["use_case"], row["spoke"]) for row in rows] == [("simple-rag.agent", UC, "spoke:rag-team-2")]
    assert "signature" not in rows[0]
    assert rows[0]["record"]["customMetadata"]["artifact_digest"] == D[3]
    monkeypatch.setattr(native_routes.registry_visibility, "allowed_kinds", lambda _state: frozenset({"MCP"}))
    assert TestClient(app).get("/v1/control/native/catalogue").json() == []  # a kind the hub does not allow is hidden
