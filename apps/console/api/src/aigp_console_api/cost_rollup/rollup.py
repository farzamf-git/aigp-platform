"""The hourly rollup: for each approved use case and the AIGP platform line, price today (rewritten every run) and
each earlier day (up to 7 back) whose record is not closed, by component (model, Runtime, Gateway, Memory, Policy,
guardrail, Lambda, logs) at AWS Price List prices, and write one ``UsageCostRecord``; and read the
Runtime's invocations, errors, latency and Invoke spans and write one ``ActivityDailyRecord``; and judge the last 24
hours of the Runtime's invocations and errors into one ``HealthProjection`` per use case (healthy, degraded, unknown).

Reads are ports (plain callables) so the logic runs on fakes; ``providers/aws/cost_rollup_trigger.py`` wires AWS.
A read with no answer or a missing price is Unknown (None) and stays Unknown in the record, never 0.
"""

from __future__ import annotations

from collections.abc import Callable, Iterable
from dataclasses import dataclass, field
from datetime import UTC, date, datetime, time, timedelta
from decimal import Decimal
from enum import Enum
from typing import Protocol

from aigp.governance.health.contracts.models import HealthStatus
from aigp_console_api.contracts import HealthProjection
from aigp_console_api.cost_rollup.contracts import (
    ActivityDailyRecord,
    CostComponent,
    UsageCostRecord,
)

BACKFILL_DAYS = 7  # yesterday plus up to six earlier days without a record
PLATFORM_REF = "aigp"  # the AIGP platform line: its own stacks and the AgentCore spans no use case called
TOKEN_TYPES = ("input", "output", "cache_read", "cache_write")
HEALTH_WINDOW = timedelta(hours=24)
HEALTH_TTL = timedelta(hours=26)  # a day plus 2 hours: a missed run shows as expired
# Price List rows (service code, usage type without its region prefix) the rollup prices per unit.
POLICY_PRICE = ("AmazonBedrockAgentCore", "Policy:Consumption-based:Authorization-API-Invocations")
GUARDRAIL_SERVICE = "AmazonBedrock"  # usage type GuardrailChecks-<kind>CheckUnitsConsumed, USD per text unit
LAMBDA_SERVICE = "AWSLambda"  # usage types Lambda-GB-Second[-ARM] and Request[-ARM]
LOGS_SERVICE = "AmazonCloudWatch"  # usage type DataProcessing-Bytes, USD per GB ingested
SPAN_COMPONENTS = (("AgentCore.Runtime", CostComponent.runtime), ("AgentCore.Gateway", CostComponent.gateway),
                   ("AgentCore.Memory", CostComponent.memory))


@dataclass(frozen=True, slots=True)
class UseCaseMeter:
    """What the rollup measures for one approved use case (or the AIGP line, ``use_case_ref`` "aigp").
    ``profile_arn``: its application inference profile (the modelId in its invocation logs); ``runtime_arn``: its
    AgentCore Runtime, which owns its priced spans; ``model_id``: the model its route names. ``fallback_profile_arn``
    and ``fallback_model_id``: its own fallback profile on the route and the model that profile copies; None: no
    fallback. ``functions`` and ``log_groups``: the Lambda functions and log groups of its stacks
    (ListStackResources)."""
    use_case_ref: str
    model_id: str | None
    profile_arn: str | None
    runtime_arn: str | None
    fallback_profile_arn: str | None = None
    fallback_model_id: str | None = None
    spoke_ref: str | None = None
    application_ref: str | None = None  # the use case's application scope, where its health reading is listed
    gateway_client_id: str | None = None  # the use case's Gateway client, as the size check logs it
    functions: tuple[str, ...] = ()
    log_groups: tuple[str, ...] = ()


@dataclass(slots=True)
class RollupReport:
    """What one run wrote and could not do; the handler fails when anything failed."""
    written: list[str] = field(default_factory=list)
    failed: list[str] = field(default_factory=list)

    def as_json(self) -> dict:
        return {"written": self.written, "failed": self.failed}


class LogData(Enum):
    """``NO_LOG_DATA``: the window ends before the invocation log group's first record (logging was not on yet), so
    the day's model cost is Unknown; the record is written and the run is not failed."""
    NO_LOG_DATA = "no-log-data"


NO_LOG_DATA = LogData.NO_LOG_DATA


