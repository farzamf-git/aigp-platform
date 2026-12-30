"""Roadmap 3.I: automatic pause on policy violations or the monthly budget; only Control resumes; no network."""

from __future__ import annotations

from datetime import UTC, date, datetime, timedelta
from decimal import Decimal
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient

from aigp.shared.identity import PrincipalIdentity, PrincipalType
from aigp_console_api import main as module
from aigp_console_api.auth import ConsolePrincipal, resolve_principal
from aigp_console_api.automatic_pause import (
    VIOLATION_LIMIT_FIELD,
    WINDOW_FIELD,
    AutomaticPauses,
    decide,
)
from aigp_console_api.executor_routes import OverridesWriter
from aigp_console_api.operations_contracts import AutomaticPauseReason
from aigp_console_api.providers.aws.automatic_pause_trigger import (
    CloudWatchViolations,
    run,
)
from aigp_console_api.services import ExecuteService
from aigp_console_api.state import ConsoleState
from apps.console.api.tests.aws_shapes import shaped
from apps.console.api.tests.support.hub_head import seed_console_hub
from apps.console.api.tests.test_control_sets import FakeKms
from apps.console.api.tests.test_executor_routes import Publisher

PAUSE_FIELDS = (VIOLATION_LIMIT_FIELD, WINDOW_FIELD)
PAUSE_CONTROLS = {VIOLATION_LIMIT_FIELD: 3, WINDOW_FIELD: 60}
HUB_SCOPE, SPOKE_SCOPE, ROUTING = "application:hub", "application:spoke-a", "application-environment:alpha-demo"
USE_CASE = "use-case:alpha"
PERSONAS = {
    "controller": (frozenset({"control:read", "control:activate"}), frozenset({HUB_SCOPE, SPOKE_SCOPE})),
    "operator": (frozenset({"execute:read", "execute:resilience"}), frozenset({ROUTING})),
}


@pytest.fixture
def console(monkeypatch):
    monkeypatch.setenv("AIGP_CONSOLE_AUTH_MODE", "development")
    monkeypatch.setenv("AIGP_GATEWAY_OVERRIDES_SCHEMA", "v3")
    monkeypatch.setenv("AIGP_GUARDRAILS", HUB_SCOPE)
    publisher, kms, spent = Publisher(), FakeKms(), {"usd": Decimal(0)}
    monkeypatch.setattr("aigp_console_api.executor_routes.overrides_publisher", lambda: publisher)
    monkeypatch.setattr("aigp_console_api.control_set_routes.control_set_signer_from_environment", lambda: kms)
    monkeypatch.setattr("aigp_console_api.cost_rows.StateCostRows", lambda state: lambda ref: spent["usd"])
    state = ConsoleState()
    state.spokes["spoke-a"] = SimpleNamespace(scope_ref=SPOKE_SCOPE, hub_scope_ref=HUB_SCOPE)
    state.use_cases["alpha"] = SimpleNamespace(status="approved", environments=("demo",), use_case=SimpleNamespace(
        use_case_ref=USE_CASE, application_ref="application:alpha", spoke_ref="spoke:spoke-a",
        environment_scope_ref=lambda name: f"application-environment:alpha-{name}"))
    app = module.create_app(state)
    seed_console_hub(state, PAUSE_FIELDS)  # the hub control set's violation limit and window
    holder = ["controller"]

    def principal():
        actions, scopes = PERSONAS[holder[0]]
        identity = PrincipalIdentity(principal_type=PrincipalType.HUMAN, subject_key="actor:" + holder[0],
                                     identity_provider="local", security_domain_id="security-domain:reference")
        return ConsolePrincipal(identity, actions, scopes)

    app.dependency_overrides[resolve_principal] = principal
    pauses = AutomaticPauses(state, OverridesWriter(state, ExecuteService(state), publisher), None,
                             hub_scope_ref=HUB_SCOPE)
    return SimpleNamespace(client=TestClient(app, raise_server_exceptions=False), state=state, holder=holder,
                           publisher=publisher, pauses=pauses, spent=spent)


def trigger(console, violations=0):
    return run(console.pauses, console.state, violations=lambda *_: violations, cost=lambda _: console.spent["usd"])


def test_the_rule_pauses_on_more_than_three_violations_or_over_budget_and_never_on_unknown():
    assert decide(3, Decimal(0), Decimal(200), 3) is None
    assert decide(4, Decimal(0), Decimal(200), 3) is AutomaticPauseReason.POLICY_VIOLATIONS
    assert decide(4, Decimal(0), Decimal(200), None) is None  # an unset hub limit is unknown: never pauses
    assert decide(0, Decimal("200.01"), Decimal(200), 3) is AutomaticPauseReason.MONTHLY_BUDGET
    assert decide(None, None, Decimal(200), 3) is None and decide(0, Decimal(500), None, 3) is None


