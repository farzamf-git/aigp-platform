"""A native use case's dashboard rows (approved stack, Runtime, model binding) and the platform log lines; no network."""

from __future__ import annotations

import json
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace

from fastapi import FastAPI
from fastapi.testclient import TestClient

from aigp_console_api.auth import resolve_principal
from aigp_console_api.enterprise_insights_contracts import EnterpriseAsset
from aigp_console_api.execute_routes import execute_router
from aigp_console_api.native_contracts import NativeApproval, UseCaseStackArtifactRef
from aigp_console_api.native_traffic import (
    NativeTraffic,
    NativeTrafficReader,
    native_asset_rows,
    native_operations,
    native_runtime_infrastructure,
)
from aigp_console_api.operations_routes import operations_reads
from aigp_console_api.providers.aws.conversations import LogsInsightsConversations, _platform_event
from aigp_console_api.state import ConsoleState
from apps.console.api.tests.support.logs_insights import FakeLogsInsights

NOW = datetime(2026, 12, 29, 1, 30, tzinfo=UTC)
APP, ENV = "application:simple-rag", "application-environment:simple-rag-demo"
DIGEST = "sha256:" + "a" * 64
STACK = {"StackStatus": "CREATE_COMPLETE",
         "Outputs": [{"OutputKey": "AgentRuntimeId", "OutputValue": "rt-1"},
                     {"OutputKey": "RuntimeArn", "OutputValue": "arn:aws:bedrock-agentcore:r:1:runtime/rt-1"}],
         "Parameters": [{"ParameterKey": "ModelId", "ParameterValue": "model-1"}]}


def native_state():
    state = ConsoleState()
    state.use_cases["simple-rag"] = SimpleNamespace(status="approved", environments=("demo",), use_case=SimpleNamespace(
        use_case_ref="use-case:simple-rag", application_ref=APP,
        environment_scope_ref=lambda name: f"application-environment:simple-rag-{name}"))
    approval = NativeApproval(
        use_case_ref="use-case:simple-rag", version=2, settings_artifact_digest=DIGEST,
        stack_artifact=UseCaseStackArtifactRef(use_case_ref="use-case:simple-rag", stack_name="simple-rag",
                                               template_ref="template:simple-rag", template_digest=DIGEST),
        approved_by_ref="principal:approver", approved_at=NOW, audit_ref="audit:approval-2")
    state.native_approvals["simple-rag@2"] = approval
    return state, state.use_cases["simple-rag"], NativeTraffic(None, (), None, STACK, approval)


def asset(asset_type, instance):
    return EnterpriseAsset(asset_ref=f"asset:{asset_type}", asset_type=asset_type, binding_ref=instance.resource_ref,
                           label=instance.label, application_ref=APP, environment=ENV, group_id="execution",
                           registration_status="configured", source=instance.status_source, instance=instance)


def test_native_deployment_and_model_rows_carry_admission_infrastructure_and_deployment():
    state, item, traffic = native_state()
    deployment, (model,) = native_operations(item, traffic, ENV)
    runtime = model.model_copy(update={"resource_ref": deployment.deployment_ref, "label": "use-case:simple-rag",
                                       "instance_kind": "deployment", "capability": "orchestration"})
    rows = native_asset_rows(state, item, traffic, (asset("deployment", runtime), asset("model", model)))
    assert [(row.admission_status, row.infrastructure_status) for row in rows] == [("active", "ready")] * 2
    assert rows[1].deployment_status == "deployed"
    (evidence,) = native_runtime_infrastructure(state, item, traffic, ENV, NOW)
    assert (evidence.binding_ref, evidence.infrastructure_status, evidence.scope_ref, evidence.environment) == (
        "runtime:rt-1", "ready", APP, ENV)
    assert native_runtime_infrastructure(state, item, None, ENV, NOW) == ()


class FakeReads:
    def stack(self, stack_name):
        return STACK

    def runtime_invocations(self, runtime_id, start, end):
        return [], False


