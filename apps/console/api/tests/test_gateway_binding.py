"""The active Gateway record: read, 60 s cache, fail closed when hosted, local fallback, engine-tagged policy names."""
from __future__ import annotations

import json

import pytest

from aigp_console_api import gateway_binding
from aigp_console_api.native_settings import policy_name
from aigp_console_api.policy_routes import AgentCorePolicyEngine, pause_name
from apps.console.api.tests.support.gateway_record import PARAMETER, FakeSsm, record

HOSTED = {"AWS_LAMBDA_FUNCTION_NAME": "aigp-demo-console-api", "AWS_REGION": "us-west-2",
          "AIGP_CONSOLE_AUTH_MODE": "cognito", gateway_binding.PARAMETER_ENV: PARAMETER,
          gateway_binding.MODE_ENV: "ENFORCE"}


@pytest.fixture(autouse=True)
def _fresh_cache():
    gateway_binding.clear_cache()
    yield
    gateway_binding.clear_cache()


def test_hosted_reads_the_record_and_caches_it_for_60_seconds():
    ssm, now = FakeSsm({PARAMETER: json.dumps(record())}), [0.0]
    read = lambda: gateway_binding.active_record(HOSTED, client_factory=lambda: ssm, clock=lambda: now[0])  # noqa: E731
    assert read().gateway_id == "aigp-demo-gw-abc123"
    ssm.values[PARAMETER] = json.dumps(record(gateway_id="aigp-demo-gw2-def456", previous="aigp-demo-gw-abc123"))
    now[0] = 59.0
    assert read().gateway_id == "aigp-demo-gw-abc123" and ssm.reads == 1
    now[0] = 61.0
    assert read().gateway_id == "aigp-demo-gw2-def456" and ssm.reads == 2


def test_value_keeps_the_old_shapes_and_the_mode_setting():
    ssm = FakeSsm({PARAMETER: json.dumps(record())})
    engine = gateway_binding.value(HOSTED, "AIGP_POLICY_ENGINE", client_factory=lambda: ssm)
    assert engine.split(" ") == ["ENFORCE", record()["policy_engine_arn"]]
    assert gateway_binding.value(HOSTED, "AIGP_GATEWAY_ARN", client_factory=lambda: ssm) == record()["gateway_arn"]


def test_hosted_fails_closed_without_parameter_or_with_a_bad_record():
    with pytest.raises(gateway_binding.GatewayRecordInvalid, match="AIGP_GATEWAY_ACTIVE_PARAMETER"):
        gateway_binding.value({k: v for k, v in HOSTED.items() if k != gateway_binding.PARAMETER_ENV},
                              "AIGP_HUB_GATEWAY_ID")
    with pytest.raises(gateway_binding.GatewayRecordInvalid, match="cannot read"):
        gateway_binding.active_record(HOSTED, client_factory=lambda: FakeSsm())
    bad = {**record(), "gateway_id": "other-id"}
    with pytest.raises(gateway_binding.GatewayRecordInvalid, match="does not match"):
        gateway_binding.active_record(HOSTED, client_factory=lambda: FakeSsm({PARAMETER: json.dumps(bad)}))


def test_local_development_keeps_the_old_variables():
    local = {"AIGP_HUB_GATEWAY_ID": "gw-local", "AIGP_POLICY_ENGINE": "LOG_ONLY arn:x:policy-engine/e-abc"}
    assert gateway_binding.value(local, "AIGP_HUB_GATEWAY_ID") == "gw-local"
    assert gateway_binding.active_record({}) is None


