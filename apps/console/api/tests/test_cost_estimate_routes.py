"""Cost estimate route over v2 cost rows: period sums, Unknown on a missing day, the spoke sum and the AIGP line."""
from __future__ import annotations

from datetime import UTC, date, datetime, time, timedelta
from decimal import Decimal
from types import SimpleNamespace

from fastapi import FastAPI
from fastapi.testclient import TestClient

from aigp_console_api.cost_estimate_routes import ESTIMATE_START, cost_estimate_router
from apps.console.api.tests.support.cost_rows import row
from apps.console.api.tests.support.hub_head import seed_console_hub

HEADERS = {"X-AIGP-Actions": "*", "X-AIGP-Scopes": "*", "X-AIGP-Subject": "actor:test"}
NOW = datetime(2026, 12, 25, 3, tzinfo=UTC)  # yesterday is 24 Dec


def record(ref: str, day: date, total: str = "1.5", spoke: str | None = None):
    """A v2 row: model 1.0 and runtime the rest of ``total``."""
    return row(ref, day, model="1.0", runtime=str(Decimal(total) - 1), spoke=spoke)


def days(first: date, last: date):
    return [first + timedelta(days=offset) for offset in range((last - first).days + 1)]


def client(monkeypatch, records, use_cases=None, start=date(2026, 1, 1)):
    monkeypatch.setenv("AIGP_CONSOLE_AUTH_MODE", "development")
    state = SimpleNamespace(usage_cost_daily={f"{item.use_case_ref}#{item.day.isoformat()}": item for item in records},
                            use_cases=use_cases or {}, control_sets={})
    seed_console_hub(state, [ESTIMATE_START])[ESTIMATE_START] = start.isoformat()  # the same dict the head holds
    calls = []
    app = FastAPI()
    app.include_router(cost_estimate_router(state, lambda principal, action, scope: calls.append((action, scope)),
                                            now=lambda: NOW))
    return TestClient(app), calls


def periods(body):
    return {item["period"]: item for item in body["periods"]}


def test_use_case_sums_yesterday_mtd_and_ytd_with_the_as_of_label(monkeypatch):
    records = [record("use-case:a", day) for day in days(date(2026, 1, 1), date(2026, 12, 24))]
    api, calls = client(monkeypatch, records)
    body = api.get("/v1/execute/cost-estimate?scope_ref=use-case:a", headers=HEADERS).json()
    found = periods(body)
    assert calls == [("execute:read", "use-case:a")]
    assert (found["yesterday"]["status"], Decimal(found["yesterday"]["total_usd"])) == ("estimated", Decimal("1.5"))
    assert Decimal(found["mtd"]["total_usd"]) == Decimal("1.5") * 24
    assert Decimal(found["ytd"]["total_usd"]) == Decimal("1.5") * 358
    assert {name: Decimal(value) for name, value in found["mtd"]["components"].items()} == {
        "model": Decimal(24), "runtime": Decimal(12)}
    assert body["as_of"] == "2026-12-24T23:00:00Z"  # the latest computed_at
    assert body["label"] == "estimate, list price"


def test_a_missing_day_makes_the_period_unknown_never_a_partial_sum(monkeypatch):
    records = [record("use-case:a", day) for day in days(date(2026, 12, 1), date(2026, 12, 24))
               if day not in (date(2026, 12, 10), date(2026, 12, 24))]
    found = periods(client(monkeypatch, records)[0].get("/v1/execute/cost-estimate?scope_ref=use-case:a",
                                                        headers=HEADERS).json())
    assert found["yesterday"]["status"] == "unknown" and found["yesterday"]["total_usd"] is None
    assert found["mtd"]["status"] == "unknown" and found["mtd"]["total_usd"] is None
    assert found["mtd"]["missing"] == ["use-case:a 2026-12-10", "use-case:a 2026-12-24"]
    assert found["ytd"]["status"] == "unknown" and "use-case:a 2026-01-01" in found["ytd"]["missing"]


