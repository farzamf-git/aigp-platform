"""Execute live reads: cost, hub Gateway targets, rollbacks, and TPM/RPM usage (roadmap 2.G).

Every AWS read that fails returns the contract's "unavailable" form with the AWS error verbatim, never a zero. Cost
is the estimate the cost rollup writes to the Console state (``cost_rows``), not an AWS read.
Settings (hosted environment; nothing account-specific is hard-coded):

- the hub Gateway identifier: the active Gateway record (gateway_binding; locally ``AIGP_HUB_GATEWAY_ID``).
- ``AIGP_RATE_USAGE_NAMESPACE`` / ``AIGP_RATE_USAGE_DIMENSION``: the CloudWatch metrics ``Tokens`` and ``Requests``
  per use case of a use case on the interceptor path; unset reads as unavailable. A native use case (it has a native
  approval) reads the live Gateway rate-limit entries of its caller client and its requests from the Gateway spans.
"""
from __future__ import annotations

import os
from datetime import UTC, datetime, timedelta
from typing import Annotated

from fastapi import APIRouter, Depends, Query

from aigp_console_api import cost_rows, gateway_binding
from aigp_console_api.auth import ConsolePrincipal, resolve_principal
from aigp_console_api.control_sets import HUB, heads, in_effect
from aigp_console_api.native_wiring import CLIENT_KEY, approvals_from_state
from aigp_console_api.onboarding.use_case_binding import USE_CASE_TAG
from aigp_console_api.operations_contracts import (
    GatewayTargetRead,
    GatewayTargetView,
    RateUsage,
    RollbackRecord,
    UseCaseCost,
    UseCaseCostRead,
)
from aigp_console_api.providers.aws.live_reads import (
    GatewayTargetsReader,
    LiveReadUnavailable,
    RateUsageReader,
)
from aigp_console_api.providers.aws.native_agentcore import (
    agentcore_reads_from_environment,
    client_peak_requests_per_minute,
)
from aigp_console_api.providers.aws.request_controls import RPM, TPM, RequestControlInvalid, limit

Principal = Annotated[ConsolePrincipal, Depends(resolve_principal)]
UseCaseRef = Annotated[str, Query(min_length=1, max_length=512, pattern=r"\S")]
DEFAULT_COST_TAG = USE_CASE_TAG  # apps/console/infra/guard/tag-policy.json
ROLLBACK_KIND = "rollback"  # onboarding repository kind of RollbackRecord, per use-case scope (written by 3.L)
USAGE_WINDOW = timedelta(minutes=15)  # the busiest minute of the last 15 is the usage shown
TRACE_WINDOW = timedelta(hours=24)  # a Gateway span this recent shows tracing is on (the native metrics window)


def _now():
    return datetime.now(UTC)


def in_effect_rate_limits(state, use_case_ref: str) -> tuple[int | None, int | None]:
    """(TPM, RPM) in effect for the use case from the signed control store (hub, spoke, use case; 3.H1's
    ``rate.*`` fields, checked by ``request_controls.limit`` as the Gateway checks them). None: unset at every level.
    LookupError: unknown."""
    if heads(state).get(HUB) is None:
        raise LookupError("no hub control set is saved: the TPM/RPM limits are unknown")
    controls = in_effect(state, use_case_ref)
    try:
        return limit(controls, TPM), limit(controls, RPM)
    except RequestControlInvalid as error:
        raise LookupError(f"the TPM/RPM limits in effect are not positive whole numbers: {error}") from error


NATIVE_TPM_UNKNOWN = ("TPM used is unknown: the Gateway counts tokens only on inference targets and publishes no "
                      "per-client token count (no metric or span carries it)")


