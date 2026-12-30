"""Spoke routes: the Controller creates, reads and deletes spokes (CTL-2); their controls are control sets."""

from __future__ import annotations

from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException

from aigp_console_api.auth import ConsolePrincipal, resolve_principal
from aigp_console_api.spokes import (
    SpokeRecord,
    SpokeRequest,
    SpokeService,
)

Principal = Annotated[ConsolePrincipal, Depends(resolve_principal)]


def spoke_router(service: SpokeService, authorize_scope) -> APIRouter:
    # Full paths, no prefix: route audits read included routes as written.
    router = APIRouter(tags=["Spokes"])

    @router.post("/v1/spokes", response_model=SpokeRecord, status_code=201)
    def create_spoke(request: SpokeRequest, principal: Principal) -> SpokeRecord:
        authorize_scope(principal, "control:activate", request.hub_scope_ref)
        return service.create(request, actor_ref=principal.identity.subject_key)

    @router.get("/v1/spokes", response_model=list[SpokeRecord])
    def list_spokes(principal: Principal) -> list[SpokeRecord]:
        """Spoke controls (the spokes the Controller may read) and Build > New use case (a Builder picks one)."""
        if "build:edit" in principal.actions and "control:read" not in principal.actions:
            return service.list()  # names and scopes only; the record's approval still decides
        principal.require("control:read")
        return [record for record in service.list() if readable(principal, record.scope_ref)]

    def readable(principal, scope_ref: str) -> bool:
        try:
            authorize_scope(principal, "control:read", scope_ref)
        except HTTPException as error:
            if error.status_code != 403:
                raise
            return False
        return True

    @router.get("/v1/spokes/{spoke_id}", response_model=SpokeRecord)
    def read_spoke(spoke_id: str, principal: Principal) -> SpokeRecord:
        record = service.get(spoke_id)
        authorize_scope(principal, "control:read", record.scope_ref)
        return record

    @router.delete("/v1/spokes/{spoke_id}", response_model=SpokeRecord)
    def delete_spoke(spoke_id: str, principal: Principal) -> SpokeRecord:
        authorize_scope(principal, "control:activate", service.get(spoke_id).hub_scope_ref)
        return service.delete(spoke_id)

    return router


__all__ = ["spoke_router"]
