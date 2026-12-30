"""Enterprise governance routes (2.K removed the Workspace maintenance retention routes)."""

from __future__ import annotations

from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException, Query

from aigp_console_api import (
    enterprise,
)
from aigp_console_api.auth import ConsolePrincipal, resolve_principal
from aigp_console_api.enterprise_contracts import (
    EnterpriseGovernance,
    GovernanceUpdate,
)

Principal = Annotated[ConsolePrincipal, Depends(resolve_principal)]


def enterprise_router(state, access) -> APIRouter:
    authorize_scope = access.authorize_scope
    read_action = access.read_action
    authorized_applications = access.authorized_applications
    router = APIRouter()

    @router.get("/v1/enterprise/governance", response_model=EnterpriseGovernance)
    def enterprise_governance(principal: Principal, application_ref: str | None = Query(default=None)):
        action = read_action(principal, "governance:read", "control:read")
        applications = authorized_applications(principal, action)
        selected = application_ref or next(iter(sorted(applications)), None)
        if selected is None:
            raise HTTPException(403, "An authorized application is required.")
        binding_cache = {}
        authorize_scope(principal, action, selected, binding_cache=binding_cache)
        scope = state.scopes.get(selected)
        if scope is None or scope.scope_type != "application":
            raise HTTPException(422, "Select a registered application scope.")
        return enterprise.governance(state, selected)

    @router.put("/v1/enterprise/governance", response_model=EnterpriseGovernance)
    def update_enterprise_governance(request: GovernanceUpdate, principal: Principal):
        authorize_scope(principal, "governance:manage", request.application_ref)
        scope = state.scopes.get(request.application_ref)
        if scope is None or scope.scope_type != "application":
            raise HTTPException(422, "Select a registered application scope.")
        return enterprise.save_governance(state, request, principal.identity.subject_key)

    return router
