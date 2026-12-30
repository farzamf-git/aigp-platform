"""Gateway record and swap (aigp_deploy gateway-record / swap-gateway / swap-engine, host.py record: sources), plus
the heartbeat and STOP-line fixes. Hermetic: SSM, CloudFormation, AgentCore, git and host.py are faked."""
from __future__ import annotations

import json
import subprocess

import pytest

from apps.console.infra.tools import aigp_deploy, host
from tests.support.gateway_swap_fakes import FakeCfn, FakeControl, FakeSsm, foundation_outputs
from tests.support.live_values import require_live_files

PARAMETER = "/aigp/demo/gateway/active"


def config(tmp_path, slot="B", engine_name="aigp_demo_gw_routes"):
    return {"account": "123456789012", "region": "us-west-2", "environment": "demo",
            "live_runner": {"receipts_dir": str(tmp_path)},
            "stacks": {"console": "aigp-demo-console", "gateway_foundation": "aigp-demo-gw-foundation"},
            "gateway": {"name": "aigp-demo-gw", "active_parameter": "/aigp/{environment}/gateway/active",
                        "foundation": {"GatewayName": "aigp-demo-gw", "GatewayBName": "aigp-demo-gw-b",
                                       "ActiveGatewaySlot": slot, "PolicyEngineName": engine_name}},
            "stack_steps": {step: {} for step in aigp_deploy.SWAP_STEPS}}


def run_for(tmp_path, log, **kwargs):
    def tool(argv, env):
        log.append(("step", argv[argv.index("--step") + 1]) if "--step" in argv else ("tool", argv[1]))
        return 0
    git = lambda argv: subprocess.CompletedProcess(argv, 0, stdout="0\n", stderr="")  # noqa: E731
    return aigp_deploy.Run("demo", config(tmp_path, **kwargs), yes=True, tool=tool, git=git,
                           account_of=lambda profile: "123456789012", init=True)


def effects(log, outputs, record=None, use_cases=(), **hooks):
    ssm = FakeSsm(log, {PARAMETER: record} if record else {})
    return aigp_deploy.SwapEffects(ssm=ssm, cfn=FakeCfn(outputs), control=FakeControl(), caller="arn:aws:iam::x:role/o",
                                   use_cases=lambda: list(use_cases), **hooks)


def seeded(tmp_path):
    log = []
    fx = effects(log, foundation_outputs())
    aigp_deploy.cmd_gateway_record(run_for(tmp_path, log), fx)
    return fx.ssm.values[PARAMETER]


def test_gateway_record_init_seeds_from_the_foundation_outputs_and_refuses_a_second_time(tmp_path):
    record = json.loads(seeded(tmp_path))
    assert record["gateway_id"] == "aigp-demo-gw-abc123defg" and record["version"] == 1
    assert record["previous_gateway_id"] == "" and record["updated_by"] == "arn:aws:iam::x:role/o"
    log = []
    with pytest.raises(aigp_deploy.Refused, match="already exists"):
        aigp_deploy.cmd_gateway_record(run_for(tmp_path, log), effects(log, foundation_outputs(), json.dumps(record)))
    assert not [item for item in log if item[0] == "record"]


def test_swap_gateway_runs_the_stacks_then_writes_the_record_then_the_settings_and_never_deletes(tmp_path):
    old = seeded(tmp_path)
    log, outputs = [], foundation_outputs()
    fx = effects(log, outputs, old, use_cases=["use-case:a"], update_use_case=lambda ref: log.append(("use-case", ref)),
                 run_settings=lambda ref: log.append(("settings", ref)))
    run = run_for(tmp_path, log)

    def tool(argv, env):  # the foundation step makes the new Gateway
        if "--step" in argv and argv[argv.index("--step") + 1] == "demo-gw-foundation":
            outputs.update(foundation_outputs("aigp-demo-gw-b"))
        return run_for(tmp_path, log).tool(argv, env)
    run.tool = tool
    aigp_deploy.swap(run, "gateway", fx)
    assert log == [("tool", "stack-inputs"), ("step", "demo-gw-foundation"),
                   ("step", "demo-model-routes"), ("use-case", "use-case:a"), ("record", PARAMETER),
                   ("settings", "use-case:a")]
    new = json.loads(fx.ssm.values[PARAMETER])
    assert new["version"] == 2 and new["previous_gateway_id"] == "aigp-demo-gw-abc123defg"
    assert new["gateway_id"] == "aigp-demo-gw-b-abc123defg"


