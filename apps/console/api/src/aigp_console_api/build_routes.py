"""Build systems, candidates and CI routes."""

from __future__ import annotations

from typing import Annotated

from fastapi import APIRouter, Depends, Header, HTTPException, Query, status

from aigp.shared.contracts import ImmutableSchema
from aigp_console_api import (
    enterprise,
)
from aigp_console_api.auth import ConsolePrincipal, development_auth, resolve_principal
from aigp_console_api.contracts import (
    AgenticSystemManifest,
    ConsoleJob,
    ReleaseCandidate,
    SubmitForChecksRequest,
)

Principal = Annotated[ConsolePrincipal, Depends(resolve_principal)]


# The CI job and, once certified, its release candidate.
class CIRunResponse(ImmutableSchema):
    job: ConsoleJob
    candidate: ReleaseCandidate | None = None


def build_router(state, access, build) -> APIRouter:
    """Routes of the Build plane: systems, CI runs and candidates."""
    authorize_scope = access.authorize_scope
    permitted_scope = access.permitted_scope
    router = APIRouter()

    @router.post("/v1/build/systems", response_model=AgenticSystemManifest, status_code=201)
    def save_system(
        manifest: AgenticSystemManifest,
        principal: Principal,
    ) -> AgenticSystemManifest:
        authorize_scope(principal, "build:edit", manifest.application_ref)
        activation = state.activations.get(manifest.application_ref)
        if activation and (activation.profile_ref, activation.digest) != (
            manifest.control_profile_ref, manifest.control_profile_digest,
        ):
            raise HTTPException(422, "Build cannot change universal Control bindings. Select the active profile.")
        profile = state.profiles.get(manifest.control_profile_ref)
        if profile:
            enterprise.assert_profile_governance(state, profile, application_ref=manifest.application_ref)
        current = state.systems.get(manifest.system_ref)
        if current:
            authorize_scope(principal, "build:edit", current.application_ref)
            if current.application_ref != manifest.application_ref:
                raise HTTPException(409, "A system cannot change its owning scope.")
        return build.save(manifest)

    @router.get("/v1/build/systems", response_model=list[AgenticSystemManifest])
    def list_systems(principal: Principal) -> list[AgenticSystemManifest]:
        principal.require("build:read")
        return [
            item
            for item in state.systems.values()
            if permitted_scope(principal, "build:read", item.application_ref)
        ]

    @router.post("/v1/build/systems/{system_ref:path}/ci-runs", response_model=CIRunResponse)
    def submit_ci(
        system_ref: str,
        request: SubmitForChecksRequest,  # Build > Submit for checks: refused unless "UAT passed" is ticked
        principal: Principal,
        idempotency_key: Annotated[str | None, Header(min_length=1, max_length=512)] = None,
    ) -> CIRunResponse:
        principal.require("build:submit-ci")
        if not idempotency_key:
            raise HTTPException(
                status.HTTP_400_BAD_REQUEST,
                "Idempotency-Key is required for mutations",
            )
        manifest = state.systems.get(system_ref)
        if manifest is None:
            raise HTTPException(status.HTTP_404_NOT_FOUND, "system manifest not found")
        authorize_scope(principal, "build:submit-ci", manifest.application_ref)
        source_revision = state.source_revisions.get(request.source_provider_ref)
        if source_revision is None:
            if not development_auth():
                raise HTTPException(422, "Source provider has no adopter-resolved revision.")
            source_revision = f"{request.source_provider_ref}:{manifest.digest}"
        job, candidate = build.submit_ci(
            system_ref,
            requested_by_ref=principal.identity.subject_key,
            source_revision=source_revision,
            idempotency_key=idempotency_key,
        )
        return CIRunResponse(job=job, candidate=candidate)

    @router.get("/v1/build/candidates", response_model=list[ReleaseCandidate])
    def list_candidates(
        principal: Principal,
        application_ref: str | None = Query(default=None),
    ) -> list[ReleaseCandidate]:
        principal.require("build:read")
        if application_ref is not None:
            authorize_scope(principal, "build:read", application_ref)
            scope = state.scopes.get(application_ref)
            if scope is None or scope.scope_type != "application":
                raise HTTPException(403, "An authorized registered application scope is required.")
        return [
            candidate
            for candidate in state.candidates.values()
            if candidate.candidate_ref not in state.archives
            and (
                (system := state.candidate_systems.get(candidate.candidate_ref) or state.systems.get(candidate.system_ref)) is not None
                and (application_ref is None or system.application_ref == application_ref)
                and permitted_scope(principal, "build:read", system.application_ref)
            )
        ]

    @router.get("/v1/build/candidates/{candidate_ref:path}", response_model=ReleaseCandidate)
    def get_candidate(candidate_ref: str, principal: Principal) -> ReleaseCandidate:
        principal.require("build:read")
        candidate = state.candidates.get(candidate_ref)
        if candidate is None:
            raise HTTPException(status.HTTP_404_NOT_FOUND, "release candidate not found")
        system = state.candidate_systems.get(candidate.candidate_ref) or state.systems.get(candidate.system_ref)
        if system is None:
            raise HTTPException(status.HTTP_409_CONFLICT, "candidate system is unavailable")
        authorize_scope(principal, "build:read", system.application_ref)
        return candidate


    return router