class Prices(Protocol):
    """List prices from the AWS Price List; None when the row is missing (that component is Unknown, never 0)."""

    def unit(self, service_code: str, usage_type: str) -> Decimal | None:
        """USD per Price List unit of ``usage_type`` (without its region prefix)."""

    def model(self, model_id: str, token_type: str) -> Decimal | None:
        """USD per token of ``token_type`` (one of TOKEN_TYPES) for ``model_id``."""


# Ports. spans(start, end) -> [(span name, resource id, calling resource id, USD, span count)] of the priced
# AgentCore spans in the window, None when the query gives no answer.
# tokens(start, end) -> {modelId: {token type: count}}, None when the query gives no answer, NO_LOG_DATA when the
# window ends before logging began.
# usage(names, start, end) -> {Price List usage type: quantity} for Lambda functions or log groups, None: no answer.
# guards(use_case_ref) -> the guardrail kinds its rules check on each model call (none when guardrails are off).
# closed(use_case_ref, days) -> the days among ``days`` whose v2 record is closed. put(record) writes one.
SpanRow = tuple[str, str, str, Decimal, int]
SpansRead = Callable[[datetime, datetime], list[SpanRow] | None]
TokensRead = Callable[[datetime, datetime], dict[str, dict[str, int]] | LogData | None]
UsageRead = Callable[[tuple[str, ...], datetime, datetime], dict[str, Decimal] | None]
GuardKinds = Callable[[str], tuple[str, ...]]
ExistingDays = Callable[[str, list[date]], set[date]]
PutRecord = Callable[[UsageCostRecord], None]
# activity(runtime_arn, start, end) -> {invocations, errors, p50, p90, avg}, each None when CloudWatch has no datapoint.
# requests(start, end) -> {runtime id: Invoke span count} for the window, None when the query gives no answer.
ActivityRead = Callable[[str, datetime, datetime], dict[str, Decimal | None]]
RequestsRead = Callable[[datetime, datetime], dict[str, int] | None]
PutActivity = Callable[[ActivityDailyRecord], None]
# One day of control refusals for every use case: (determining policy ids, count) of Gateway DENY decisions and
# (client, limit, count) of size-check 413s; either None when its query gave no answer.
ControlRows = tuple[list[tuple[tuple[str, ...], int]] | None, list[tuple[str, str, int]] | None]
ControlsRead = Callable[[datetime, datetime], ControlRows]
# thresholds(use_case_ref) -> (error rate % above which the Runtime is degraded, invocations needed to judge it).
Thresholds = Callable[[str], tuple[Decimal, int]]
PutHealth = Callable[[HealthProjection], None]


def window(day: date) -> tuple[datetime, datetime]:
    """The UTC day ``day`` 00:00 to ``day + 1`` 00:00."""
    start = datetime.combine(day, time(0), tzinfo=UTC)
    return start, start + timedelta(days=1)


def candidate_days(now: datetime, start: date) -> list[date]:
    """Yesterday (UTC) first, then up to ``BACKFILL_DAYS - 1`` earlier days, none before ``start`` (the hub's
    finops.estimate_start_date: earlier days are never computed)."""
    today = now.astimezone(UTC).date()
    return [day for day in (today - timedelta(days=offset) for offset in range(1, BACKFILL_DAYS + 1)) if day >= start]


def cost_days(now: datetime, start: date) -> list[date]:
    """Today (UTC, rewritten every run) and the ``candidate_days`` before it."""
    today = now.astimezone(UTC).date()
    return [day for day in [today] if day >= start] + candidate_days(now, start)


def _priced(pairs: Iterable[tuple[Decimal | int, Decimal | None]]) -> Decimal | None:
    """Sum of quantity x unit price; None when a used quantity has no price (no use needs no price)."""
    total = Decimal(0)
    for quantity, price in pairs:
        if quantity:
            if price is None:
                return None
            total += Decimal(quantity) * price
    return total


def _owner(meters: list[UseCaseMeter], resource: str) -> str:
    """The use case whose Runtime ARN prefixes ``resource``; the AIGP line when none does (no calling runtime)."""
    return next((meter.use_case_ref for meter in meters if meter.runtime_arn and resource
                 and resource.startswith(meter.runtime_arn)), PLATFORM_REF)