def test_policy_names_carry_the_engine_tag_and_follow_a_swap(monkeypatch):
    from aigp_console_api.native_contracts import CedarPolicySpec
    from aigp_console_api.native_settings import bound, engine_name

    old_engine, new_engine = "aigp_demo_gw_routes-_8422z0mq1", "aigp_demo_gw_routes2-zz99yy88xx"
    logical = policy_name("use-case", "simple_rag", "permit")
    assert logical == "aigp_usecase_simple_rag_permit"  # the approved artifact keeps the logical name
    assert policy_name("use-case", "simple_rag", "permit", old_engine) == engine_name(logical, old_engine) == (
        "aigp_usecase_simple_rag_permit_8422z0mq1")
    assert engine_name(logical, new_engine).endswith("_zz99yy88xx")  # two engines never share a name
    assert engine_name(logical, new_engine).startswith(policy_name("use-case", "simple_rag", ""))  # owned prefix
    old_arn, new_arn = record()["gateway_arn"], record(gateway_id="aigp-demo-gw2-def456")["gateway_arn"]
    spec = CedarPolicySpec(name=logical, definition=f'permit (principal, action, resource == AgentCore::Gateway::"{old_arn}");')
    moved = bound(spec, engine_id=new_engine, gateway_arn=new_arn)
    assert new_arn in moved.definition and old_arn not in moved.definition
    # a reader wired at start follows the record (pause forbids, Check it's live, settings readback)
    ssm = FakeSsm({PARAMETER: json.dumps(record())})
    monkeypatch.setattr(gateway_binding, "active_record", lambda environ=None, **_: gateway_binding.GatewayRecord.parse(
        ssm.values[PARAMETER]))
    for key, item in HOSTED.items():
        monkeypatch.setenv(key, item)
    engine = AgentCorePolicyEngine(engine_arn=record()["policy_engine_arn"], mode="ENFORCE", region="us-west-2",
                                   environ=HOSTED)
    before = pause_name("application-environment:a-demo", "*")
    ssm.values[PARAMETER] = json.dumps(record(engine_id=new_engine))
    assert engine._engine_id == new_engine
    after = pause_name("application-environment:a-demo", "*")
    assert before != after and len(after) <= 48 and after.startswith("pause_")


def test_kit_placeholders_name_the_record_and_the_allowed_gateways(monkeypatch):
    from types import SimpleNamespace

    from aigp_console_api.native_wiring import placeholders

    swapped = gateway_binding.GatewayRecord.parse(record(gateway_id="aigp-demo-gw2-def456",
                                                         previous="aigp-demo-gw-abc123"))
    monkeypatch.setattr(gateway_binding, "active_record", lambda environ=None, **_: swapped)
    known = placeholders(SimpleNamespace(use_cases={}), HOSTED, "use-case:simple-rag")
    assert known["{{gateway_record}}"] == PARAMETER
    assert known["{{allowed_gateway_ids}}"] == "aigp-demo-gw2-def456,aigp-demo-gw-abc123"
    assert known["{{gateway_id}}"] == "aigp-demo-gw2-def456"


def test_native_execute_reads_the_engine_per_use_so_a_swap_reaches_a_warm_lambda(monkeypatch):
    from types import SimpleNamespace

    from aigp_console_api.native_wiring import binding_from
    from aigp_console_api.providers.aws.native_agentcore import agentcore_reads_from_environment

    ssm = FakeSsm({PARAMETER: json.dumps(record())})
    monkeypatch.setattr(gateway_binding, "active_record", lambda environ=None, **_: gateway_binding.GatewayRecord.parse(
        ssm.values[PARAMETER]))
    reads = agentcore_reads_from_environment(HOSTED)
    settings = SimpleNamespace(rate_limits=(), gateway_target=SimpleNamespace(name="agent"))
    binding = binding_from(lambda _ref: ((None, settings),), lambda: record()["gateway_arn"],
                           lambda: reads.policy_engine_id)
    assert binding("use-case:a").policy_engine_id == record()["policy_engine_id"]
    ssm.values[PARAMETER] = json.dumps(record(engine_id="aigp_demo_gw_routes2-zz99yy88xx"))
    assert binding("use-case:a").policy_engine_id == "aigp_demo_gw_routes2-zz99yy88xx"
