"""Executor routes (plan WP CON-5): the overview, Pause and its dialog's actions.

Pause, Disable route and Revoke credential are availability overrides on EXE-2's
override path: the Console's override record (CAS, idempotent), then the whole
unexpired set deployed as the AppConfig ``GatewayOverrides`` document, which the
shared Gateway reads. DR18: the Gateway refuses through a Cedar forbid on the
shared policy engine (``policy_routes.PauseForbids``), published ACTIVE before the
record, and Restore sets it LOG_ONLY; the interceptor reads only the budget caps of
the document. Pause and Revoke credential block every route of the use case
(``*``); Disable route blocks one tool. Pause is a security control: it needs ``execute:resilience`` in the exact
routing scope, so a Build user or an Execute user of another spoke gets 403.
Without a configured publisher a hosted Console refuses (503) instead of
recording a pause the Gateway never sees; local development records it and says
so (``gateway_published`` false).

DR20: ``OverridesWriter`` is the one write path of the overrides. Every writer (Pause,
Restore and ``POST /v1/execute/resilience/overrides``) calls it: the record CAS first
(``put_override``, ``expected_version``), then the AppConfig document through the
publisher's own precondition and per-environment serialisation. Another writer that
moved either one answers 409; a re-read (or the same key) then succeeds.
"""

from __future__ import annotations

import os
from datetime import timedelta
from typing import Annotated, Literal

from fastapi import APIRouter, Depends, Header, HTTPException, Query
from pydantic import AwareDatetime, Field, model_validator

from aigp.control_plane.routing import AvailabilityAction, TargetAvailabilityOverride
from aigp.control_plane.routing.resilience.fleet import (
    BUDGET_TARGET,
    BudgetLimitUsd,
    blocking_overrides,
    budget_caps,
)
from aigp.core.clock import Clock, SystemClock
from aigp.shared.contracts import ImmutableSchema
from aigp_console_api.auth import ConsolePrincipal, development_auth, resolve_principal
from aigp_console_api.contracts import JobState
from aigp_console_api.control_sets import HubControlUnset, hub_control
from aigp_console_api.onboarding_contracts import UseCaseRollbackRequest
from aigp_console_api.operations_contracts import RollbackRecord

Principal = Annotated[ConsolePrincipal, Depends(resolve_principal)]
IdempotencyKey = Annotated[str | None, Header(min_length=1, max_length=512)]
_REF = Field(min_length=1, max_length=512)
# The roll-back pause's hold (days), a hub control-set field; Restore lifts it once v<N-1> passes Check it's live.
ROLLBACK_PAUSE_FIELD = "deployment.rollback_pause_days"
CLIENT_WIDE = "*"  # the whole-client target: a forbid on every action of the use case (pause_forbid_policy)
REASONS = {"pause": "executor_pause", "disable_route": "route_disabled", "revoke_credential": "credential_revoked",
           "cap_budget": "budget_capped", "drain": "executor_drain"}
# Roadmap 3.I: the reason codes of an automatic pause (automatic_pause.py). Only Control lifts one, on Human review.
AUTOMATIC_REASONS = {"policy-violations": "automatic_pause_violations", "monthly-budget": "automatic_pause_budget",
                     "daily-spend-cap": "automatic_pause_budget"}


# Pause a use case, disable a route, revoke a credential, cap a budget or drain (running work finishes, nothing new).
class PauseRequest(ImmutableSchema):
    routing_scope: str = _REF
    kind: Literal["pause", "disable_route", "revoke_credential", "cap_budget", "drain"]
    tool_name: str | None = Field(default=None, min_length=1, max_length=512)
    budget_limit_usd: BudgetLimitUsd | None = None  # cap_budget only: the use-case limit while the cap is live
    expires_at: AwareDatetime
    expected_version: int | None = Field(default=None, ge=1)  # the target's record version shown on screen

    @model_validator(mode="after")
    def _tool_only_for_route(self):
        if (self.kind == "disable_route") != (self.tool_name is not None):
            raise ValueError("Disable route names exactly one tool; Pause and Revoke credential name none")
        if self.tool_name in {CLIENT_WIDE, BUDGET_TARGET}:
            raise ValueError("A tool name cannot be the whole-client or the budget target")
        if (self.kind == "cap_budget") != (self.budget_limit_usd is not None):
            raise ValueError("A budget cap names its limit; Pause, Disable route and Revoke credential name none")
        return self


# Restore one target of a routing scope.
class RestoreRequest(ImmutableSchema):
    routing_scope: str = _REF
    target_ref: str = _REF  # "*" for Pause and Revoke credential, else the tool name
    expected_version: int | None = Field(default=None, ge=1)