def test_violations_pause_through_the_existing_override_and_stay_paused(console):
    [outcome] = trigger(console, violations=4)
    assert outcome.status == "paused"
    [record] = console.state.overrides.values()
    assert (record.routing_scope, record.target_ref, record.action.value, record.reason_code) == (
        ROUTING, "*", "disable", "automatic_pause_violations")
    assert [item.target_ref for item in console.publisher.documents[-1].overrides] == ["*"]
    [pause] = console.state.automatic_pauses.values()
    assert pause.reason is AutomaticPauseReason.POLICY_VIOLATIONS and pause.violation_count == 4
    assert {item.action for item in console.state.control_events.values()} == {"automatic_pause_applied"}
    # No automatic resume: later quiet runs (and a new month) leave it paused.
    assert [item.status for item in trigger(console)] == ["already-paused"]


def test_unknown_cost_never_pauses_and_is_reported(console):
    [outcome] = run(console.pauses, console.state, violations=lambda *_: 0, cost=lambda _: None)
    assert outcome.status == "unknown" and not console.state.overrides and not console.state.automatic_pauses


def hub_budget(console, value=200):
    """The Controller sets the hub's monthly budget (no level sets one by default: unset is UNKNOWN)."""
    response = console.client.post("/v1/control/control-sets", json={
        "level": "hub", "scope_ref": "hub", "expected_version": 1,
        "controls": {**PAUSE_CONTROLS, "budget.monthly_use_case_usd": value}, "reason": "budget"})
    assert response.status_code == 200, response.text


def test_an_unset_monthly_budget_is_unknown_and_a_spoke_may_only_lower_the_hubs(console):
    assert console.pauses.monthly_budget(USE_CASE) is None  # no $200 fallback: unknown stays unknown
    save = lambda level, ref, value, expected=0: console.client.post("/v1/control/control-sets", json={  # noqa: E731
        "level": level, "scope_ref": ref, "expected_version": expected,
        "controls": {**(PAUSE_CONTROLS if level == "hub" else {}), "budget.monthly_use_case_usd": value},
        "reason": "budget"})
    assert save("hub", "hub", 200, 1).status_code == 200
    assert save("spoke", "spoke:spoke-a", 300).status_code == 409  # loosening
    assert save("spoke", "spoke:spoke-a", 50).status_code == 200
    assert console.pauses.monthly_budget(USE_CASE) == Decimal(50)
    console.spent["usd"] = Decimal("50.10")
    [outcome] = trigger(console)
    assert outcome.status == "paused"
    [pause] = console.state.automatic_pauses.values()
    assert (pause.reason, pause.month_to_date_usd, pause.monthly_budget_usd) == (
        AutomaticPauseReason.MONTHLY_BUDGET, Decimal("50.10"), Decimal(50))


def test_a_spoke_lowers_the_daily_spend_cap_and_today_over_it_pauses(console):
    save = lambda level, ref, value, expected=0: console.client.post("/v1/control/control-sets", json={  # noqa: E731
        "level": level, "scope_ref": ref, "expected_version": expected, "reason": "cap",
        "controls": {**(PAUSE_CONTROLS if level == "hub" else {}), "budget.monthly_use_case_usd": 200,
                     "finops.gateway_budget.use_case_daily_usd": value}})
    assert save("hub", "hub", 50, 1).status_code == 200
    assert save("spoke", "spoke:spoke-a", 60).status_code == 409  # loosening
    assert save("spoke", "spoke:spoke-a", 10).status_code == 200
    today = {"usd": Decimal("9.99")}
    run_day = lambda: run(console.pauses, console.state, violations=lambda *_: 0,  # noqa: E731
                          cost=lambda _: Decimal(20), day_cost=lambda _: today["usd"])
    assert run_day()[0].status == "within-limits"
    today["usd"] = None
    assert run_day()[0].status == "unknown"  # an unknown day cost never pauses
    today["usd"] = Decimal("10.01")
    assert run_day()[0].status == "paused"
    [pause] = console.state.automatic_pauses.values()
    assert (pause.reason, pause.today_usd, pause.daily_cap_usd) == (
        AutomaticPauseReason.DAILY_SPEND_CAP, Decimal("10.01"), Decimal(10))


