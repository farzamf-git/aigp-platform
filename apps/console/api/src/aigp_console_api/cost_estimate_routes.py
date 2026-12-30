"""Read the rollup's records: the cost estimate of a use case, spoke or the AIGP platform (yesterday, month to date
and year to date), and a use case's daily Runtime activity (invocations, errors, latency, requests) for the Dashboard.

The rollup (cost_rollup) writes one v2 cost row per use case and UTC day (``cost_rows``; use_case_ref ``aigp`` is the
AIGP platform line, read for the ``hub`` scope). This route only sums them. A period with a missing day is Unknown,
with the days named; it is never a partial sum. A component Unknown on any day is Unknown for the period, never $0.
"""

from __future__ import annotations

from collections.abc import Callable
from datetime import UTC, date, datetime, time, timedelta
from decimal import Decimal
from typing import Annotated, Literal

from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import AwareDatetime, Field

from aigp.shared.contracts import ImmutableSchema
from aigp_console_api import cost_rows
from aigp_console_api.auth import ConsolePrincipal, resolve_principal
from aigp_console_api.control_sets import HubControlUnset, hub_control

Principal = Annotated[ConsolePrincipal, Depends(resolve_principal)]
LABEL = cost_rows.LABEL
PERIODS = ("yesterday", "mtd", "ytd")
ESTIMATE_START = "finops.estimate_start_date"
ACTIVITY_DAYS = 14  # the Dashboard's daily activity chart: the 14 UTC days ending yesterday
ACTIVITY_LABEL = "Daily rollup of Runtime metrics and spans · as of {day} 02:00 UTC"


class CostEstimatePeriod(ImmutableSchema):
    """One period's sums; every amount is None when the period is Unknown."""
    period: Literal["yesterday", "mtd", "ytd"]
    start: date
    end: date
    status: Literal["estimated", "unknown"]
    total_usd: Decimal | None = None  # the sum of the known components
    # By cost component (model, runtime, gateway, ...); None when any day lacks it, so a known part shows anyway.
    components: dict[str, Decimal | None] = Field(default_factory=dict)
    unknown: tuple[str, ...] = ()  # the components Unknown on any day of the period
    # "<use_case_ref> <YYYY-MM-DD>" for each day with no record or an Unknown total.
    missing: tuple[str, ...] = Field(default=(), max_length=20_000)
    reason: str | None = None


class CostEstimateRead(ImmutableSchema):
    """The estimate of one scope; a spoke sums its use cases, the hub scope is the AIGP platform line."""
    scope_ref: str = Field(min_length=1, max_length=512)
    spoke_ref: str | None = None  # a use case's spoke, from the registry or its records
    use_case_refs: tuple[str, ...] = ()
    as_of: AwareDatetime | None = None
    label: str | None = None
    periods: tuple[CostEstimatePeriod, ...] = ()
    reason: str | None = None


def _members(state, scope_ref: str, records) -> tuple[str, ...]:
    if scope_ref == "hub":
        return (cost_rows.PLATFORM_REF,)
    if scope_ref.startswith("use-case:"):
        return (scope_ref,)
    registered = {record.use_case.use_case_ref for record in state.use_cases.values()
                  if record.use_case.spoke_ref == scope_ref}
    return tuple(sorted(registered | {record.use_case_ref for record in records if record.spoke_ref == scope_ref}))


def _period(name: str, start: date, end: date, members, by_key) -> CostEstimatePeriod:
    if start > end:  # the period ends before counting starts: nothing is computed or shown
        return CostEstimatePeriod(period=name, start=start, end=end, status="unknown",
                                  reason=f"Unknown: counting starts {start.isoformat()}.")
    days = [start + timedelta(days=offset) for offset in range((end - start).days + 1)]
    found = [(f"{ref} {day.isoformat()}", by_key.get(f"{ref}#{day.isoformat()}")) for ref in members for day in days]
    missing = tuple(label for label, record in found if record is None)
    names = sorted({str(name) for _label, record in found if record is not None for name in record.components})
    parts = {name: None if missing or any(record.components.get(name) is None for _label, record in found)
             else sum(record.components[name] for _label, record in found) for name in names}
    unknown = tuple(name for name, value in parts.items() if value is None)
    if not members or missing:
        reason = "No use case in this scope." if not members else (
            f"Unknown: {len(missing)} use-case days have no cost row.")
        return CostEstimatePeriod(period=name, start=start, end=end, status="unknown", missing=missing, reason=reason,
                                  components=parts, unknown=unknown)
    return CostEstimatePeriod(period=name, start=start, end=end, status="estimated", components=parts,
                              unknown=unknown, total_usd=sum((record.total_usd for _label, record in found),
                                                             Decimal(0)))