def test_swap_gateway_with_no_use_case_skips_their_updates_and_settings(tmp_path, capsys):
    old = seeded(tmp_path)
    log, outputs = [], foundation_outputs("aigp-demo-gw-b")
    aigp_deploy.swap(run_for(tmp_path, log), "gateway", effects(log, outputs, old))
    assert [item for item in log if item[0] in {"use-case", "settings"}] == []
    assert log[-1] == ("record", PARAMETER)
    out = capsys.readouterr().out
    assert "SKIP use cases" in out and "KEPT the old Gateway aigp-demo-gw-abc123defg" in out


def test_swap_refuses_when_the_name_is_unchanged_or_use_cases_cannot_be_driven(tmp_path):
    old = seeded(tmp_path)
    log = []
    with pytest.raises(aigp_deploy.Refused, match="change it first"):
        aigp_deploy.swap(run_for(tmp_path, log, slot="A"), "gateway",
                         effects(log, foundation_outputs(), old))
    with pytest.raises(aigp_deploy.Refused, match="cannot yet"):
        aigp_deploy.swap(run_for(tmp_path, log), "gateway", effects(log, foundation_outputs(), old, ["use-case:a"]))
    assert log == []


def test_swap_engine_keeps_the_gateway_and_its_previous_id(tmp_path):
    old = seeded(tmp_path)
    log, outputs = [], foundation_outputs(engine_name="aigp_demo_gw_e2")
    fx = effects(log, outputs, old)
    aigp_deploy.swap(run_for(tmp_path, log, slot="A", engine_name="aigp_demo_gw_e2"), "engine", fx)
    new = json.loads(fx.ssm.values[PARAMETER])
    assert [item[1] for item in log if item[0] == "step"] == ["demo-gw-foundation"]
    assert new["policy_engine_id"] == "aigp_demo_gw_e2-xyz987wvut" and new["previous_gateway_id"] == ""


def test_a_record_source_reads_the_active_record(monkeypatch):
    monkeypatch.setattr(host, "gateway_record", lambda config: {"gateway_id": "aigp-demo-gw2-abc"})
    cfg = {"stacks": {"bootstrap": "b"}, "bootstrap": {}, "gateway": {"name": "aigp-demo-gw"},
           "stack_steps": {"s": {"stack": "aigp-demo-x", "template": "t.yaml",
                                 "from_outputs": {"GatewayIdentifier": "record:gateway_id"}}}}
    values = host.stack_step_parameters(cfg, "s", {"Parameters": {"GatewayIdentifier": {}}}, outputs=None,
                                        ssm_values=lambda _: {}, inputs=None, source_revision="r", edition=dict)
    assert values == {"GatewayIdentifier": "aigp-demo-gw2-abc"}
    with pytest.raises(ValueError, match="not a Gateway record field"):
        host.record_value({}, "nope")


def test_the_heartbeat_never_names_a_finished_wait_or_phase():
    host.PHASE[0] = "preflight"
    host.waiting("waiting for aigp-demo-a (stack_update_complete)", lambda: None)
    assert host.PHASE[0] == "preflight"
    with host.timed("smoke"):
        assert host.PHASE[0] == "smoke"
    assert host.PHASE[0] == "preflight"


def test_the_stop_lines_approve_command_exists(tmp_path, monkeypatch):
    require_live_files()
    seen = {}
    monkeypatch.setattr(host, "environment_config", lambda name: {"environment": name})
    monkeypatch.setattr(host, "approve", lambda config, step, digest, **kw: seen.update(step=step, digest=digest, **kw))
    host.main(["approve", "--environment", "demo", "--account", "123456789012", "--stack", "aigp-demo-console",
               "--region", "us-west-2", "--step", "demo-gw-foundation", "--digest", "d" * 64,
               "--approvals", str(tmp_path / "a.json")])
    assert seen["step"] == "demo-gw-foundation" and seen["digest"] == "d" * 64