def allocate(meters: list[UseCaseMeter], rows: list[SpanRow]) -> tuple[dict[str, dict], dict[str, int]]:
    """Span USD by owner and component, and each owner's priced Gateway calls. A Runtime span belongs to the Runtime
    it reports on; a Gateway or Memory span to its calling Runtime. shortcut: other priced span names are not
    counted; add them here when AgentCore prices more span types."""
    usd: dict[str, dict] = {}
    calls: dict[str, int] = {}
    for name, resource, caller, cost, count in rows:
        component = next((part for prefix, part in SPAN_COMPONENTS if name.startswith(prefix)), None)
        if component is None:
            continue
        owner = _owner(meters, resource if component is CostComponent.runtime else caller)
        parts = usd.setdefault(owner, {})
        parts[component] = parts.get(component, Decimal(0)) + cost
        if component is CostComponent.gateway:
            calls[owner] = calls.get(owner, 0) + count
    return usd, calls


def price_day(meter: UseCaseMeter, day: date, end: datetime, *, spans: tuple[dict, dict],
              tokens: dict[str, dict[str, int]] | None, lambdas: dict[str, Decimal] | None,
              logs: dict[str, Decimal] | None, guards: tuple[str, ...], prices: Prices,
              now: datetime) -> UsageCostRecord:
    """One day's record for ``meter`` up to ``end``; a component with no answer or no price is Unknown."""
    usd, calls = spans
    gateway_calls = calls.get(meter.use_case_ref, 0)
    components: dict[CostComponent, Decimal | None] = {
        part: usd.get(meter.use_case_ref, {}).get(part, Decimal(0)) for _prefix, part in SPAN_COMPONENTS}
    components[CostComponent.policy] = _priced([(gateway_calls, prices.unit(*POLICY_PRICE))])
    if meter.use_case_ref != PLATFORM_REF:
        # shortcut: one text unit per checked call and every priced Gateway call counted as a model call; read the
        # request size and the target when the guardrail cost matters at that precision.
        components[CostComponent.guardrail] = _priced(
            (gateway_calls, prices.unit(GUARDRAIL_SERVICE, f"GuardrailChecks-{kind}CheckUnitsConsumed"))
            for kind in guards)
        model = None
        if tokens is not None and meter.profile_arn and meter.model_id:
            routes = [(meter.profile_arn, meter.model_id)]
            if meter.fallback_profile_arn and meter.fallback_model_id:
                routes.append((meter.fallback_profile_arn, meter.fallback_model_id))
            model = _priced((tokens.get(profile, {}).get(kind, 0), prices.model(model_id, kind))
                            for profile, model_id in routes for kind in TOKEN_TYPES)
            # an unpriced route is Unknown only when it was used; a priced 0 stays 0
        components[CostComponent.model] = model
    components[CostComponent.lambda_] = None if lambdas is None else _priced(
        (quantity, prices.unit(LAMBDA_SERVICE, usage)) for usage, quantity in lambdas.items())
    components[CostComponent.logs] = None if logs is None else _priced(
        (quantity, prices.unit(LOGS_SERVICE, usage)) for usage, quantity in logs.items())
    start, _ = window(day)
    unknown = [part for part, value in components.items() if value is None]
    return UsageCostRecord(
        use_case_ref=meter.use_case_ref, spoke_ref=meter.spoke_ref, day=day, window_start=start, window_end=end,
        components=components, total_usd=sum((value for value in components.values() if value is not None),
                                              Decimal(0)),
        unknown=unknown, computed_at=now)