def native_rate_limits(rate_limits: dict[str, dict], client_id: str) -> tuple[int | None, int | None]:
    """(TPM, RPM) of the client from the live Gateway rate limits keyed on ``$.context.jwt.client_id`` alone: its own
    entry, else the ``*`` entry, per minute; the strictest across limits (every limit must pass). None: no entry.
    LookupError: a rate of 0 (the Gateway refuses every request: not a usable limit).
    shortcut: limits keyed on more than the client (target, user) are not read; add them when a use case declares one."""
    found: dict[str, list[int]] = {"tokens": [], "requests": []}
    for rate_limit in rate_limits.values():
        if list(rate_limit["dimension_keys"]) != [CLIENT_KEY]:
            continue
        for metric, values in found.items():
            entries = [entry for entry in rate_limit["entries"] if entry["metric"] == metric]
            entry = next((item for item in entries if list(item["values"]) == [client_id]), None) or next(
                (item for item in entries if list(item["values"]) == ["*"]), None)
            if entry is not None:
                values.append(entry["limit"] * 60 // entry["period_seconds"])
    tpm, rpm = min(found["tokens"], default=None), min(found["requests"], default=None)
    if 0 in (tpm, rpm):
        raise LookupError(f"the live Gateway rate limit for client {client_id} is 0: every request is refused")
    return tpm, rpm


def live_read_router(state, access, onboarding, *, targets=None, usage=None, native=None,
                     environ=None) -> APIRouter:
    """``targets``, ``usage`` and ``native`` (native_agentcore.AgentCoreReads) are the AWS readers; tests pass
    fakes, the app passes none."""
    environ = os.environ if environ is None else environ
    region = environ.get("AWS_REGION")
    targets = targets or GatewayTargetsReader(region=region)
    usage = usage or RateUsageReader(region=region)
    native = native or agentcore_reads_from_environment(environ)
    router = APIRouter(tags=["Execute"])

    def native_approved(use_case_ref: str):
        """The (approval, settings artifact) pairs of a native use case, oldest first; () on the interceptor path."""
        return approvals_from_state(state)(use_case_ref) if hasattr(state, "native_approvals") else ()

    def target_owners() -> dict[str, str]:
        """Gateway target name -> native use case, from each use case's newest approved settings artifact."""
        refs = {item.use_case_ref for item in getattr(state, "native_approvals", {}).values()}
        return {approved[-1][1].gateway_target.name: ref for ref in sorted(refs)
                if (approved := native_approved(ref)) and approved[-1][1].gateway_target is not None}

    def route_users() -> dict[str, tuple[str, ...]]:
        """Model route target name -> the native use cases whose newest approved settings call that route."""
        refs = {item.use_case_ref for item in getattr(state, "native_approvals", {}).values()}
        users: dict[str, tuple[str, ...]] = {}
        for ref in sorted(refs):
            if (approved := native_approved(ref)) and (route := approved[-1][1].model_route) is not None:
                users[route.target_name] = (*users.get(route.target_name, ()), ref)
        return users

    def native_usage(window: dict, use_case_ref: str) -> RateUsage:
        record = getattr(state, "use_cases", {}).get(use_case_ref.removeprefix("use-case:"))
        client_id = record.use_case.gateway_client_id if record else None
        if native is None or not client_id:
            return RateUsage(**window, status="unavailable", reason="the Gateway reads (AIGP_HUB_GATEWAY_ID, "
                             "AIGP_POLICY_ENGINE) or the use case's Gateway caller client are not set")
        try:
            tpm_limit, rpm_limit = native_rate_limits(native.rate_limits(), client_id)
            end = window["window_end"]
            rpm = client_peak_requests_per_minute(native.gateway_spans(window["window_start"], end), client_id)
            # No span in the (complete) window: 0 requests when the Gateway wrote spans in the last 24 hours (tracing
            # is on, so the empty window is no traffic); none then either: tracing may be off, unknown.
            idle = rpm is None and native.gateway_traced(end - TRACE_WINDOW, end)
        except (LookupError, LiveReadUnavailable) as error:
            return RateUsage(**window, status="unavailable", reason=str(error))
        hours, minutes = TRACE_WINDOW // timedelta(hours=1), USAGE_WINDOW // timedelta(minutes=1)
        if rpm is None and not idle:
            return RateUsage(**window, status="unavailable", reason=f"The Gateway wrote no span to aws/spans in the "
                             f"last {hours} hours: no traffic and tracing off look the same, so RPM used is unknown")
        reason = NATIVE_TPM_UNKNOWN + (f". No Gateway request in the last {minutes} minutes; the Gateway wrote spans "
                                       f"in the last {hours} hours, so tracing is on" if idle else "")
        return RateUsage(**window, rpm_used=rpm or 0, rpm_limit=rpm_limit, tpm_limit=tpm_limit, status="available",
                         reason=reason)

    @router.get("/v1/execute/cost", response_model=UseCaseCostRead)
    def use_case_cost(principal: Principal, use_case_ref: UseCaseRef):
        access.authorize_scope(principal, "execute:read", use_case_ref)
        observed = _now()
        today, found = observed.date(), cost_rows.rows(state, use_case_ref)
        month = cost_rows.total(found, today.replace(day=1), today)
        if month is None:  # no row this month: Unknown, never 0
            item = UseCaseCost(use_case_ref=use_case_ref, status="unavailable", observed_at=observed,
                               reason="no cost row this month yet: the cost rollup has not priced this use case")
        else:
            item = UseCaseCost(use_case_ref=use_case_ref, month_to_date=month, status="available",
                               year_to_date=cost_rows.total(found, today.replace(month=1, day=1), today),
                               as_of=cost_rows.as_of(found), observed_at=observed)
        return UseCaseCostRead(source_ref="cost-rollup", items=(item,), observed_at=observed)

    @router.get("/v1/execute/gateway-targets", response_model=GatewayTargetRead)
    def gateway_targets(principal: Principal):
        principal.require("execute:read")
        gateway_id, observed = gateway_binding.value(environ, "AIGP_HUB_GATEWAY_ID"), _now()
        if not gateway_id:
            return GatewayTargetRead(gateway_ref="hub-gateway", status="unavailable", observed_at=observed,
                                     reason="AIGP_HUB_GATEWAY_ID is not set: the hub Gateway is not wired")
        try:
            owners, users = target_owners(), route_users()
            views = tuple(GatewayTargetView(target_id=item["targetId"], name=item["name"], status=item["status"],
                                            use_case_ref=owners.get(item["name"]),
                                            route_use_case_refs=users.get(item["name"], ()),
                                            updated_at=item.get("updatedAt"))
                          for item in targets.targets(gateway_id))
        except LiveReadUnavailable as error:
            return GatewayTargetRead(gateway_ref=gateway_id, status="unavailable", reason=str(error),
                                     observed_at=observed)
        return GatewayTargetRead(gateway_ref=gateway_id, status="available", targets=views, observed_at=observed)

    @router.get("/v1/execute/rollbacks", response_model=list[RollbackRecord])
    def rollbacks(principal: Principal):
        principal.require("execute:read")
        records = [record for ref in sorted(access.authorized_applications(principal, "execute:read"))
                   for record in onboarding.repository.list(ref, ROLLBACK_KIND, RollbackRecord)]
        return sorted(records, key=lambda record: record.requested_at, reverse=True)

    @router.get("/v1/execute/rate-usage", response_model=RateUsage)
    def rate_usage(principal: Principal, use_case_ref: UseCaseRef):
        # The Controller's Native use cases panel (Candidate reviews) reads usage with control:read alone.
        action = "control:read" if "control:read" in principal.actions and "execute:read" not in principal.actions \
            else "execute:read"
        access.authorize_scope(principal, action, use_case_ref)
        end = _now()
        start = end - USAGE_WINDOW
        window = {"use_case_ref": use_case_ref, "window_start": start, "window_end": end}
        if native_approved(use_case_ref):
            return native_usage(window, use_case_ref)
        namespace = environ.get("AIGP_RATE_USAGE_NAMESPACE", "").strip()
        if not namespace:
            return RateUsage(**window, status="unavailable",
                             reason="AIGP_RATE_USAGE_NAMESPACE is not set: no TPM/RPM metric source is wired")
        try:
            tpm_limit, rpm_limit = in_effect_rate_limits(state, use_case_ref)
        except LookupError as error:  # the limits in effect are unknown: never shown as "no limit"
            return RateUsage(**window, status="unavailable", reason=str(error))
        try:
            tpm, rpm = usage.peak_per_minute(namespace, environ.get("AIGP_RATE_USAGE_DIMENSION", "use_case"),
                                             use_case_ref, start, end)
        except LiveReadUnavailable as error:
            return RateUsage(**window, status="unavailable", reason=str(error))
        return RateUsage(**window, tpm_used=tpm, rpm_used=rpm, tpm_limit=tpm_limit, rpm_limit=rpm_limit,
                         status="available")

    return router


__all__ = ["ROLLBACK_KIND", "live_read_router"]
