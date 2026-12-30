"""GET /v1/execute/cost (Controls in action YTD, MTD and As of): sums of the v2 cost rows, no AWS read."""
from __future__ import annotations

from datetime import UTC, date, datetime
from decimal import Decimal
from types import SimpleNamespace

from fastapi import FastAPI
from fastapi.testclient import TestClient

from aigp_console_api import live_read_routes
from apps.console.api.tests.support.cost_rows import row, table

HEADERS = {"X-AIGP-Actions": "*", "X-AIGP-Scopes": "*", "X-AIGP-Subject": "actor:test"}
REF = "use-case:a"


def get(monkeypatch, rows):
    monkeypatch.setenv("AIGP_CONSOLE_AUTH_MODE", "development")
    monkeypatch.setattr(live_read_routes, "_now", lambda: datetime(2026, 12, 30, 3, tzinfo=UTC))
    access = SimpleNamespace(authorize_scope=lambda *_: None)
    app = FastAPI()
    app.include_router(live_read_routes.live_read_router(SimpleNamespace(usage_cost_daily=table(*rows)), access, None,
                                                         targets=object(), usage=object(), native=object(), environ={}))
    return TestClient(app).get(f"/v1/execute/cost?use_case_ref={REF}", headers=HEADERS).json()


def test_mtd_and_ytd_sum_the_v2_rows_with_as_of_and_the_estimate_label(monkeypatch):
    late = datetime(2026, 12, 30, 2, tzinfo=UTC)
    body = get(monkeypatch, [row(REF, date(2026, 11, 3)), row(REF, date(2026, 12, 1)),
                             row(REF, date(2026, 12, 30), computed_at=late), row("use-case:b", date(2026, 12, 1)),
                             row(REF, date(2025, 12, 31))])
    [item] = body["items"]
    assert body["source_ref"] == "cost-rollup" and item["status"] == "available"
    assert (Decimal(item["month_to_date"]), Decimal(item["year_to_date"])) == (Decimal(3), Decimal("4.5"))
    assert item["as_of"] == "2026-12-30T02:00:00Z" and item["label"] == "estimate, list price"


def test_no_row_this_month_is_unknown_never_zero(monkeypatch):
    [item] = get(monkeypatch, [row(REF, date(2026, 11, 3))])["items"]
    assert item["status"] == "unavailable" and item["month_to_date"] is None and "no cost row" in item["reason"]