def test_only_control_resumes_and_the_resume_is_audited(console):
    hub_budget(console)
    trigger(console, violations=5)
    console.holder[0] = "operator"
    listed = console.client.get("/v1/execute/automatic-pauses")
    assert listed.status_code == 200 and [item["use_case_ref"] for item in listed.json()] == [USE_CASE]
    assert console.client.post(f"/v1/execute/automatic-pauses/{USE_CASE}/resume").status_code == 403
    # The Executor's own Restore cannot lift it either.
    restore = console.client.post("/v1/execute/restore", json={"routing_scope": ROUTING, "target_ref": "*"},
                                  headers={"Idempotency-Key": "restore-1"})
    assert restore.status_code == 403, restore.text
    console.holder[0] = "controller"
    resumed = console.client.post(f"/v1/execute/automatic-pauses/{USE_CASE}/resume")
    assert resumed.status_code == 200, resumed.text
    assert resumed.json()["resumed_by_ref"] == "actor:controller"
    [record] = console.state.overrides.values()
    assert record.action.value == "restore" and console.publisher.documents[-1].overrides[0].action.value == "restore"
    assert "automatic_pause_resumed" in {item.action for item in console.state.control_events.values()}
    # Violations before the resume were reviewed: the next run does not pause again on them.
    assert [item.status for item in run(console.pauses, console.state, violations=lambda app, start, end: (
        5 if start < datetime.fromisoformat(resumed.json()["resumed_at"]) else 0), cost=lambda _: Decimal(0))] == [
        "within-limits"]


def test_a_budget_pause_stays_paused_while_the_cost_is_unknown_or_still_over(console, monkeypatch):
    hub_budget(console)
    console.spent["usd"] = Decimal(250)
    trigger(console)
    response = console.client.post(f"/v1/execute/automatic-pauses/{USE_CASE}/resume")
    assert response.status_code == 409 and response.json()["detail"]["code"] == "OVER_MONTHLY_BUDGET"
    console.spent["usd"] = None
    response = console.client.post(f"/v1/execute/automatic-pauses/{USE_CASE}/resume")
    assert response.status_code == 409 and response.json()["detail"]["status"] == "UNKNOWN"
    assert next(iter(console.state.automatic_pauses.values())).resumed_at is None


@shaped("cloudwatch")
class FakeCloudWatch:
    def __init__(self, status="Complete", fail=False):
        self.status, self.fail = status, fail

    def list_metrics(self, **arguments):
        if self.fail:
            raise RuntimeError("AccessDenied")
        return {"Metrics": [{"Namespace": arguments["Namespace"], "MetricName": arguments["MetricName"],
                             "Dimensions": [{"Name": "ToolName", "Value": "alpha___search"}]}]}

    def get_metric_data(self, **arguments):
        return {"MetricDataResults": [{"Id": query["Id"], "StatusCode": self.status, "Values": [2.0, 1.0]}
                                      for query in arguments["MetricDataQueries"]]}


def test_the_trigger_reads_are_unknown_on_any_aws_fault():
    now = datetime(2026, 12, 22, tzinfo=UTC)
    target = lambda _ref: "alpha"  # noqa: E731
    assert CloudWatchViolations(client=FakeCloudWatch(), target_name=target)("application:alpha",
                                                                              now - timedelta(hours=1), now) == 6
    assert CloudWatchViolations(client=FakeCloudWatch("PartialData"), target_name=target)("a", now, now) is None
    assert CloudWatchViolations(client=FakeCloudWatch(fail=True), target_name=target)("a", now, now) is None


def test_the_pause_reads_this_months_v2_rows_and_no_row_today_is_unknown():
    from aigp_console_api.cost_rows import StateCostRows
    from apps.console.api.tests.support.cost_rows import row, table

    old = row(USE_CASE, date(2026, 12, 20)).model_copy(update={"schema_version": "aigp.console.usage-cost-daily.v1"})
    state = SimpleNamespace(usage_cost_daily=table(row(USE_CASE, date(2026, 11, 30)), row(USE_CASE, date(2026, 12, 1)),
                                                   row(USE_CASE, date(2026, 12, 22), runtime=None), old))
    cost = StateCostRows(state, today=lambda: date(2026, 12, 22))
    assert cost(USE_CASE) == Decimal("2.5") and cost.today(USE_CASE) == Decimal("1.0")  # v1 and November skipped
    later = StateCostRows(state, today=lambda: date(2026, 12, 23))
    assert later(USE_CASE) is None and later.today(USE_CASE) is None  # no row today: Unknown, never pauses


def test_an_unset_hub_violation_limit_is_unknown_and_never_pauses(console):
    console.state.control_sets.clear()
    [outcome] = trigger(console, violations=50)
    assert outcome.status == "unknown" and outcome.violations is None and not console.state.automatic_pauses