def run(meters: Iterable[UseCaseMeter], *, spans: SpansRead, tokens: TokensRead, lambdas: UsageRead, logs: UsageRead,
        guards: GuardKinds, closed: ExistingDays, put: PutRecord, prices: Prices, now: datetime,
        start: date) -> RollupReport:
    """Rewrite today's record of every meter and every earlier day (up to ``BACKFILL_DAYS``) that is not closed.
    The span and token queries run once per day for every meter; one fault never stops the others."""
    report = RollupReport()
    meters = sorted(meters, key=lambda item: item.use_case_ref)
    days = cost_days(now, start)
    open_days: dict[str, list[date]] = {}
    for meter in meters:
        try:
            done = closed(meter.use_case_ref, days)
        except Exception as error:  # cannot tell which days are closed: write none for this meter
            report.failed.append(f"{meter.use_case_ref}: existing records unreadable: {error}")
            continue
        open_days[meter.use_case_ref] = [day for day in days if day not in done]
    for day in days:
        wanted = [meter for meter in meters if day in open_days.get(meter.use_case_ref, ())]
        if not wanted:
            continue
        begin, end = window(day)
        end = min(end, now)
        span_rows, token_rows = spans(begin, end), tokens(begin, end)
        if span_rows is None or token_rows is None:  # no answer: write nothing, so the next run retries the day
            report.failed.append(f"{day.isoformat()}: the span or invocation log query gave no answer")
            continue
        allocation = allocate(meters, span_rows)
        for meter in wanted:
            label = f"{meter.use_case_ref}#{day.isoformat()}"
            try:
                put(price_day(meter, day, end, spans=allocation,
                              tokens=None if token_rows is NO_LOG_DATA else token_rows,
                              lambdas=lambdas(meter.functions, begin, end), logs=logs(meter.log_groups, begin, end),
                              guards=guards(meter.use_case_ref) if meter.use_case_ref != PLATFORM_REF else (),
                              prices=prices, now=now))
                report.written.append(label)
            except Exception as error:
                report.failed.append(f"{label}: {type(error).__name__}: {error}")
    return report


def guardrail_blocks(use_case_ref: str, rows) -> dict[str, int] | None:
    """Denials a guardrail rule of the use case determined, by check. A policy id is ``<name>-<suffix>``
    (CreatePolicy's policyArn), the name ``native_settings.policy_name``'s, on an engine ``<name>_<engine tag>``."""
    from aigp_console_api.native_settings import (  # lazy: the renderer's names
        GUARDRAIL_FIELDS,
        policy_name,
    )

    if rows is None:
        return None
    scope = use_case_ref.removeprefix("use-case:")
    names = {kind: policy_name("use-case", scope, f"guard_in_{kind.lower()}") for kind, _ in GUARDRAIL_FIELDS.values()}
    return {kind: sum(count for ids, count in rows if any(item == name or item.startswith((f"{name}-", f"{name}_")) for item in ids))
            for kind, name in names.items()}


def request_refusals(client_id: str | None, rows) -> dict[str, int] | None:
    """The size check's 413 refusals of the use case's client, by limit; None when unknown."""
    if rows is None or client_id is None:
        return None
    found: dict[str, int] = {}
    for client, limit, count in rows:
        if client == client_id:
            found[limit] = found.get(limit, 0) + count
    return found


def activity_day(meter: UseCaseMeter, day: date, requests: dict[str, int], metrics: dict[str, Decimal | None],
                 now: datetime, controls: ControlRows = (None, None)) -> ActivityDailyRecord:
    """One day's activity record; a statistic CloudWatch or the span query did not answer stays None."""
    start, end = window(day)
    runtime_id = meter.runtime_arn.rsplit("/", 1)[-1] if meter.runtime_arn else None

    def count(key: str) -> int | None:
        return None if metrics.get(key) is None else int(metrics[key])

    return ActivityDailyRecord(
        use_case_ref=meter.use_case_ref, spoke_ref=meter.spoke_ref, day=day, window_start=start, window_end=end,
        runtime_arn=meter.runtime_arn, invocations=count("invocations"), errors=count("errors"),
        # a day of spans with no row for this Runtime is no reading, not 0 requests
        requests=requests.get(runtime_id) if runtime_id else None,
        latency_p50_ms=metrics.get("p50"), latency_p90_ms=metrics.get("p90"), latency_avg_ms=metrics.get("avg"),
        guardrail_blocks=guardrail_blocks(meter.use_case_ref, controls[0]),
        request_refusals=request_refusals(meter.gateway_client_id, controls[1]), computed_at=now)