def test_agent_releases_list_the_native_approved_stack():
    state, _, _ = native_state()
    access = SimpleNamespace(authorize_scope=None, authorize_job=None, authorized_applications=None,
                             registered_workspace=None, workspace_permission=None,
                             read_action=lambda principal, *actions: actions[0],
                             permitted_scope=lambda principal, action, scope: True)
    reads = operations_reads(state, None, access, NativeTrafficReader(state, FakeReads(), clock=lambda: NOW))
    app = FastAPI()
    app.include_router(execute_router(state, access, reads)[0])
    app.dependency_overrides[resolve_principal] = lambda: SimpleNamespace(actions=frozenset({"releases:read"}))
    (row,) = TestClient(app).get("/v1/releases/agents").json()
    assert (row["deployment_ref"], row["release_id"], row["environment"]) == ("stack:simple-rag", "v2", ENV)


ROW = {"@timestamp": "2026-12-29 01:24:47.670", "@log": "123:/aws/bedrock-agentcore/runtimes/rt-1-DEFAULT"}


def test_platform_log_times_are_timezone_aware_utc():
    event = _platform_event(ROW, {"name": "AgentCore.Runtime.Invoke"})
    assert datetime.fromisoformat(event.timestamp) == datetime(2026, 12, 29, 1, 24, 47, 670000, tzinfo=UTC)


def test_conversation_hop_times_are_timezone_aware_utc():
    trace = "1-67891234-abcdef0123456789abcdef01"
    row = {**ROW, "traceId": trace, "@message": json.dumps({"traceId": trace, "name": "span"})}
    view = LogsInsightsConversations(prefixes=("/aws/",), client=FakeLogsInsights([row])).conversation(
        "s" * 33, datetime(2026, 12, 29, tzinfo=UTC), datetime(2026, 12, 29, 2, tzinfo=UTC))
    assert datetime.fromisoformat(view.hops[0].timestamp) == datetime(2026, 12, 29, 1, 24, 47, 670000, tzinfo=UTC)


def test_a_log_line_without_a_name_shows_its_body_or_message():
    assert _platform_event(ROW, {"body": "Retrieved 3 passages"}).name == "Retrieved 3 passages"
    assert _platform_event(ROW, {"message": "plain text line"}).name == "plain text line"
    assert _platform_event(ROW, {"name": "span", "body": "ignored"}).name == "span"


def test_a_gateway_vended_line_is_named_by_its_log_text_never_its_other_body_fields():
    line = {"body": {"isError": False, "log": "Model routing succeeded", "routing": {"outcome": "QUALIFIED"}}}
    assert _platform_event(ROW, line).name == "Model routing succeeded"


def test_the_size_check_refusals_come_from_the_size_check_functions_log_group():
    """The log group follows the size check's fixed function name, so a Gateway swap leaves it as it is."""
    from aigp_console_api.providers.aws.cost_rollup_trigger import InsightsControls

    groups = []

    class Recording(FakeLogsInsights):
        def start_query(self, **kwargs):
            groups.append(kwargs["logGroupName"])
            return super().start_query(**kwargs)

    class Metrics:  # the Policy DenyDecisions SEARCH, one page then a second
        def __init__(self):
            self.calls = []

        def get_metric_data(self, **kwargs):
            self.calls.append(kwargs)
            if "NextToken" not in kwargs:
                return {"NextToken": "t", "MetricDataResults": [
                    {"Label": "aigp_usecase_simple_rag_guard_in_prom_b3-ufg", "StatusCode": "Complete", "Values": [2.0, 1.0]}]}
            return {"MetricDataResults": [{"Label": "aigp_usecase_simple_rag_max_tokens_84-77h", "StatusCode": "Complete",
                                           "Values": [5.0]}]}

    arn = "arn:aws:lambda:us-west-2:123456789012:function:aigp-demo-gw-size"
    metrics = Metrics()
    guards, _ = InsightsControls(size_function_arn=arn, client=Recording([]), metrics_client=metrics)(
        NOW, NOW + timedelta(days=1))
    assert groups[-1] == "/aws/lambda/aigp-demo-gw-size"
    # A guard_in_* deny on a model route writes no DENY span (live 30 Dec 2026): the count is the metric's.
    assert guards == [(("aigp_usecase_simple_rag_guard_in_prom_b3-ufg",), 3), (("aigp_usecase_simple_rag_max_tokens_84-77h",), 5)]
    assert 'MetricName="DenyDecisions"' in metrics.calls[0]["MetricDataQueries"][0]["Expression"]
    assert InsightsControls(size_function_arn=None, client=Recording([]), metrics_client=metrics)(
        NOW, NOW + timedelta(days=1))[1] is None