# Override records of a routing scope and the targets the Gateway blocks now.
class PauseState(ImmutableSchema):
    routing_scope: str
    overrides: tuple[TargetAvailabilityOverride, ...]  # every record of this scope, with its version
    blocking_target_refs: tuple[str, ...]  # targets the Gateway refuses now ("*" is the whole use case)
    capped_target_refs: tuple[str, ...] = ()  # BUDGET_TARGET while a budget cap is live
    gateway_published: bool
    policy_operation_ref: str | None = None  # the forbid's policy operation (read it on the policy route)
    # DR18: a pause blocks only once its Cedar forbid is ACTIVE on the engine (demo run-22..24, 15 Nov).
    pending_target_refs: tuple[str, ...] = ()  # recorded, forbid still being applied: not refused yet
    failed_target_refs: dict[str, str] = Field(default_factory=dict)  # target -> the AWS reason, verbatim
    expired_target_refs: tuple[str, ...] = ()  # past expires_at and never restored: holds nothing, restore clears it
    # Read from the engine (ListPolicies), not the records: a forbid it may still enforce while the target's record
    # says restore, expired or nothing (demo r5-c 11 Dec, a lost update). Also in blocking_target_refs; restore lifts it.
    engine_active_without_override: tuple[str, ...] = ()
    # Each target the engine may still enforce -> its ListPolicies {status, mode}: UPDATING is a restore settling,
    # ACTIVE with mode ACTIVE is a forbid enforcing (demo r5-d 11 Dec).
    engine_state: dict[str, dict[str, str | None]] = Field(default_factory=dict)


def _development() -> bool:
    return development_auth()


def overrides_schema(environ=None) -> str:
    """The overrides document version the Console writes (console.yaml GatewayOverridesSchema, carried in the
    AigpAgentsSettings parameter, hosted_settings.py): v1 until every interceptor reads v2, v3 (signed control sets)
    once every interceptor reads v3."""
    schema = (os.environ if environ is None else environ).get("AIGP_GATEWAY_OVERRIDES_SCHEMA", "v1")
    if schema not in {"v1", "v2", "v3"}:
        raise RuntimeError("AIGP_GATEWAY_OVERRIDES_SCHEMA must be v1, v2 or v3")
    return schema


class OverridesWriter:
    """The one owner of the resilience overrides write path (record, then Gateway document)."""

    def __init__(self, state, execute, publisher, clock: Clock | None = None, schema: str | None = None) -> None:
        self.state, self.publisher, self._execute = state, publisher, execute
        self.clock = clock or SystemClock()
        self.schema = schema or overrides_schema()

    def unexpired(self) -> tuple[TargetAvailabilityOverride, ...]:
        """Every override record that has not expired."""
        now = self.clock.now()
        return tuple(item for item in self.state.overrides.values() if item.expires_at > now)

    def _require_gateway(self) -> None:
        if self.publisher is None and not _development():
            raise HTTPException(503, "The Gateway override path is not configured; nothing was paused.")

    def write(self, *, description: str, require_gateway: bool = True, automatic: bool = False,
              **override) -> TargetAvailabilityOverride:
        """Record one override (CAS), then publish the unexpired set. ``automatic``: the automatic-pause path (its
        Lambda and Control's resume), the only writer that may change a target an automatic pause holds."""
        if require_gateway:
            self._require_gateway()  # before the record: nothing is paused that the Gateway never sees
        held = next((item for item in self.state.overrides.values() if item.target_ref == override.get("target_ref")
                     and item.routing_scope == override.get("routing_scope")), None)
        if (not automatic and held is not None and held.action is AvailabilityAction.DISABLE
                and held.reason_code in AUTOMATIC_REASONS.values()):
            raise HTTPException(403, "This use case is paused automatically; only Control resumes it, on Human "
                                     "review (POST /v1/execute/automatic-pauses/{use_case_ref}/resume).")
        if override.get("action") == AvailabilityAction.CAP_BUDGET and self.schema == "v1":
            # A v1 document cannot carry a cap and interceptors older than v2 refuse a v2 one: nothing is recorded.
            raise HTTPException(409, {"code": "GATEWAY_OVERRIDES_SCHEMA_V1",
                                      "message": "Budget caps need the v2 Gateway overrides document "
                                                 "(GatewayOverridesSchema); nothing was capped."})
        record = self._execute.put_override(**override)  # the record CAS (409 on a moved version)
        self.publish(description, require_gateway=require_gateway)
        return record

    def publish(self, description: str, *, require_gateway: bool = True) -> None:
        """Publish the unexpired overrides (and, in v3, every signed control-set head) as the GatewayOverrides
        document."""
        if require_gateway:
            self._require_gateway()
        if self.publisher is None:
            return
        from aigp_console_api.control_sets import heads
        from aigp_console_api.providers.aws.control_bundle_outbox import DeploymentInProgress
        from aigp_console_api.providers.aws.override_publisher import OverridesConflict
        from aigp_console_api.providers.aws.override_reader import (
            OVERRIDES_V1,
            OVERRIDES_V2,
            OVERRIDES_V3,
            GatewayOverrides,
        )

        try:
            # A callable: each attempt re-reads the records after reading the newest hosted version.
            version = {"v2": OVERRIDES_V2, "v3": OVERRIDES_V3}.get(self.schema, OVERRIDES_V1)
            self.publisher.publish(lambda: GatewayOverrides(
                schema_version=version, overrides=self.unexpired(),
                control_sets=tuple(heads(self.state).values()) if self.schema == "v3" else ()),
                description=description)
        except (OverridesConflict, DeploymentInProgress):
            raise HTTPException(409, "Another writer is changing the Gateway overrides document; "
                                     "retry with the same Idempotency-Key.") from None
        except Exception:
            # The record is committed; a replay with the same key publishes the same set again.
            raise HTTPException(502, "The override is recorded but the Gateway document was not deployed; retry.") from None