def run_activity(meters: Iterable[UseCaseMeter], *, activity: ActivityRead, requests: RequestsRead,
                 existing: ExistingDays, put: PutActivity, now: datetime, start: date,
                 controls: ControlsRead | None = None) -> RollupReport:
    """Write every missing (use case, day) activity record of the last ``BACKFILL_DAYS`` days. A control query with
    no answer leaves its counts Unknown on that day's record (the activity itself is still written)."""
    report = RollupReport()
    days = candidate_days(now, start)
    request_cache: dict[date, dict[str, int] | None] = {}
    control_cache: dict[date, ControlRows] = {}
    for meter in sorted(meters, key=lambda item: item.use_case_ref):
        if meter.runtime_arn is None:
            report.failed.append(f"{meter.use_case_ref}: activity: its stack outputs no RuntimeArn")
            continue
        try:
            present = existing(meter.use_case_ref, days)
        except Exception as error:
            report.failed.append(f"{meter.use_case_ref}: activity records unreadable: {error}")
            continue
        for day in (day for day in days if day not in present):
            label = f"{meter.use_case_ref}#{day.isoformat()}"
            try:
                start, end = window(day)
                if day not in request_cache:  # one Logs Insights query per day for every use case
                    request_cache[day] = requests(start, end)
                if request_cache[day] is None:  # no answer: write nothing, so the next run retries the day
                    report.failed.append(f"{label}: activity: the span query gave no answer")
                    continue
                if day not in control_cache:
                    control_cache[day] = controls(start, end) if controls else (None, None)
                put(activity_day(meter, day, request_cache[day], activity(meter.runtime_arn, start, end), now,
                                 control_cache[day]))
                report.written.append(f"activity {label}")
            except Exception as error:
                report.failed.append(f"{label}: activity: {type(error).__name__}: {error}")
    return report


def health_reading(meter: UseCaseMeter, metrics: dict[str, Decimal | None], thresholds: tuple[Decimal, int],
                   now: datetime) -> HealthProjection:
    """The Runtime's health over the last 24 hours: no datapoint or too few invocations is unknown (no reading is
    not healthy), an error rate above the maximum is degraded, otherwise healthy."""
    error_max, minimum = thresholds
    invocations, errors = metrics.get("invocations"), metrics.get("errors")
    rate = None if invocations is None or errors is None else (
        Decimal(0) if invocations == 0 else Decimal(errors) * 100 / Decimal(invocations))
    if rate is None:
        status, reason = HealthStatus.UNKNOWN, "no-metric-datapoint"
    elif invocations < minimum:
        status, reason = HealthStatus.UNKNOWN, "below-minimum-invocations"
    elif rate > Decimal(str(error_max)):
        status, reason = HealthStatus.DEGRADED, f"error-rate-{rate:.1f}pct-over-{error_max}pct"
    else:
        status, reason = HealthStatus.HEALTHY, f"error-rate-{rate:.1f}pct"
    return HealthProjection(
        component_ref=f"agentcore-runtime:{meter.runtime_arn.rsplit('/', 1)[-1]}", scope_ref=meter.application_ref,
        status=status.value, reason_codes=(reason,), observed_at=now, expires_at=now + HEALTH_TTL,
        facets={"invocations": "unknown" if invocations is None else str(int(invocations)),
                "errors": "unknown" if errors is None else str(int(errors)),
                "error_rate_pct": "unknown" if rate is None else f"{rate:.1f}", "window": "24h"})


def run_health(meters: Iterable[UseCaseMeter], *, activity: ActivityRead, thresholds: Thresholds, put: PutHealth,
               now: datetime) -> RollupReport:
    """Write one health reading per use case with a Runtime, over the 24 hours before ``now``."""
    report = RollupReport()
    for meter in sorted(meters, key=lambda item: item.use_case_ref):
        if meter.runtime_arn is None or meter.application_ref is None:
            report.failed.append(f"{meter.use_case_ref}: health: no RuntimeArn output or no application scope")
            continue
        try:
            reading = health_reading(meter, activity(meter.runtime_arn, now - HEALTH_WINDOW, now),
                                     thresholds(meter.use_case_ref), now)
            put(reading)
            report.written.append(f"health {meter.use_case_ref} {reading.status}")
        except Exception as error:
            report.failed.append(f"{meter.use_case_ref}: health: {type(error).__name__}: {error}")
    return report


__all__ = ["BACKFILL_DAYS", "HEALTH_TTL", "NO_LOG_DATA", "PLATFORM_REF", "TOKEN_TYPES", "LogData", "Prices",
           "RollupReport", "UseCaseMeter", "activity_day", "allocate", "candidate_days", "cost_days", "health_reading",
           "price_day", "run", "run_activity", "run_health", "window"]