def test_an_unknown_component_is_unknown_never_zero_and_the_total_sums_the_known(monkeypatch):
    found = periods(client(monkeypatch, [row("use-case:a", date(2026, 12, 24), runtime=None)])[0].get(
        "/v1/execute/cost-estimate?scope_ref=use-case:a", headers=HEADERS).json())
    yesterday = found["yesterday"]
    assert yesterday["status"] == "estimated" and Decimal(yesterday["total_usd"]) == Decimal("1.0")
    assert yesterday["components"]["runtime"] is None and yesterday["unknown"] == ["runtime"]


def test_spoke_sums_its_use_cases_from_the_registry_and_the_records(monkeypatch):
    month = days(date(2026, 12, 1), date(2026, 12, 24))
    records = [record("use-case:a", day, "1") for day in month] + [
        record("use-case:b", day, "2", spoke="spoke:retail") for day in month]
    registry = {"a": SimpleNamespace(use_case=SimpleNamespace(use_case_ref="use-case:a", spoke_ref="spoke:retail"))}
    api, _calls = client(monkeypatch, records, registry)
    body = api.get("/v1/execute/cost-estimate?scope_ref=spoke:retail", headers=HEADERS).json()
    assert body["use_case_refs"] == ["use-case:a", "use-case:b"]
    assert Decimal(periods(body)["mtd"]["total_usd"]) == Decimal(3 * 24)
    assert api.get("/v1/execute/cost-estimate?scope_ref=use-case:a", headers=HEADERS).json()["spoke_ref"] == "spoke:retail"


def test_hub_is_the_aigp_platform_line(monkeypatch):
    api, calls = client(monkeypatch, [record("use-case:a", date(2026, 12, 24)), record("aigp", date(2026, 12, 24), "3")])
    body = api.get("/v1/execute/cost-estimate?scope_ref=hub", headers=HEADERS).json()
    assert body["use_case_refs"] == ["aigp"] and Decimal(periods(body)["yesterday"]["total_usd"]) == Decimal(3)
    assert calls == [("execute:read", "hub")]
    assert api.get("/v1/execute/cost-estimate?scope_ref=application:x", headers=HEADERS).status_code == 422


def test_rows_that_are_not_v2_are_skipped(monkeypatch):
    old = record("use-case:a", date(2026, 12, 24)).model_copy(update={"schema_version": "aigp.console.usage-cost-daily.v1"})
    body = client(monkeypatch, [old])[0].get("/v1/execute/cost-estimate?scope_ref=use-case:a", headers=HEADERS).json()
    assert body["reason"] == "Unknown: no estimate yet."


def test_activity_daily_lists_14_days_and_a_day_without_a_record_is_unknown(monkeypatch):
    from aigp_console_api.cost_rollup.contracts import ActivityDailyRecord

    day = date(2026, 12, 23)
    start = datetime.combine(day, time(), tzinfo=UTC)
    activity = ActivityDailyRecord(
        use_case_ref="use-case:a", day=day, window_start=start, window_end=start + timedelta(days=1),
        runtime_arn=None, invocations=12, errors=0,
        requests=12, latency_p50_ms=Decimal("3298.9"), latency_p90_ms=Decimal("5733.9"), latency_avg_ms=None,
        computed_at=NOW)
    calls = []
    monkeypatch.setenv("AIGP_CONSOLE_AUTH_MODE", "development")
    app = FastAPI()
    app.include_router(cost_estimate_router(SimpleNamespace(activity_daily={activity.sort_key: activity}),
                                            lambda principal, action, scope: calls.append((action, scope)),
                                            now=lambda: NOW))
    body = TestClient(app).get("/v1/execute/activity-daily?scope_ref=use-case:a", headers=HEADERS).json()
    assert calls == [("execute:read", "use-case:a")]
    assert [row["day"] for row in body["days"]][0] == "2026-12-11" and body["days"][-1]["day"] == "2026-12-24"
    found = {row["day"]: row for row in body["days"]}
    assert found["2026-12-24"] == {"day": "2026-12-24", "status": "unknown", "invocations": None, "errors": None,
                                   "requests": None, "latency_p50_ms": None, "latency_p90_ms": None,
                                   "latency_avg_ms": None, "guardrail_blocks": None, "request_refusals": None}
    assert (found["2026-12-23"]["invocations"], found["2026-12-23"]["errors"]) == (12, 0)
    assert found["2026-12-23"]["latency_avg_ms"] is None
    assert body["label"] == "Daily rollup of Runtime metrics and spans · as of 2026-12-24 02:00 UTC"
    assert body["as_of"] == "2026-12-24T02:00:00Z"
    assert TestClient(app).get("/v1/execute/activity-daily?scope_ref=spoke:x", headers=HEADERS).status_code == 422