def test_a_runtime_application_line_is_named_by_its_operation_never_its_body():
    row = {**ROW, "@log": "123:/aigp/demo/simple-rag/runtime"}
    event = _platform_event(row, {"operation": "InvokeAgentRuntime",
                                  "body": {"request_payload": {"prompt": "secret question"}}})
    assert (event.source, event.name) == ("runtime", "InvokeAgentRuntime")
    assert _platform_event(row, {"body": "secret question"}).name is None


def test_a_denied_model_call_line_is_named_by_outcome_and_policy_and_joins_its_trace():
    """simple-rag kit #12 logs a JSON line per Gateway 403 with the X-Ray form trace ID; never the prompt."""
    trace = "6b3296e4be102b7357a050f5a3cbec3b"
    line = {"event": "model_call_denied", "outcome": "blocked", "policy_id": "guard_in_prom",
            "trace_id": "1-6b3296e4-be102b7357a050f5a3cbec3b", "http_status": 403}
    event = _platform_event({**ROW, "@log": "123:/aigp/demo/simple-rag/runtime"}, line)
    assert (event.name, event.trace_id, event.outcome) == ("blocked: Prompt attack guardrail", trace, "blocked")
    assert _platform_event(ROW, {**line, "outcome": "default_deny", "policy_id": None}).name == "default_deny"

    class Recording(FakeLogsInsights):
        def start_query(self, **kwargs):
            queries.append(kwargs["queryString"])
            return super().start_query(**kwargs)

    queries = []
    LogsInsightsConversations(prefixes=("/aigp/",), client=Recording([]))._trace_events([trace], "", NOW, NOW)
    assert line["trace_id"] in queries[0]


def test_the_runtime_infrastructure_row_carries_the_span_metrics_already_read():
    from aigp_console_api.native_traffic import traffic_evidence

    state, item, traffic = native_state()
    spans = [{"startTimeUnixNano": int((NOW - timedelta(minutes=minutes)).timestamp() * 1e9), "durationNano": 2_000_000,
              "status": {"code": "ERROR" if minutes == 10 else "UNSET"}, "traceId": f"t{minutes}"}
             for minutes in (10, 20, 70)]
    read = traffic_evidence(spans, False, application_ref=APP, environment=ENV, runtime_id="rt-1", now=NOW)
    (evidence,) = native_runtime_infrastructure(state, item, NativeTraffic(read.evidence, (), None, STACK,
                                                                           traffic.approval), ENV, NOW)
    found = {metric.metric: metric.values for metric in evidence.metrics}
    assert evidence.metric_status == "partial"
    assert found == {"invocations": (1.0, 2.0), "errors": (0.0, 1.0), "duration": (2.0, 2.0)}
    assert native_runtime_infrastructure(state, item, traffic, ENV, NOW)[0].metric_status == "unavailable"


def test_the_dashboard_drops_a_health_reading_of_a_deleted_runtime():
    from aigp_console_api.contracts import HealthProjection, ScopeRef

    state, _, _ = native_state()
    state.scopes[APP] = ScopeRef(scope_type="application", safe_ref=APP, display_name="Simple RAG",
                                 security_domain_ref="security-domain:a", environment=ENV)
    for runtime in ("rt-1", "rt-deleted"):
        state.health[f"agentcore-runtime:{runtime}"] = HealthProjection(
            component_ref=f"agentcore-runtime:{runtime}", scope_ref=APP, status="healthy", facets={},
            observed_at=datetime.now(UTC), expires_at=datetime.now(UTC) + timedelta(hours=1))
    access = SimpleNamespace(authorize_scope=None, authorize_job=None, authorized_applications=lambda *args: {APP},
                             registered_workspace=lambda *args: None, workspace_permission=None,
                             read_action=lambda principal, *actions: actions[0],
                             permitted_scope=lambda principal, action, scope: True)
    reads = operations_reads(state, None, access, NativeTrafficReader(state, FakeReads(), clock=lambda: NOW))
    result = reads.operations_read(SimpleNamespace(actions=frozenset({"fleet:read"})), APP, ENV)
    assert [reading.component_ref for reading in result.health] == ["agentcore-runtime:rt-1"]