def test_the_foundation_keeps_each_slot_while_named_and_exposes_the_active_slot():
    """A Gateway Name change renames in place, so slot B is a second Retained resource (shared-services.yaml)."""
    from pathlib import Path

    import yaml

    from tests.cfn_yaml import Loader

    template = yaml.load((Path(__file__).parents[2] / "apps/console/infra/templates/shared-services.yaml").read_text(),
                         Loader=Loader)
    resources, outputs = template["Resources"], template["Outputs"]
    slot_a, slot_b = resources["Gateway"], resources["GatewayB"]
    # each slot stays while its name is set (Retained, so an emptied name only leaves the stack); slot A is never
    # renamed and the active slot must be named (Rules)
    assert slot_a["Condition"] == "HasGatewayA" and slot_b["Condition"] == "HasGatewayB"
    for slot in "AB":
        assert template["Conditions"][f"HasGateway{slot}"] == {
            "Fn::Not": [{"Fn::Equals": [{"Ref": f"Gateway{slot}Name"}, ""]}]}
    assert slot_a["Properties"]["Name"] == {"Ref": "GatewayAName"} and "Default" not in template[
        "Parameters"]["GatewayAName"]
    assert set(template["Rules"]) == {"SlotANeverRenamed", "ActiveSlotExists"}
    assert all(item[key] == "Retain" for item in (slot_a, slot_b) for key in ("DeletionPolicy", "UpdateReplacePolicy"))
    assert slot_b["Properties"]["PolicyEngineConfiguration"] == slot_a["Properties"]["PolicyEngineConfiguration"]
    assert template["Conditions"]["SlotB"] == {"Fn::Equals": [{"Ref": "ActiveGatewaySlot"}, "B"]}
    for key in ("GatewayId", "GatewayArn", "GatewayUrl"):
        condition, b, a = outputs[key]["Value"]["Fn::If"]
        assert condition == "SlotB" and str(b["Fn::GetAtt"]).startswith("GatewayB") and not str(a["Fn::GetAtt"]).startswith("GatewayB")


def test_delete_gateway_refuses_the_active_one_and_deletes_an_unowned_one_after_its_deliveries(tmp_path):
    """aigp_deploy delete-gateway: never the record's Gateway, nor one the foundation owns or with targets."""
    record = json.loads(seeded(tmp_path))
    log, active, old = [], record["gateway_id"], "aigp-demo-gw-4atnw1ffsp"
    run = run_for(tmp_path, log)

    class Logs:
        def describe_delivery_sources(self):
            return {"deliverySources": [{"name": "old-logs", "resourceArns": [f"arn:x:gateway/{old}"]},
                                        {"name": "b-logs", "resourceArns": ["arn:x:gateway/b"]}]}

        def describe_deliveries(self):
            return {"deliveries": [{"id": "d1", "deliverySourceName": "old-logs"}, {"id": "d2", "deliverySourceName": "b-logs"}]}

        def delete_delivery(self, id):
            log.append(("delete_delivery", id))

        def delete_delivery_source(self, name):
            log.append(("delete_delivery_source", name))

    class Control(FakeControl):
        def get_gateway(self, gatewayIdentifier):
            return {"gatewayArn": f"arn:x:gateway/{gatewayIdentifier}"}

        def delete_gateway(self, gatewayIdentifier):
            log.append(("delete_gateway", gatewayIdentifier))

    class Cfn(FakeCfn):
        def describe_stack_resources(self, StackName):
            return {"StackResources": [{"ResourceType": "AWS::BedrockAgentCore::Gateway", "PhysicalResourceId": active}]}

    fx = aigp_deploy.SwapEffects(ssm=FakeSsm(log, {PARAMETER: json.dumps(record)}), cfn=Cfn({}),
                                 control=Control(targets=()), caller="arn:aws:iam::x:role/o", use_cases=list)
    for gateway, reason in ((active, "active one"), ("", "active one")):
        run.gateway = gateway
        with pytest.raises(aigp_deploy.Refused, match=reason):
            aigp_deploy.cmd_delete_gateway(run, fx, Logs())
    fx.control = Control()  # one target left: refused
    run.gateway = old
    with pytest.raises(aigp_deploy.Refused, match="1 targets"):
        aigp_deploy.cmd_delete_gateway(run, fx, Logs())
    assert not [item for item in log if item[0].startswith("delete")]
    fx.control = Control(targets=())
    aigp_deploy.cmd_delete_gateway(run, fx, Logs())
    assert [item for item in log if item[0].startswith("delete")] == [
        ("delete_delivery", "d1"), ("delete_delivery_source", "old-logs"), ("delete_gateway", old)]