def _rollup_run(day: date) -> datetime:
    """The activity rollup for UTC day D runs at D+1 02:00 UTC, so that is when its record is as of."""
    return datetime.combine(day + timedelta(days=1), time(2, tzinfo=UTC))


def estimate_start(state) -> date:
    """The first UTC day the estimate counts (hub control ``finops.estimate_start_date``); earlier days are never
    computed or shown."""
    return date.fromisoformat(str(hub_control(state, ESTIMATE_START)))


def cost_estimate(state, scope_ref: str, today: date) -> CostEstimateRead:
    """Sum the daily records of a scope for the three periods ending yesterday (UTC)."""
    try:
        counted_from = estimate_start(state)
    except (HubControlUnset, ValueError) as error:
        return CostEstimateRead(scope_ref=scope_ref, reason=f"Unknown: {error}")
    # shortcut: reads the whole usage-cost-daily partition; query by sk prefix when it grows past a few thousand.
    all_records = cost_rows.rows(state)
    members = _members(state, scope_ref, all_records)
    mine = [record for record in all_records if record.use_case_ref in members and record.day >= counted_from]
    by_key = {f"{record.use_case_ref}#{record.day.isoformat()}": record for record in mine}
    yesterday = today - timedelta(days=1)
    # MTD and YTD sum from the estimate start when it is later (the UI labels them "since <start>")
    starts = tuple(max(day, counted_from) for day in (yesterday, yesterday.replace(day=1),
                                                       yesterday.replace(month=1, day=1)))
    record = state.use_cases.get(scope_ref.removeprefix("use-case:")) if scope_ref.startswith("use-case:") else None
    spoke_ref = record.use_case.spoke_ref if record is not None else next(
        (item.spoke_ref for item in mine if item.spoke_ref), None)
    latest = cost_rows.as_of(mine)
    return CostEstimateRead(
        scope_ref=scope_ref, spoke_ref=spoke_ref if scope_ref.startswith("use-case:") else None,
        use_case_refs=members, as_of=latest, label=None if latest is None else LABEL,
        periods=tuple(_period(name, start, yesterday, members, by_key) for name, start in zip(PERIODS, starts)),
        reason=None if latest is not None else "Unknown: no estimate yet.")


class ActivityDay(ImmutableSchema):
    """One UTC day of a use case's activity; ``unknown`` (every value None) when the rollup wrote no record."""
    day: date
    status: Literal["recorded", "unknown"]
    invocations: int | None = None
    errors: int | None = None
    requests: int | None = None
    latency_p50_ms: Decimal | None = None
    latency_p90_ms: Decimal | None = None
    latency_avg_ms: Decimal | None = None
    guardrail_blocks: dict[str, int] | None = None  # by guardrail check; None: Unknown
    request_refusals: dict[str, int] | None = None  # by request limit; None: Unknown


class ActivityDailyRead(ImmutableSchema):
    """A use case's daily activity, oldest day first; a missing day is Unknown, never 0."""
    scope_ref: str = Field(min_length=1, max_length=512)
    as_of: AwareDatetime | None = None
    label: str | None = None
    days: tuple[ActivityDay, ...] = ()


def activity_daily(state, use_case_ref: str, today: date) -> ActivityDailyRead:
    """The ``ACTIVITY_DAYS`` UTC days ending yesterday from the rollup's activity records of one use case."""
    days = [today - timedelta(days=offset) for offset in range(ACTIVITY_DAYS, 0, -1)]
    found = {day: state.activity_daily.get(f"{use_case_ref}#{day.isoformat()}") for day in days}
    rows = tuple(ActivityDay(day=day, status="unknown") if record is None else ActivityDay(
        day=day, status="recorded", invocations=record.invocations, errors=record.errors, requests=record.requests,
        latency_p50_ms=record.latency_p50_ms, latency_p90_ms=record.latency_p90_ms,
        latency_avg_ms=record.latency_avg_ms, guardrail_blocks=record.guardrail_blocks,
        request_refusals=record.request_refusals) for day, record in found.items())
    latest = max((day for day, record in found.items() if record is not None), default=None)
    return ActivityDailyRead(scope_ref=use_case_ref, days=rows,
                             as_of=None if latest is None else _rollup_run(latest),
                             label=None if latest is None else ACTIVITY_LABEL.format(
                                 day=_rollup_run(latest).date().isoformat()))


