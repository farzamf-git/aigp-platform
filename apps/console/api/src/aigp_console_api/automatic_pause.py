"""Automatic pause (roadmap 3.I): pause a use case on too many policy violations, its monthly budget or its daily
Gateway spend cap (``DAILY_CAP_FIELD``, compared with today's estimated cost; lower is tighter at every level).

A use case is paused when it has more than ``VIOLATION_LIMIT_FIELD`` policy violations in ``WINDOW_FIELD`` minutes
(hub control-set fields; unset is UNKNOWN; every refusal the shared Gateway counts as a violation, metric ``PolicyViolations``) or when its estimated cost this month (the cost rollup's v2 rows,
``cost_rows``) is over
its monthly budget (control-store field ``BUDGET_FIELD``, set in the hub control set; unset is UNKNOWN; a spoke or the
use case may only lower it, ``spokes.tightens``). The pause uses the existing pause path: the Cedar forbid
(``PauseForbids``), then the ``*`` override record through ``OverridesWriter`` and the Gateway overrides document.

It stays paused until a Control persona resumes it on Human review; nothing resumes it automatically, not even a new
month. Fail closed: an unknown cost or violation count never pauses and never resumes; it is reported UNKNOWN.
The trigger Lambda (``providers/aws/automatic_pause_trigger.py``) reads the evidence and calls ``evaluate``.
"""

from __future__ import annotations

import logging
import os
from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime, timedelta
from decimal import Decimal
from typing import Annotated, Literal

from fastapi import APIRouter, Depends, HTTPException

from aigp.control_plane.routing import AvailabilityAction
from aigp.core.clock import Clock, SystemClock
from aigp_console_api.auth import ConsolePrincipal, development_auth, resolve_principal
from aigp_console_api.contracts import ControlEvent, JobState
from aigp_console_api.control_configuration_contracts import ControlLevel
from aigp_console_api.control_sets import (
    BUDGET_FIELD,
    DAILY_CAP_FIELD,
    ControlSetStore,
    HubControlUnset,
    hub_control,
    in_effect,
)
from aigp_console_api.executor_routes import AUTOMATIC_REASONS, CLIENT_WIDE, OverridesWriter
from aigp_console_api.operations_contracts import AutomaticPause, AutomaticPauseReason

LOGGER = logging.getLogger(__name__)
Principal = Annotated[ConsolePrincipal, Depends(resolve_principal)]

# More than the limit's violations in the window pauses the use case (roadmap 3.I); the hub control set owns both.
VIOLATION_LIMIT_FIELD = "guardrails.automatic_pause.violation_limit"
WINDOW_FIELD = "guardrails.automatic_pause.window_minutes"
ACTOR = "system:automatic-pause"
# An override must expire; ten years stands for "until Control resumes it" (no automatic resume).
PAUSE_LIFETIME = timedelta(days=3650)

# Reads injected by the composition: None is UNKNOWN, never zero.
CostRead = Callable[[str], Decimal | None]  # use_case_ref -> this month's cost in USD
ViolationRead = Callable[[str, datetime, datetime], int | None]  # application_ref, start, end -> count


@dataclass(frozen=True, slots=True)
class Outcome:
    """What one trigger run decided for one use case (the Lambda returns these as its report)."""
    use_case_ref: str
    status: Literal["paused", "already-paused", "within-limits", "unknown", "failed"]
    violations: int | None = None
    month_to_date_usd: Decimal | None = None
    monthly_budget_usd: Decimal | None = None
    detail: str | None = None  # an AWS or Console error, verbatim

    def as_json(self) -> dict:
        return {"use_case_ref": self.use_case_ref, "status": self.status, "violations": self.violations,
                "month_to_date_usd": None if self.month_to_date_usd is None else str(self.month_to_date_usd),
                "monthly_budget_usd": None if self.monthly_budget_usd is None else str(self.monthly_budget_usd),
                "detail": self.detail}


def decide(violations: int | None, month_to_date: Decimal | None, budget: Decimal | None,
           limit: int | None, today: Decimal | None = None, daily_cap: Decimal | None = None) -> AutomaticPauseReason | None:
    """The pause rule, in fixed precedence: violations, then the monthly budget, then the daily spend cap. Unknown
    evidence (or an unknown ``limit``) never pauses on that rule."""
    if violations is not None and limit is not None and violations > limit:
        return AutomaticPauseReason.POLICY_VIOLATIONS
    if month_to_date is not None and budget is not None and month_to_date > budget:
        return AutomaticPauseReason.MONTHLY_BUDGET
    if today is not None and daily_cap is not None and today > daily_cap:
        return AutomaticPauseReason.DAILY_SPEND_CAP
    return None