def test_the_foundation_drops_the_gateway_log_delivery_when_policy_logs_are_off(monkeypatch):
    """observability.policy_logs.enabled (hub-only, seeded true) reaches PolicyLogsEnabled through hub:; when false
    the APPLICATION_LOGS source, destination and delivery leave the stack and the traces stay."""
    require_live_files()
    import tomllib
    from pathlib import Path
    from types import SimpleNamespace

    import yaml

    from apps.console.infra.tools import control_seed
    from tests.cfn_yaml import Loader

    root = Path(__file__).parents[2]
    template = yaml.load((root / "apps/console/infra/templates/shared-services.yaml").read_text(), Loader=Loader)
    on = {"Fn::And": [{"Fn::Condition": "ObservabilityOn"}, {"Fn::Equals": [{"Ref": "PolicyLogsEnabled"}, "true"]}]}
    assert template["Conditions"]["PolicyLogsOn"] == on
    assert template["Parameters"]["PolicyLogsEnabled"]["AllowedValues"] == ["true", "false"]
    resources = template["Resources"]
    assert {name for name, body in resources.items() if body.get("Condition") == "PolicyLogsOn"} == {
        "GatewayLogSource", "GatewayLogDestination", "GatewayLogDelivery"}
    assert all(resources[name]["Condition"] == "ObservabilityOn"
               for name in ("GatewayTraceSource", "GatewayTraceDestination", "GatewayTraceDelivery"))
    step = tomllib.loads((root / "apps/console/infra/config/demo.toml").read_text())["stack_steps"]["demo-gw-foundation"]
    assert step["inputs_from"]["PolicyLogsEnabled"] == "hub:policy_logs.enabled" and "PolicyLogsEnabled" in step["inputs"]
    assert control_seed.seed_document("demo")["policy_logs"]["enabled"] is True
    for value, rendered in ((True, "true"), (False, "false")):
        monkeypatch.setattr(host, "sibling_tool", lambda name, value=value: SimpleNamespace(hub_value=lambda c, r: value))
        assert host.hub_value({}, "policy_logs.enabled") == rendered