class DeliveryDay(ImmutableSchema):
    """One UTC day of a use case's Build to Execute records: candidates submitted, Submit evidence with every check
    met (PASS), approvals, and passing live checks (the audit chain's ``onboarding.live``: deployed and live)."""
    day: date
    submitted: int
    checks_met: int
    approved: int
    deployed: int


class DeliveryDailyRead(ImmutableSchema):
    """A use case's ``ACTIVITY_DAYS`` UTC days ending yesterday, counted from the Console's own records."""
    scope_ref: str = Field(min_length=1, max_length=512)
    as_of: AwareDatetime
    days: tuple[DeliveryDay, ...]


def delivery_daily(state, use_case_ref: str, today: date) -> DeliveryDailyRead:
    """Count each audit record of the use case on its UTC day; a day with none is 0 (the chain is complete)."""
    from aigp_console_api import audit_chain
    from aigp_console_api.onboarding_contracts import LiveCheckOutcome

    days = [today - timedelta(days=offset) for offset in range(ACTIVITY_DAYS, 0, -1)]
    counts = {day: dict.fromkeys(("submitted", "checks_met", "approved", "deployed"), 0) for day in days}

    def add(key: str, at: datetime) -> None:
        if (day := at.astimezone(UTC).date()) in counts:
            counts[day][key] += 1

    # The audit chain outlives a use-case delete; the candidate, evidence and approval tables do not. It has no Submit
    # record, so each approval counts its candidate as submitted, and as checks met when every check row is PASS.
    for record in audit_chain.chain(state, use_case_ref).records:
        if record.action == "onboarding.live":
            add("deployed", record.recorded_at)
        elif record.action == "settings.approve":
            rows = ((audit_chain.payload(state, record) or {}).get("check") or {}).get("rows") or ()
            add("submitted", record.recorded_at)
            if rows and all(row.get("outcome") == LiveCheckOutcome.PASS for row in rows):
                add("checks_met", record.recorded_at)
            add("approved", record.recorded_at)
    return DeliveryDailyRead(scope_ref=use_case_ref, as_of=datetime.combine(today, time(0, tzinfo=UTC)),
                             days=tuple(DeliveryDay(day=day, **counts[day]) for day in days))


def cost_estimate_router(state, authorize_scope, now: Callable[[], datetime] = lambda: datetime.now(UTC)) -> APIRouter:
    router = APIRouter(tags=["Execute"])

    @router.get("/v1/execute/cost-estimate", response_model=CostEstimateRead)
    def estimate(principal: Principal, scope_ref: str = Query(..., min_length=1, max_length=512)):
        if scope_ref != "hub" and not scope_ref.startswith(("use-case:", "spoke:")):
            raise HTTPException(422, "Name a use case (use-case:<id>), a spoke (spoke:<id>) or the hub (hub).")
        authorize_scope(principal, "execute:read", scope_ref)
        return cost_estimate(state, scope_ref, now().astimezone(UTC).date())

    @router.get("/v1/execute/activity-daily", response_model=ActivityDailyRead)
    def activity(principal: Principal, scope_ref: str = Query(..., min_length=1, max_length=512)):
        if not scope_ref.startswith("use-case:"):
            raise HTTPException(422, "Name a use case (use-case:<id>).")
        authorize_scope(principal, "execute:read", scope_ref)
        return activity_daily(state, scope_ref, now().astimezone(UTC).date())

    @router.get("/v1/execute/delivery-daily", response_model=DeliveryDailyRead)
    def delivery(principal: Principal, scope_ref: str = Query(..., min_length=1, max_length=512)):
        if not scope_ref.startswith("use-case:"):
            raise HTTPException(422, "Name a use case (use-case:<id>).")
        authorize_scope(principal, "execute:read", scope_ref)
        return delivery_daily(state, scope_ref, now().astimezone(UTC).date())

    return router


__all__ = ["ActivityDailyRead", "ActivityDay", "CostEstimatePeriod", "CostEstimateRead", "DeliveryDailyRead",
           "DeliveryDay", "activity_daily", "cost_estimate", "cost_estimate_router", "delivery_daily"]
