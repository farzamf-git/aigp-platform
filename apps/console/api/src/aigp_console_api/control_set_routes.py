"""Routes of the layered control store (control_sets.py): the layered read, the save and a scope's history."""

from __future__ import annotations

import os
from typing import Annotated

from fastapi import APIRouter, Depends, Query, Request

from aigp_console_api.auth import ConsolePrincipal, resolve_principal
from aigp_console_api.control_configuration_contracts import (
    ControlSetSave,
    ControlSetSaved,
    ControlSetVersion,
    LayeredControlRead,
)
from aigp_console_api.control_sets import HUB, ControlSetStore, control_set_signer_from_environment
from aigp_console_api.native_routes import _actor_name
from aigp_console_api.native_settings import propagate
from aigp_console_api.settings_extension import engine_and_gateway

Principal = Annotated[ConsolePrincipal, Depends(resolve_principal)]
ScopeRef = Annotated[str, Query(min_length=1, max_length=512)]


def control_set_store(state, authorize_scope, overrides, *, signer=None, hub_scope_ref=None,
                      clock=None) -> ControlSetStore:
    """The one control-set store of the app (the routes here and the candidate approval save through it)."""
    return ControlSetStore(
        state, signer=signer if signer is not None else control_set_signer_from_environment(), overrides=overrides,
        authorize_scope=authorize_scope, clock=clock,
        # AIGP_GUARDRAILS carries ControlHubScopeRef in the Console settings (console.yaml), as for guardrail_routes.
        hub_scope_ref=hub_scope_ref or os.environ.get("AIGP_GUARDRAILS", "").strip() or None,
        # Native enforcement without the interceptor overrides path (the demo): saves are signed and audited, and reach
        # the Gateway through each use case's re-rendered settings artifact instead of the overrides document.
        native=overrides.publisher is None and engine_and_gateway(os.environ) is not None)


def control_set_router(state, authorize_scope, overrides, *, signer=None, hub_scope_ref=None,
                       clock=None, run=None, store: ControlSetStore | None = None) -> APIRouter:
    """GET /v1/control/layers, POST and GET /v1/control/control-sets."""
    store = store or control_set_store(state, authorize_scope, overrides, signer=signer, hub_scope_ref=hub_scope_ref,
                                       clock=clock)
    router = APIRouter(tags=["Control"])

    @router.get("/v1/control/layers", response_model=LayeredControlRead)
    def layers(principal: Principal, scope_ref: ScopeRef,
               control: Annotated[str | None, Query(min_length=1, max_length=256)] = None):
        """The use case's hub, spoke and use-case control sets and the value in effect per field."""
        return store.layers(principal, scope_ref, control)

    @router.post("/v1/control/control-sets", response_model=ControlSetSaved)
    def save(request: ControlSetSave, principal: Principal, http: Request):
        """Save a signed control-set version at one level (tighten-only). The save is the approval: each member use
        case's settings, re-rendered under the values now in effect, are applied as the executor (``run``)."""
        saved = store.save(principal, request)
        applied = []
        if run is not None:
            reason = f"control set {request.scope_ref} v{saved.version}: {request.reason}"
            name = _actor_name(principal, http)  # the saver's name on each approval the save makes
            applied = [propagate(state, record.use_case.use_case_ref, principal.identity.subject_key, reason, run, name)
                       for record in list(state.use_cases.values())
                       if request.scope_ref in (HUB, record.use_case.spoke_ref, record.use_case.use_case_ref)]
        return ControlSetSaved(**saved.model_dump(), applied=tuple(applied))

    @router.get("/v1/control/control-sets", response_model=tuple[ControlSetVersion, ...])
    def history(principal: Principal, scope_ref: ScopeRef):
        """Every saved control-set version of one scope, newest first."""
        return store.history(principal, scope_ref)

    return router


__all__ = ["control_set_router", "control_set_store"]