def test_the_rollup_counts_guardrail_blocks_and_refusals_of_each_use_case():
    """A guardrail denial counts for the use case whose guard rule determined it; a 413 for the use case's client."""
    from aigp_console_api.cost_rollup.rollup import UseCaseMeter, run_activity

    meters = [UseCaseMeter(use_case_ref=f"use-case:{name}", model_id="m", profile_arn=None,
                           runtime_arn=f"arn:aws:bedrock-agentcore:r:1:runtime/{name}-abc", gateway_client_id=f"c-{name}")
              for name in ("a", "b")]
    guards = [(("aigp_usecase_a_guard_in_promptattack-x1y2z3w4v5",), 3), ((), 9),
              (("aigp_usecase_b_guard_in_contentfilter-q1",), 2)]
    refusals = [("c-a", "request_bytes", 1), ("c-a", "documents", 2), ("c-other", "documents", 5)]
    written = []
    run_activity(meters, activity=lambda arn, start, end: {}, requests=lambda start, end: {}, existing=lambda ref, d: set(),
                 put=written.append, now=NOW, start=date(2026, 12, 24), controls=lambda start, end: (guards, refusals))
    found = {item.use_case_ref: item for item in written}
    assert found["use-case:a"].guardrail_blocks == {"PromptAttack": 3, "ContentFilter": 0}
    assert found["use-case:b"].guardrail_blocks == {"PromptAttack": 0, "ContentFilter": 2}
    assert found["use-case:a"].request_refusals == {"request_bytes": 1, "documents": 2}
    assert found["use-case:b"].request_refusals == {}


def test_the_estimate_counts_only_from_its_start_date(monkeypatch):
    """Owner 25 Dec: days before finops.estimate_start_date are never shown; MTD and YTD sum from it."""
    records = [record("use-case:a", day) for day in days(date(2026, 12, 1), date(2026, 12, 24))]
    api, _ = client(monkeypatch, records, start=date(2026, 12, 20))
    found = periods(api.get("/v1/execute/cost-estimate?scope_ref=use-case:a", headers=HEADERS).json())
    assert found["mtd"]["start"] == found["ytd"]["start"] == "2026-12-20"
    assert Decimal(found["mtd"]["total_usd"]) == Decimal(found["ytd"]["total_usd"]) == Decimal("1.5") * 5
    api, _ = client(monkeypatch, records, start=date(2026, 12, 25))  # today is the start: nothing counted yet
    found = periods(api.get("/v1/execute/cost-estimate?scope_ref=use-case:a", headers=HEADERS).json())
    assert {item["status"] for item in found.values()} == {"unknown"}
    assert "counting starts 2026-12-25" in found["mtd"]["reason"]


def test_health_reading_is_healthy_degraded_or_unknown_from_the_runtime_metrics():
    from aigp_console_api.cost_rollup.rollup import UseCaseMeter, health_reading

    meter = UseCaseMeter(use_case_ref="use-case:a", model_id="model-a", profile_arn=None,
                         runtime_arn="arn:aws:bedrock-agentcore:r:1:runtime/a-abc123", application_ref="application:a")
    limits = (Decimal(5), 10)
    healthy = health_reading(meter, {"invocations": Decimal(100), "errors": Decimal(2)}, limits, NOW)
    degraded = health_reading(meter, {"invocations": Decimal(100), "errors": Decimal(9)}, limits, NOW)
    few = health_reading(meter, {"invocations": Decimal(3), "errors": Decimal(0)}, limits, NOW)
    none = health_reading(meter, {"invocations": None, "errors": None}, limits, NOW)
    assert (healthy.status, healthy.reason_codes) == ("healthy", ("error-rate-2.0pct",))
    assert (degraded.status, degraded.reason_codes) == ("degraded", ("error-rate-9.0pct-over-5pct",))
    assert (few.status, few.reason_codes) == ("unknown", ("below-minimum-invocations",))
    assert (none.status, none.reason_codes) == ("unknown", ("no-metric-datapoint",))
    assert healthy.component_ref == "agentcore-runtime:a-abc123" and healthy.scope_ref == "application:a"
    assert healthy.expires_at == NOW + timedelta(hours=26)


