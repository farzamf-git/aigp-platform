"""Control configuration, draft, profile and activation routes."""

from __future__ import annotations

from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException, Query, Request, status
from pydantic import Field

from aigp.core import ControlProfileManifest
from aigp.shared.contracts import ImmutableSchema
from aigp_console_api.auth import ConsolePrincipal, resolve_principal
from aigp_console_api.build_review_routes import HelperAgentRequest, Proposal, run_helper_agent
from aigp_console_api.contracts import (
    ControlActivation,
    ControlDraft,
    ControlEvent,
    Reference,
)

Principal = Annotated[ConsolePrincipal, Depends(resolve_principal)]


# A new draft manifest with the revision it was edited on.
class DraftUpdate(ImmutableSchema):
    manifest: ControlProfileManifest
    expected_revision: int = Field(ge=1)


# Activate a draft by its digest on the head version it was edited on.
class ActivationRequest(ImmutableSchema):
    expected_digest: str = Field(pattern=r"^sha256:[0-9a-f]{64}$")
    # CON-4: the bundle head version the Controller edited on (0: none yet); a moved head is refused with 409.
    expected_head_version: int | None = Field(default=None, ge=0)


# Roll a scope back to an earlier profile.
class RollbackRequest(ImmutableSchema):
    scope_ref: Reference


def control_router(state, access, control) -> APIRouter:
    """Routes of the Control plane: drafts, simulation, impact, activation and rollback."""
    authorize_scope = access.authorize_scope
    permitted_scope = access.permitted_scope
    router = APIRouter()

    # T7.10: the Control helper agents; each proposes for the Controller and never gates, writes or enforces.
    @router.post("/v1/control/drafts/contradiction-check", response_model=Proposal)
    def contradiction_check(request: HelperAgentRequest, principal: Principal, http: Request) -> Proposal:
        return run_helper_agent("contradiction_check", request, principal, state=state, authorize_scope=authorize_scope, http=http)

    @router.post("/v1/control/policy-drafting", response_model=Proposal)
    def policy_drafting(request: HelperAgentRequest, principal: Principal, http: Request) -> Proposal:
        return run_helper_agent("policy_drafting", request, principal, state=state, authorize_scope=authorize_scope, http=http)

    @router.post("/v1/control/drafts", response_model=ControlDraft, status_code=201)
    def create_control_draft(
        manifest: ControlProfileManifest,
        principal: Principal,
    ) -> ControlDraft:
        authorize_scope(principal, "control:draft", manifest.scope_ref)
        return control.create_draft(manifest)

    @router.get("/v1/control/profiles", response_model=list[ControlProfileManifest])
    def list_control_profiles(
        principal: Principal,
        scope_ref: str | None = Query(default=None),
    ) -> list[ControlProfileManifest]:
        principal.require("control:read")
        if scope_ref is not None:
            authorize_scope(principal, "control:read", scope_ref)
        return [
            item
            for item in state.profiles.values()
            if (scope_ref is None or item.scope_ref == scope_ref)
            and permitted_scope(principal, "control:read", item.scope_ref)
        ]

    @router.get(
        "/v1/control/profiles/{profile_ref:path}",
        response_model=ControlProfileManifest,
    )
    def get_control_profile(
        profile_ref: str,
        principal: Principal,
    ) -> ControlProfileManifest:
        principal.require("control:read")
        profile = state.profiles.get(profile_ref)
        if profile is None:
            raise HTTPException(status.HTTP_404_NOT_FOUND, "control profile not found")
        authorize_scope(principal, "control:read", profile.scope_ref)
        return profile

    @router.patch("/v1/control/drafts/{draft_ref}", response_model=ControlDraft)
    def update_control_draft(
        draft_ref: str,
        request: DraftUpdate,
        principal: Principal,
    ) -> ControlDraft:
        principal.require("control:draft")
        current = control.effective(draft_ref)
        authorize_scope(principal, "control:draft", current.manifest.scope_ref)
        if current.manifest.scope_ref != request.manifest.scope_ref:
            raise HTTPException(409, "A draft cannot change its owning scope.")
        return control.update_draft(
            draft_ref,
            manifest=request.manifest,
            expected_revision=request.expected_revision,
        )

    @router.post("/v1/control/drafts/{draft_ref}/activate", response_model=ControlActivation)
    def activate_control(
        draft_ref: str,
        request: ActivationRequest,
        principal: Principal,
    ) -> ControlActivation:
        principal.require("control:activate")
        draft = control.effective(draft_ref)
        authorization_decision_ref = authorize_scope(principal, "control:activate", draft.manifest.scope_ref)
        return control.activate(
            draft_ref,
            expected_digest=request.expected_digest,
            activated_by_ref=principal.identity.subject_key,
            authorization_decision_ref=authorization_decision_ref,
            expected_head_version=request.expected_head_version,
        )

    @router.post(
        "/v1/control/profiles/{profile_ref:path}/rollback",
        response_model=ControlActivation,
    )
    def rollback_control(
        profile_ref: str,
        request: RollbackRequest,
        principal: Principal,
    ) -> ControlActivation:
        authorization_decision_ref = authorize_scope(principal, "control:activate", request.scope_ref)
        return control.rollback(
            profile_ref,
            scope_ref=request.scope_ref,
            activated_by_ref=principal.identity.subject_key,
            authorization_decision_ref=authorization_decision_ref,
        )

    @router.get("/v1/control/events", response_model=list[ControlEvent])
    def control_events(
        principal: Principal,
        scope_ref: str = Query(...),
    ) -> list[ControlEvent]:
        authorize_scope(principal, "control:read", scope_ref)
        return [
            item
            for item in state.control_events.values()
            if item.scope_ref == scope_ref
        ]

    return router