class AutomaticPauses:
    """List, apply and resume automatic pauses over the Console state and the one overrides write path."""

    def __init__(self, state, overrides: OverridesWriter, forbids, *, authorize_scope=None, permitted_scope=None,
                 hub_scope_ref: str | None = None, clock: Clock | None = None, native=None) -> None:
        self._state, self._overrides, self._forbids = state, overrides, forbids
        self._native = native  # native_execute.NativeExecute: the automatic-pause Cedar forbid, no override record
        self._authorize, self._permitted = authorize_scope, permitted_scope
        self._clock = clock or overrides.clock or SystemClock()
        # The control store owns the governing Control scope of a use case.
        self._levels = ControlSetStore(state, signer=None, overrides=overrides, authorize_scope=authorize_scope,
                                       hub_scope_ref=hub_scope_ref, clock=self._clock)

    # --- reads ------------------------------------------------------------------------------------

    def active(self, use_case_ref: str) -> AutomaticPause | None:
        """The use case's pause that Control has not resumed yet."""
        return next((item for item in self._state.automatic_pauses.values()
                     if item.use_case_ref == use_case_ref and item.resumed_at is None), None)

    def last_resumed_at(self, use_case_ref: str) -> datetime | None:
        return max((item.resumed_at for item in self._state.automatic_pauses.values()
                    if item.use_case_ref == use_case_ref and item.resumed_at is not None), default=None)

    def monthly_budget(self, use_case_ref: str) -> Decimal | None:
        """The monthly budget in effect (hub, spoke, use case; lower wins); None (UNKNOWN) when unset or not a number."""
        return self._usd(use_case_ref, BUDGET_FIELD)

    def daily_cap(self, use_case_ref: str) -> Decimal | None:
        """The daily Gateway spend cap in effect (lower wins); None (UNKNOWN) when unset or not a number."""
        return self._usd(use_case_ref, DAILY_CAP_FIELD)

    def _usd(self, use_case_ref: str, field: str) -> Decimal | None:
        try:
            value = in_effect(self._state, use_case_ref).get(field)
        except LookupError:
            raise HTTPException(404, "Use case not found.") from None
        if isinstance(value, bool) or not isinstance(value, int | float | Decimal) or not value > 0:
            return None  # fail closed: a malformed budget is UNKNOWN, never "no budget"
        return Decimal(str(value))

    def _scopes(self, use_case_ref: str) -> tuple[str, ...]:
        record = self._state.use_cases.get(use_case_ref.removeprefix("use-case:"))
        if record is None or record.use_case.use_case_ref != use_case_ref:
            raise HTTPException(404, "Use case not found.")
        return tuple(record.use_case.environment_scope_ref(name) for name in record.environments)

    def _override(self, scope: str):
        return next((item for item in self._state.overrides.values()
                     if item.routing_scope == scope and item.target_ref == CLIENT_WIDE), None)

    def visible(self, principal) -> list[AutomaticPause]:
        """Every pause the caller may read (Control of the use case, or Execute of one of its scopes), newest first."""
        try:
            principal.require("execute:read")
        except HTTPException:
            principal.require("control:read")  # Human review is Control's page
        items = []
        for item in self._state.automatic_pauses.values():
            try:
                scopes = self._scopes(item.use_case_ref)
                governing = self._levels._governing_scope(ControlLevel.USE_CASE, item.use_case_ref)
            except HTTPException:
                continue  # a deleted use case: its receipt stays, but no scope grants it
            if self._permitted(principal, "control:read", governing) or any(
                    self._permitted(principal, "execute:read", scope) for scope in scopes):
                items.append(item)
        return sorted(items, key=lambda item: item.paused_at, reverse=True)

    # --- pause (trigger) --------------------------------------------------------------------------

    def evaluate(self, use_case_ref: str, application_ref: str, *, violations: ViolationRead,
                 cost: CostRead, day_cost: CostRead | None = None) -> Outcome:
        """One trigger decision for one use case; pauses it when a rule is over its limit. ``day_cost`` reads today's
        cost (None: the daily cap rule is UNKNOWN)."""
        if self.active(use_case_ref) is not None:
            return Outcome(use_case_ref, "already-paused")  # it stays paused until Control resumes it
        now = self._clock.now()
        # Violations before the last resume were reviewed by Control, so they never pause the use case again.
        try:
            limit = int(hub_control(self._state, VIOLATION_LIMIT_FIELD))
            window = timedelta(minutes=int(hub_control(self._state, WINDOW_FIELD)))
        except HubControlUnset:
            limit = window = None  # the violation rule is UNKNOWN; the budget rule still runs
        count = None
        if window is not None:
            start = max(now - window, self.last_resumed_at(use_case_ref) or now - window)
            count = violations(application_ref, start, now)
        spent, budget = cost(use_case_ref), self.monthly_budget(use_case_ref)
        cap = self.daily_cap(use_case_ref)
        today = day_cost(use_case_ref) if day_cost is not None and cap is not None else None
        reason = decide(count, spent, budget, limit, today, cap)
        if reason is None:
            unknown = count is None or spent is None or budget is None or (cap is not None and today is None)
            return Outcome(use_case_ref, "unknown" if unknown else "within-limits", count, spent, budget)
        evidence = {AutomaticPauseReason.POLICY_VIOLATIONS: lambda: {
                        "violation_count": count, "window_seconds": int((now - start).total_seconds()) or 1},
                    AutomaticPauseReason.MONTHLY_BUDGET: lambda: {"month_to_date_usd": spent, "monthly_budget_usd": budget},
                    AutomaticPauseReason.DAILY_SPEND_CAP: lambda: {"today_usd": today, "daily_cap_usd": cap}}[reason]()
        self.pause(use_case_ref, reason, evidence)
        return Outcome(use_case_ref, "paused", count, spent, budget)

    def pause(self, use_case_ref: str, reason: AutomaticPauseReason, evidence: dict) -> AutomaticPause:
        """The existing pause path for every routing scope of the use case, then the audited pause record."""
        now = self._clock.now()
        if self._native is not None:
            return self._native_pause(use_case_ref, reason, evidence, now)
        expires_at, code = now + PAUSE_LIFETIME, AUTOMATIC_REASONS[reason.value]
        records = []
        for scope in self._scopes(use_case_ref):
            current = self._override(scope)
            if current is not None and current.action is AvailabilityAction.DISABLE and current.reason_code == code:
                records.append(current)  # a retry after a partial run: the forbid and the record are in place
                continue
            if self._forbids is not None:  # DR18: the forbid first; a pause the Gateway never applies is not recorded
                self._forbids.apply(routing_scope=scope, target_ref=CLIENT_WIDE, expires_at=expires_at, actor=ACTOR)
            elif not development_auth():
                raise HTTPException(503, "No Gateway policy engine is configured; nothing was paused.")
            records.append(self._overrides.write(
                description=f"automatic pause {scope} ({reason.value})", automatic=True, target_ref=CLIENT_WIDE,
                routing_scope=scope, action=AvailabilityAction.DISABLE, reason_code=code, expires_at=expires_at,
                expected_version=current.version if current else None, requested_by_ref=ACTOR,
                authorization_decision_ref=f"decision:automatic-pause:{reason.value}",
                idempotency_key=f"automatic-pause:{scope}:{now.isoformat()}"))
        pause = AutomaticPause(use_case_ref=use_case_ref, reason=reason, override_ref=records[0].override_ref,
                               paused_at=now, **evidence)
        self._commit(pause, None, "automatic_pause_applied", ACTOR, pause.reason.value)
        LOGGER.info("automatic pause applied", extra={"use_case_ref": use_case_ref, "reason": reason.value})
        return pause

    def _native_pause(self, use_case_ref, reason, evidence, now) -> AutomaticPause:
        from aigp_console_api.native_contracts import ForbidAction, PauseForbidRequest

        state = self._native.forbid(PauseForbidRequest(use_case_ref=use_case_ref, action=ForbidAction.AUTOMATIC_PAUSE,
                                                       reason=f"automatic pause: {reason.value}"), ACTOR, automatic=True)
        if state.forbid_policy_name is None:
            raise HTTPException(502, f"The automatic-pause forbid was not written: {state.reason}")
        pause = AutomaticPause(use_case_ref=use_case_ref, reason=reason, override_ref=state.forbid_policy_name,
                               paused_at=now, **evidence)
        self._commit(pause, None, "automatic_pause_applied", ACTOR, pause.reason.value)
        return pause

    # --- resume (Control, Human review) -----------------------------------------------------------

    def resume(self, principal, use_case_ref: str, *, cost: CostRead) -> AutomaticPause:
        """Lift the pause on every routing scope, then mark it resumed with its audit row (Control only). A daily cap
        pause resumes without a cost check: if today's cost is still over the cap, the next trigger run pauses again."""
        decision = self._authorize(principal, "control:activate",
                                   self._levels._governing_scope(ControlLevel.USE_CASE, use_case_ref))
        pause = self.active(use_case_ref)
        if pause is None:
            raise HTTPException(404, "This use case has no automatic pause to resume.")
        if pause.reason is AutomaticPauseReason.MONTHLY_BUDGET:
            spent, budget = cost(use_case_ref), self.monthly_budget(use_case_ref)
            if spent is None or budget is None:
                raise HTTPException(409, {"code": "COST_UNKNOWN", "status": "UNKNOWN",
                                          "message": "This month's cost or budget is unknown, so the use case stays "
                                                     "paused; retry once the cost rollup writes today's row."})
            if spent > budget:
                raise HTTPException(409, {"code": "OVER_MONTHLY_BUDGET", "month_to_date_usd": str(spent),
                                          "monthly_budget_usd": str(budget),
                                          "message": "The use case is still over its monthly budget; raise the "
                                                     "budget in the control store first."})
        actor = principal.identity.subject_key
        if self._native is not None:
            from aigp_console_api.native_contracts import ForbidAction, PauseForbidRequest

            self._native.resume(PauseForbidRequest(use_case_ref=use_case_ref, action=ForbidAction.AUTOMATIC_PAUSE,
                                                   reason="Human review resume"), actor)
        for scope in () if self._native is not None else self._scopes(use_case_ref):
            if self._forbids is not None:
                _mode, latest = self._forbids.state(routing_scope=scope, target_ref=CLIENT_WIDE)
                if latest is not None and latest.state is JobState.RUNNING:
                    raise HTTPException(409, "The pause forbid is still being applied; retry once it settles.")
            current = self._override(scope)
            if current is not None and current.action is AvailabilityAction.DISABLE \
                    and current.reason_code in AUTOMATIC_REASONS.values():  # the record CAS first, then the lift
                self._overrides.write(
                    description=f"automatic pause resumed {scope}", automatic=True, target_ref=CLIENT_WIDE,
                    routing_scope=scope, action=AvailabilityAction.RESTORE, reason_code="control_resume",
                    expires_at=current.expires_at, expected_version=current.version, requested_by_ref=actor,
                    authorization_decision_ref=str(decision),
                    idempotency_key=f"automatic-resume:{scope}:{pause.paused_at.isoformat()}")
            if self._forbids is not None:
                self._forbids.lift(routing_scope=scope, target_ref=CLIENT_WIDE, actor=actor)
        resumed = pause.model_copy(update={"resumed_at": self._clock.now(), "resumed_by_ref": actor})
        resumed = AutomaticPause.model_validate(resumed.model_dump())
        self._commit(resumed, 0, "automatic_pause_resumed", actor, str(decision))
        return resumed

    def _commit(self, pause: AutomaticPause, expected, action: str, actor: str, decision: str) -> None:
        from aigp_console_api.work import commit_records

        key = f"{pause.use_case_ref}@{pause.paused_at.isoformat()}"
        event = ControlEvent(event_ref=f"control-event:{action}:{key}", scope_ref=pause.use_case_ref,
                             profile_ref=key, action=action, actor_ref=actor, authorization_decision_ref=decision,
                             observed_at=pause.resumed_at or pause.paused_at,
                             evidence_refs=(pause.override_ref, pause.reason.value))
        commit_records(self._state, (("automatic_pauses", key, pause, expected),
                                     ("control_events", event.event_ref, event, None)))