def test_plan_only_creates_and_deletes_the_change_set_and_never_executes_or_approves(tmp_path, monkeypatch):
    from types import SimpleNamespace

    calls = []

    class Cfn:
        def __getattr__(self, name):
            def call(*args, **kwargs):
                calls.append(name)
                if name == "create_change_set":
                    return {"Id": "arn:cs/plan", "StackId": "arn:stack/aigp-demo-gw-foundation"}
                if name == "describe_change_set":
                    return {"Status": "CREATE_COMPLETE", "ExecutionStatus": "AVAILABLE", "Changes": [
                        {"Type": "Resource", "ResourceChange": {"Action": "Remove", "LogicalResourceId": "GatewayLogDelivery",
                                                                "ResourceType": "AWS::Logs::Delivery", "PolicyAction": "Retain"}}]}
                if name == "get_waiter":
                    return SimpleNamespace(wait=lambda **_: None)
                if name == "describe_events":
                    return {"OperationEvents": []}
                if name in {"execute_change_set", "put_parameter"}:
                    raise AssertionError(f"plan-only called {name}")
                return {}
            return call

    template = {"Parameters": {"PolicyLogsEnabled": {"Type": "String"}}, "Resources": {}}
    stack = {"StackId": "arn:stack/aigp-demo-gw-foundation", "StackStatus": "UPDATE_COMPLETE", "Tags": [], "Parameters": []}
    config = {"environment": "demo", "live_runner": {"receipts_dir": str(tmp_path)},
              "stack_steps": {"demo-gw-foundation": {"stack": "aigp-demo-gw-foundation", "template": "t.yaml",
                                                     "capability": "gateway",
                                                     "allow_retained_removal": ["GatewayLogDelivery"]}}}
    monkeypatch.setattr(host, "load_step_template", lambda step, environment: template)
    monkeypatch.setattr(host, "stack_step_parameters", lambda *a, **k: {"PolicyLogsEnabled": "false"})
    monkeypatch.setattr(host, "last_step_receipt", lambda config, name: None)
    monkeypatch.setattr(host, "record_execution", lambda *a: calls.append("record_execution"))
    monkeypatch.setattr(host, "approve", lambda *a, **k: calls.append("approve"))
    monkeypatch.setattr(host, "plan_tags", lambda *a: {})
    hosting = host.Hosting.__new__(host.Hosting)
    hosting.cfn, hosting.bundle, hosting.account, hosting.region = Cfn(), tmp_path, "123456789012", "us-west-2"
    hosting.identity, hosting.environment, hosting.plan_report = {"Arn": "arn:role/x"}, "demo", tmp_path / "plan.jsonl"
    hosting.session = SimpleNamespace(client=lambda name: None)
    hosting.stack_state = lambda name: stack
    hosting.edition = lambda config: {"IamAnalysis": "block"}
    passed = SimpleNamespace(passed=True, digest="p", as_json=lambda: {})
    hosting.deploy_preflight = lambda *a, **k: passed
    status = hosting.stack_step(config, "demo-gw-foundation", approved_digest="", check_only=True, source_revision="r")
    assert status == "checked", (tmp_path / "plan.jsonl").read_text()
    assert calls.count("create_change_set") == 1 and calls[-1] == "delete_change_set"
    assert not {"execute_change_set", "put_parameter", "approve", "record_execution"} & set(calls)
    assert not (tmp_path / "demo-steps").exists() and not (tmp_path / "stack-steps").exists()
    row = json.loads((tmp_path / "plan.jsonl").read_text())
    assert row["passed"] and row["changes"]["Remove"] == ["GatewayLogDelivery"]


def test_plan_runs_each_swap_step_plan_only_in_order_and_fails_when_a_step_would_fail(tmp_path, capsys):
    calls = []

    def tool(argv, env):
        calls.append(argv)
        if "--plan-only" in argv:
            step = argv[argv.index("--step") + 1]
            row = {"step": step, "stack": step, "status": "checked" if step == "demo-gw-foundation" else "preflight_failed",
                   "passed": step == "demo-gw-foundation", "changes": {"Add": [], "Modify": ["GatewayLogGroup"], "Remove": []},
                   "problems": [] if step == "demo-gw-foundation" else ["iam gap"]}
            with open(argv[argv.index("--plan-report") + 1], "a") as report:
                report.write(json.dumps(row) + "\n")
        return 0

    run = run_for(tmp_path, [])
    run.tool, run.plan_for = tool, "swap-gateway"
    with pytest.raises(aigp_deploy.Refused, match="demo-model-routes would fail"):
        aigp_deploy.cmd_plan(run)
    assert [argv[1] for argv in calls] == ["stack-inputs", "stack-step", "stack-step"]
    steps = [argv for argv in calls if "--plan-only" in argv]
    assert [argv[argv.index("--step") + 1] for argv in steps] == list(aigp_deploy.SWAP_STEPS)
    assert not any("--approvals" in argv or "--disable-rollback" in argv for argv in steps)
    out = capsys.readouterr().out
    assert "demo-gw-foundation | Modify 1: GatewayLogGroup | yes (checked) | -" in out
    assert "demo-model-routes | Modify 1: GatewayLogGroup | NO (preflight_failed) | iam gap" in out