def test_a_runtime_otel_record_with_the_denied_json_body_is_named_by_its_policy():
    """The Runtime's log record is OpenTelemetry JSON whose ``body`` is the denied-call JSON string (live 29 Dec)."""
    from aigp_console_api.providers.aws.conversations import _message_event

    body = ('{"event": "model_call_denied", "outcome": "blocked", "policy_id": '
            '"aigp_usecase_simple_rag_guard_in_prom_b3cd38d7d0-ufgypg6q8t", "trace_id": "1-6b33b1f0-d2b18d382f588298e9b7c037",'
            ' "http_status": 403}')
    record = json.dumps({"scope": {"name": "simple_rag.llm"}, "severityText": "WARN", "body": body,
                         "traceId": "6b33b1f0d2b18d382f588298e9b7c037", "spanId": "8f00dcaa27c728a1"})
    event = _platform_event(ROW, _message_event(record))
    assert (event.name, event.outcome) == ("blocked: Prompt attack guardrail", "blocked")
    assert _message_event(json.dumps({"body": "plain text"}))["body"] == "plain text"
    assert _message_event("not json") == {"message": "not json"}
    line = f"2026-12-29 13:13:24,741 WARNING [simple_rag.llm] [llm.py:147] [trace_id=6b33b1f0] - {body}"
    assert _platform_event(ROW, _message_event(line)).name == "blocked: Prompt attack guardrail"
    assert _message_event("text - {not json")["message"] == "text - {not json"


def test_blocked_only_reads_denied_traces_and_names_the_caller_on_blocked_rows_only():
    """Step 1 keeps traces with a Gateway DENY span (per-trace sums, read live 30 Dec 2026); step 2 keeps blocked
    events; the caller comes from the trace's InboundAuth jwt claims, username before sub, else Unknown."""
    trace = "a" * 32
    spans = [{"name": "AgentCore.Gateway.InboundAuth", "traceId": trace,
              "attributes": {"jwt.sub": "client-1", "jwt.scope": "x"}},
             {"name": "AgentCore.Policy.AuthorizeAction", "traceId": trace,
              "attributes": {"aws.agentcore.policy.authorization_decision": "DENY"}},
             {"name": "AgentCore.Gateway.InvokeTool", "traceId": trace, "attributes": {}}]
    rows = [{"traceId": trace, "@timestamp": "2026-12-29 01:00:00.000", "@log": "1:aws/spans",
             "@message": json.dumps(span)} for span in spans]
    queries = []

    class Recording(FakeLogsInsights):
        def start_query(self, **kwargs):
            queries.append(kwargs["queryString"])
            return super().start_query(**kwargs)

    def read(**options):
        return LogsInsightsConversations(prefixes=("aws/spans",), client=Recording(rows)).platform(
            NOW - timedelta(hours=1), NOW, use_case="simple-rag", offset=0, limit=5, **options)

    page = read(blocked_only=True, with_caller=True)
    assert "sum(denied) as denies" in queries[0] and "names > 0 or tags > 0" in queries[0]
    assert "sum(refused) as refusals" in queries[0] and "denies > 0 or refusals > 0" in queries[0]  # guardrail 403
    assert "/^simple[-_]rag/" in queries[0]  # the Runtime service name spells "-" as "_"
    assert [(event.name, event.outcome, event.caller) for event in page.events] == [
        ("AgentCore.Policy.AuthorizeAction", "blocked", "client-1")]
    assert read(blocked_only=True).events[0].caller is None  # no execute:read: no caller
    assert {event.caller for event in read(with_caller=True).events} == {None, "client-1"}  # blocked rows only
    rows[0]["@message"] = json.dumps({**spans[0], "attributes": {"jwt.sub": "s", "jwt.username": "alice"}})
    assert read(blocked_only=True, with_caller=True).events[0].caller == "alice"
    rows[0]["@message"] = json.dumps({**spans[0], "attributes": {}})
    assert read(blocked_only=True, with_caller=True).events[0].caller == "Unknown"