def automatic_pause_router(state, authorize_scope, permitted_scope, overrides: OverridesWriter, forbids, *,
                           cost: CostRead, hub_scope_ref: str | None = None, clock: Clock | None = None) -> APIRouter:
    """GET /v1/execute/automatic-pauses and POST /v1/execute/automatic-pauses/{use_case_ref}/resume."""
    pauses = AutomaticPauses(state, overrides, forbids, authorize_scope=authorize_scope,
                             permitted_scope=permitted_scope, clock=clock,
                             # AIGP_GUARDRAILS carries ControlHubScopeRef, as for control_set_routes.
                             hub_scope_ref=hub_scope_ref or os.environ.get("AIGP_GUARDRAILS", "").strip() or None)
    router = APIRouter(tags=["Executor"])

    @router.get("/v1/execute/automatic-pauses", response_model=list[AutomaticPause])
    def automatic_pauses(principal: Principal):
        """Every automatic pause the caller may read, newest first; a resumed one carries who resumed it."""
        return pauses.visible(principal)

    @router.post("/v1/execute/automatic-pauses/{use_case_ref}/resume", response_model=AutomaticPause)
    def resume(use_case_ref: str, principal: Principal):
        """Control resumes an automatic pause on Human review (Operator: 403). Audited as a ControlEvent."""
        return pauses.resume(principal, use_case_ref, cost=cost)

    return router


__all__ = ["BUDGET_FIELD", "DAILY_CAP_FIELD", "VIOLATION_LIMIT_FIELD", "WINDOW_FIELD", "AutomaticPauses", "Outcome",
           "automatic_pause_router", "decide"]
