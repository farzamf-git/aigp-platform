"""Execute fleet, releases and evidence routes (the Console never deploys)."""

from __future__ import annotations

from types import SimpleNamespace
from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException, Query

from aigp_console_api import (
    enterprise,
)
from aigp_console_api.auth import ConsolePrincipal, resolve_principal
from aigp_console_api.contracts import (
    EvidenceProjection,
    PublishedSDKRelease,
)
from aigp_console_api.enterprise_contracts import (
    FleetDeployment,
)

Principal = Annotated[ConsolePrincipal, Depends(resolve_principal)]


def execute_router(state, access, reads) -> tuple[APIRouter, SimpleNamespace]:
    permitted_scope = access.permitted_scope
    authorize_job = access.authorize_job
    read_action = access.read_action
    fleet_projection = reads.fleet_projection
    router = APIRouter()

    def execute_nominations(principal: Principal):
        principal.require("execute:read")
        return sorted([item for item in state.nominations.values()
                       if permitted_scope(principal, "execute:read", item.application_ref)
                       and permitted_scope(principal, "execute:read", item.environment)],
                      key=lambda item: item.nominated_at, reverse=True)

    @router.get("/v1/execute/fleet", response_model=list[FleetDeployment])
    def fleet_inventory(principal: Principal):
        return fleet_projection(principal)

    @router.get("/v1/releases/agents", response_model=list[FleetDeployment])
    def agent_releases(principal: Principal):
        read_action(principal, "releases:read", "build:read", "fleet:read", "execute:read")
        items = enterprise.fleet(state, include_history=True)
        permitted = {
            pair: any(permitted_scope(principal, action, pair[0]) and permitted_scope(principal, action, pair[1])
                      for action in ("releases:read", "build:read", "fleet:read", "execute:read"))
            for pair in {(item.application_ref, item.environment) for item in items}
        }
        native = reads.native_fleet(principal, ("releases:read", "build:read", "fleet:read", "execute:read"))
        return [item for item in items if permitted[(item.application_ref, item.environment)]] + native

    @router.get("/v1/releases", response_model=list[PublishedSDKRelease])
    def published_releases(principal: Principal):
        action = read_action(principal, "releases:read", "build:read")
        if not any(permitted_scope(principal, action, scope.safe_ref) for scope in state.scopes.values()):
            raise HTTPException(403, "An authorized adopter scope is required.")
        document = state.worker_documents.get("published-release")
        return [document.attributes] if document else []

    @router.get("/v1/execute/evidence", response_model=list[EvidenceProjection])
    def evidence(
        principal: Principal,
        journey_ref: str = Query(...),
    ) -> list[EvidenceProjection]:
        principal.require("evidence:query")
        related = [job for job in state.jobs.values() if job.journey_ref == journey_ref]
        if not related:
            raise HTTPException(404, "Evidence journey not found.")
        for job in related:
            authorize_job(principal, job)
            authorize_job(principal, job, "evidence:query")
        return [item for item in state.evidence.values() if item.journey_ref == journey_ref]

    # The assistant reads these two projections with the caller's own authority.
    return router, SimpleNamespace(execute_nominations=execute_nominations,
                                   published_releases=published_releases)