def executor_router(state, authorize_scope, permitted_scope, execute, overrides: OverridesWriter,
                    clock: Clock | None = None, forbids=None, rollbacks=None) -> APIRouter:
    # Full paths, no prefix: route audits read included routes as written.
    """Routes of the Executor overview, Pause and Restore."""
    router = APIRouter(tags=["Executor"])
    clock = clock or overrides.clock

    def view(scope: str) -> PauseState:
        records = tuple(item for item in state.overrides.values() if item.routing_scope == scope)
        blocking = blocking_overrides(records, routing_scope=scope, target_refs=frozenset(
            item.target_ref for item in records), observed_at=clock.now())
        capped = budget_caps(records, routing_scope=scope, observed_at=clock.now())
        refused, pending, failed = set(), set(), {}
        expired = {item.target_ref for item in records
                   if item.action is not AvailabilityAction.RESTORE and item.expires_at <= clock.now()}
        # Fail closed: the engine's own state, so a forbid re-armed under a restore record still shows as blocking.
        engine_state = forbids.engine_state(routing_scope=scope) if forbids is not None else {}
        engine = set(engine_state)
        by_record = {item.target_ref for item in blocking}
        for target in sorted(by_record):
            if forbids is None or target == BUDGET_TARGET:
                refused.add(target)  # budget caps (and local development) stay on the overrides document
                continue
            mode, latest = forbids.state(routing_scope=scope, target_ref=target)
            if latest is not None and latest.state is JobState.RUNNING:
                pending.add(target)
            elif mode == "ACTIVE" or target in engine:
                refused.add(target)
            else:
                failed[target] = (latest.failure if latest is not None and latest.failure
                                  else "No Cedar forbid for this target is ACTIVE on the policy engine.")
        unrecorded = engine - by_record
        return PauseState(routing_scope=scope, overrides=records, gateway_published=overrides.publisher is not None,
                          engine_active_without_override=tuple(sorted(unrecorded)), engine_state=engine_state,
                          blocking_target_refs=tuple(sorted(refused | unrecorded)), pending_target_refs=tuple(sorted(pending)),
                          failed_target_refs=failed, expired_target_refs=tuple(sorted(expired)),
                          capped_target_refs=tuple(sorted({item.target_ref for item in capped})))

    def forbid(principal, scope, target, action, expires_at) -> str | None:
        """DR18: the Cedar forbid first (a pause the Gateway never applies is not recorded), its lift on restore."""
        if target == BUDGET_TARGET:
            return None  # budget caps stay on the overrides document
        if forbids is None:
            if not _development():
                raise HTTPException(503, "No Gateway policy engine is configured; nothing was paused.")
            return None
        actor = principal.identity.subject_key
        if action == AvailabilityAction.RESTORE:
            return forbids.lift(routing_scope=scope, target_ref=target, actor=actor)
        return forbids.apply(routing_scope=scope, target_ref=target, expires_at=expires_at, actor=actor)

    def put(principal, scope, target, action, reason, expires_at, expected_version, key, description, limit=None):
        decision = authorize_scope(principal, "execute:resilience", scope)
        if not key:
            raise HTTPException(400, "Idempotency-Key is required")
        # Pause: the forbid before the record. Restore: the record CAS first, so a refused restore lifts nothing.
        restore = action == AvailabilityAction.RESTORE
        # A drain is the DRAIN override only: no Cedar forbid, so running work finishes (a forbid would be a pause).
        operation = None if restore or action == AvailabilityAction.DRAIN else forbid(principal, scope, target, action,
                                                                                    expires_at)
        overrides.write(
            description=description, target_ref=target, routing_scope=scope, action=action, reason_code=reason,
            expires_at=expires_at, expected_version=expected_version,
            requested_by_ref=principal.identity.subject_key, authorization_decision_ref=decision,
            idempotency_key=key, **({"budget_limit_usd": limit} if limit is not None else {}))
        if restore:
            operation = forbid(principal, scope, target, action, expires_at)
        return view(scope).model_copy(update={"policy_operation_ref": operation})

    @router.get("/v1/execute/pause", response_model=PauseState)
    def pause_state(principal: Principal, routing_scope: str = Query(..., min_length=1, max_length=512)) -> PauseState:
        authorize_scope(principal, "execute:read", routing_scope)
        return view(routing_scope)

    @router.post("/v1/execute/pause", response_model=PauseState)
    def pause(request: PauseRequest, principal: Principal, idempotency_key: IdempotencyKey = None) -> PauseState:
        if request.expires_at <= clock.now():
            raise HTTPException(422, "A pause must expire in the future.")
        cap = request.kind == "cap_budget"
        target = BUDGET_TARGET if cap else request.tool_name or CLIENT_WIDE
        action = (AvailabilityAction.CAP_BUDGET if cap else AvailabilityAction.DRAIN if request.kind == "drain"
                  else AvailabilityAction.DISABLE)
        return put(principal, request.routing_scope, target, action, REASONS[request.kind],
                   request.expires_at, request.expected_version, idempotency_key,
                   f"{request.kind} {request.routing_scope} {target}", limit=request.budget_limit_usd)

    @router.post("/v1/execute/restore", response_model=PauseState)
    def restore(request: RestoreRequest, principal: Principal, idempotency_key: IdempotencyKey = None) -> PauseState:
        authorize_scope(principal, "execute:resilience", request.routing_scope)
        current = next((item for item in state.overrides.values() if item.routing_scope == request.routing_scope
                        and item.target_ref == request.target_ref), None)
        # Idempotent: nothing to lift (never paused, already restored or expired) changes nothing.
        description = f"restore {request.routing_scope} {request.target_ref}"
        state_now = view(request.routing_scope)
        if request.target_ref in state_now.pending_target_refs:  # before the record CAS: a refused restore lifts nothing
            raise HTTPException(409, "The pause forbid is still being applied; retry the restore once it settles.")
        # A forbid live on the engine under a restore record: lift it again (below), with no new record.
        recorded = (*state_now.blocking_target_refs, *state_now.capped_target_refs, *state_now.failed_target_refs,
                    *state_now.expired_target_refs)
        if (current is not None and request.target_ref in recorded
                and request.target_ref not in state_now.engine_active_without_override):
            # An expired record is marked restored at a new version; a restore record must expire in the future.
            expires_at = (clock.now() + timedelta(minutes=5) if request.target_ref in state_now.expired_target_refs
                          else current.expires_at)
            return put(principal, request.routing_scope, request.target_ref, AvailabilityAction.RESTORE,
                       "executor_restore", expires_at, request.expected_version, idempotency_key, description)
        operation = forbid(principal, request.routing_scope, request.target_ref, AvailabilityAction.RESTORE, None)
        overrides.publish(description)
        return view(request.routing_scope).model_copy(update={"policy_operation_ref": operation})

    @router.post("/v1/execute/rollback", response_model=RollbackRecord)
    def rollback(request: UseCaseRollbackRequest, principal: Principal,
                 idempotency_key: IdempotencyKey = None) -> RollbackRecord:
        """Roll back to v<N-1> (3.L): Pause the whole use case, then put v<N-1> in Onboarding as Allowed to deploy
        (live_onboarding). The executor redeploys it by hand and runs Check it's live again; Restore lifts the pause."""
        authorize_scope(principal, "execute:resilience", request.use_case_ref)
        if rollbacks is None:
            raise HTTPException(503, "Roll back is not configured for this Console; nothing was paused.")
        release = rollbacks.rollback_target(request)  # 409 before anything is paused
        try:
            hold = timedelta(days=int(hub_control(state, ROLLBACK_PAUSE_FIELD)))
        except HubControlUnset as error:
            raise HTTPException(503, f"{error}; nothing was paused.") from error
        current = next((item for item in state.overrides.values() if item.routing_scope == request.use_case_ref
                        and item.target_ref == CLIENT_WIDE), None)
        put(principal, request.use_case_ref, CLIENT_WIDE, AvailabilityAction.DISABLE, REASONS["pause"],
            clock.now() + hold, current.version if current else None, idempotency_key,
            f"rollback {request.use_case_ref} v{request.from_version} to v{request.to_version}")
        return rollbacks.record_rollback(request, release, principal.identity.subject_key)

    return router


__all__ = ["OverridesWriter", "executor_router", "overrides_publisher"]


def overrides_publisher():
    """The AppConfig overrides publisher from the environment."""
    from aigp_console_api.providers.aws.override_publisher import (
        overrides_publisher_from_environment,
    )

    return overrides_publisher_from_environment()