def test_the_rollup_health_reading_is_listed_under_the_use_case_application_scope():
    from aigp_console_api import operations
    from aigp_console_api.contracts import ScopeRef
    from aigp_console_api.cost_rollup.rollup import UseCaseMeter, run_health
    from aigp_console_api.state import ConsoleState

    state, now = ConsoleState(), datetime.now(UTC)
    state.scopes["application:a"] = ScopeRef(scope_type="application", safe_ref="application:a", display_name="A",
                                            security_domain_ref="security-domain:a")
    meter = UseCaseMeter(use_case_ref="use-case:a", model_id="model-a", profile_arn=None,
                         runtime_arn="arn:aws:bedrock-agentcore:r:1:runtime/a-abc123", application_ref="application:a")
    report = run_health([meter], activity=lambda arn, start, end: {"invocations": Decimal(50), "errors": Decimal(5)},
                        thresholds=lambda ref: (Decimal(5), 10),
                        put=lambda reading: state.health.__setitem__(reading.component_ref, reading), now=now)
    assert report.failed == [] and report.written == ["health use-case:a degraded"]
    board = operations.dashboard(state, None, "health:read", lambda *args: True, [])
    assert [(item.component_ref, item.scope_ref, item.status) for item in board.health] == [
        ("agentcore-runtime:a-abc123", "application:a", "degraded")]


def test_the_web_workspace_environment_child_scope_selects_its_application_health():
    from aigp_console_api import operations
    from aigp_console_api.contracts import HealthProjection, ScopeRef
    from aigp_console_api.state import ConsoleState

    state, now, domain = ConsoleState(), datetime.now(UTC), "security-domain:a"
    state.scopes["application:a"] = ScopeRef(scope_type="application", safe_ref="application:a", display_name="A",
                                             security_domain_ref=domain)
    state.scopes["application-environment:a-demo"] = ScopeRef(
        scope_type="application", safe_ref="application-environment:a-demo", display_name="A in demo",
        parent_ref="application:a", environment="environment:demo", security_domain_ref=domain)
    state.health["agentcore-runtime:a-1"] = HealthProjection(
        component_ref="agentcore-runtime:a-1", scope_ref="application:a", status="healthy", facets={},
        observed_at=now, expires_at=now + timedelta(hours=26))
    board = operations.dashboard(state, None, "health:read", lambda *args: True, [], "application:a",
                                 "application-environment:a-demo")
    assert [item.component_ref for item in board.health] == ["agentcore-runtime:a-1"]
    other = operations.dashboard(state, None, "health:read", lambda *args: True, [], "application:b",
                                 "application-environment:a-demo")
    assert other.health == ()


def test_delivery_counts_come_from_the_audit_chain_so_a_use_case_delete_keeps_them():
    from aigp_console_api import audit_chain
    from aigp_console_api.cost_estimate_routes import delivery_daily
    from aigp_console_api.state import ConsoleState

    state, ref = ConsoleState(), "use-case:a"
    for outcome in ("PASS", "UNKNOWN"):
        audit_chain.append(state, scope_ref=ref, action="settings.approve", subject_ref="sha256:" + "b" * 64,
                           actor_ref="actor:a", payload={"check": {"rows": [{"outcome": outcome}]}})
    audit_chain.append(state, scope_ref=ref, action="onboarding.live", subject_ref="d", actor_ref="actor:a", payload={})
    assert not state.native_candidates and not state.native_approvals  # as after a delete
    today = datetime.now(UTC).date()
    last = delivery_daily(state, ref, today + timedelta(days=1)).days[-1]
    assert (last.day, last.submitted, last.checks_met, last.approved, last.deployed) == (today, 2, 1, 2, 1)
