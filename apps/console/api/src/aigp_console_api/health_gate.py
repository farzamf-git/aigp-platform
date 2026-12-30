"""The SDK health gate as a Check it's live input, and rollback candidates (roadmap 3.J).

``health_gate_check`` runs ``aigp.governance.health.HealthService.gate`` over the Console's health records
of one use case (``state.health``, no AWS call). Every component must pass the gate; no record at all is UNKNOWN,
which blocks onboarding like FAIL. ``flags_rollback`` marks an onboarded use case whose later health gate fails as a
rollback candidate for the Dashboard. Nothing rolls back automatically.
"""
from __future__ import annotations

from collections.abc import Iterable
from datetime import datetime

from aigp.governance.health import (
    ComponentKind,
    ComponentRef,
    HealthFacet,
    HealthService,
    HealthSignal,
    HealthStatus,
    InMemoryHealthStore,
)
from aigp_console_api.contracts import HealthProjection
from aigp_console_api.onboarding_contracts import (
    LiveCheck,
    LiveCheckKind,
    LiveCheckOutcome,
    LiveCheckResult,
    OnboardingEntry,
    OnboardingState,
)

SOURCE = "aigp-console-health-record"


def _status(value: str) -> HealthStatus:
    try:
        return HealthStatus(value)
    except ValueError:
        return HealthStatus.UNKNOWN  # an unrecognised status is missing evidence, never healthy


def _component_id(record: HealthProjection) -> str:
    return "".join(char if char.isalnum() or char in "_.:/-" else "-" for char in record.component_ref)[:128] or "x"


def health_gate_check(records: Iterable[HealthProjection], use_case_ref: str, now: datetime) -> LiveCheck:
    """The ``health-gate`` check of one use case: PASS only when the SDK gate allows every one of its components."""
    mine = [item for item in records if use_case_ref in (item.scope_ref, item.application_ref)]
    if not mine:
        return LiveCheck(kind=LiveCheckKind.HEALTH_GATE, outcome=LiveCheckOutcome.UNKNOWN, observed_at=now,
                         detail=f"No health record of {use_case_ref} is held; the health gate cannot pass.")
    store = InMemoryHealthStore()
    service = HealthService(store, clock=lambda: now)
    blocked, refs = [], []
    for record in mine:
        # shortcut: a Console record carries one aggregate status, published as the API kind's required facet.
        component = ComponentRef(component_id=_component_id(record), kind=ComponentKind.API)
        service.publish(HealthSignal(component=component, facet=HealthFacet.REACHABILITY, status=_status(record.status),
                                     source=SOURCE, observed_at=record.observed_at, expires_at=record.expires_at))
        decision = service.gate(component)
        refs.append(record.component_ref)
        if not decision.allowed:
            blocked.append(f"{record.component_ref}: {decision.reason}")
    if blocked:
        unknown = all(_status(item.status) is HealthStatus.UNKNOWN or item.expires_at <= now for item in mine)
        return LiveCheck(kind=LiveCheckKind.HEALTH_GATE, observed_at=now, evidence_refs=tuple(refs[:20]),
                         outcome=LiveCheckOutcome.UNKNOWN if unknown else LiveCheckOutcome.FAIL,
                         detail=("Health gate blocked: " + "; ".join(blocked))[:2048])
    return LiveCheck(kind=LiveCheckKind.HEALTH_GATE, outcome=LiveCheckOutcome.PASS, observed_at=now,
                     evidence_refs=tuple(refs[:20]), detail=f"Health gate allows all {len(mine)} components.")


def flags_rollback(previous: OnboardingEntry | None, result: LiveCheckResult) -> bool:
    """True when a use case that was onboarded (or already a candidate) fails the health gate in a later check."""
    if previous is None or not (previous.state == OnboardingState.ONBOARDED or previous.rollback_candidate):
        return False
    return any(check.kind == LiveCheckKind.HEALTH_GATE and check.outcome != LiveCheckOutcome.PASS
               for check in result.checks)


__all__ = ["flags_rollback", "health_gate_check"]
