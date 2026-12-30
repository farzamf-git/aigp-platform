"""Health, scopes and session routes."""

from __future__ import annotations

from typing import Annotated, Literal

from fastapi import APIRouter, Depends

from aigp.shared.contracts import ImmutableSchema
from aigp_console_api import (
    enterprise,
)
from aigp_console_api.auth import ConsolePrincipal, resolve_principal
from aigp_console_api.contracts import (
    ConsoleSession,
    ScopeRef,
)
from aigp_console_api.demo_mode import hardening_mode

Principal = Annotated[ConsolePrincipal, Depends(resolve_principal)]


# The health check answer.
class ServiceHealth(ImmutableSchema):
    status: Literal["ok"]



def session_router(state, onboarding, access) -> APIRouter:
    """Routes of the health check, scopes and session."""
    permitted_scope = access.permitted_scope
    router = APIRouter()

    @router.get("/healthz", response_model=ServiceHealth)
    def healthz() -> dict[str, str]:
        return {"status": "ok"}

    @router.get("/v1/scopes", response_model=list[ScopeRef])
    def list_scopes(principal: Principal) -> list[ScopeRef]:
        actions = [action for action in ("control:read", "build:read", "fleet:read", "execute:read",
                                        "onboarding:read", "temporal:read", "contracts:read", "configuration:read")
                   if action in principal.actions or "*" in principal.actions]
        if not actions:
            if principal.actions & {"identity:read", "settings:read"}:
                # The Admin persona's workspaces (users, personas, settings) are unscoped: it loads
                # an empty scope list, and identity or settings authority never becomes application read.
                return []
            principal.require("control:read")
        existing = [
            item
            for item in state.scopes.values()
            if any(permitted_scope(principal, action, item.safe_ref) for action in actions)
        ]
        return existing

    @router.get("/v1/session", response_model=ConsoleSession)
    def session(principal: Principal):
        roles, sections = enterprise.session_visibility(principal.actions)
        return {"subject": principal.identity.subject_key, "actions": sorted(principal.actions),
                "scope_refs": sorted(principal.scope_refs),
                "action_scope_refs": {action: sorted(scopes) for action, scopes in principal.action_scope_refs.items()}
                if principal.action_scope_refs is not None else None,
                "console_roles": roles, "visible_sections": sections, "hardening_profile": hardening_mode()}

    return router
