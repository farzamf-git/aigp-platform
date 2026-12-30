"""Read the authoritative signed-bundle head; author hub or spoke rules and a catalog with an activation."""

from __future__ import annotations

from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import Field

from aigp.core.control_bundle import ControlBundle
from aigp.core.control_catalog import ControlCatalog
from aigp.shared.contracts import ImmutableSchema
from aigp_console_api.auth import ConsolePrincipal, resolve_principal
from aigp_console_api.catalog_validation import CatalogRefused
from aigp_console_api.contracts import ControlActivation
from aigp_console_api.control_bundles import ControlBundleHead

Principal = Annotated[ConsolePrincipal, Depends(resolve_principal)]



# Publish a catalog and rules on the head they were edited on.
class CatalogActivationRequest(ImmutableSchema):
    expected_digest: str = Field(pattern=r"^sha256:[0-9a-f]{64}$")
    catalog: ControlCatalog | None = None  # None: a rules-only publish on the head's catalog, re-checked (T10.6)
    rules: ControlBundle | None = None  # rule fields only; the publisher sets the bundle's identity
    reason: str | None = Field(default=None, min_length=1, max_length=1024)  # the why in the publish receipt


def control_bundle_router(state, authorize_scope, control) -> APIRouter:
    # Full paths, no prefix: route audits read included routes as written.
    """Routes that read and publish control bundles."""
    router = APIRouter(tags=["Control bundles"])

    @router.get("/v1/control/bundles/head", response_model=ControlBundleHead)
    def bundle_head(principal: Principal, scope_ref: str = Query(..., min_length=1, max_length=512)):
        authorize_scope(principal, "control:read", scope_ref)
        head = state.control_bundle_heads.get(scope_ref)
        if head is None:
            raise HTTPException(404, "This scope has no published control bundle.")
        return head

    @router.post("/v1/control/drafts/{draft_ref}/catalog", response_model=ControlActivation)
    def activate_with_catalog(draft_ref: str, request: CatalogActivationRequest,
                              principal: Principal) -> ControlActivation:
        """Activate a draft and publish its catalog, only after ``assert_enforceable`` passes."""
        principal.require("control:activate")
        draft = control.effective(draft_ref)
        # One scope check: authorize_scope returns the decision (a hub grant covers its spoke, CTL-2).
        decision = authorize_scope(principal, "control:activate", draft.manifest.scope_ref)
        try:
            return control.activate(draft_ref, expected_digest=request.expected_digest,
                                    activated_by_ref=principal.identity.subject_key,
                                    authorization_decision_ref=decision,
                                    catalog=request.catalog, rules=request.rules, reason=request.reason)
        except CatalogRefused as error:
            raise HTTPException(422, {"message": "The catalog cannot be enforced.", "findings": [
                item.model_dump(mode="json") for item in error.findings]}) from error
        except LookupError as error:  # the catalog names a resource kind with no read-only lookup
            raise HTTPException(422, str(error)) from error

    return router


__all__ = ["CatalogActivationRequest", "control_bundle_router"]
