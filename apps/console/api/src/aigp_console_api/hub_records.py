"""Control > Catalogue hub records: AIGP's own Agent Registry records, listed, created, edited and removed directly.

Use cases' records belong to their stacks (Build changes them); hub records have no stack, so the Controller writes
them here. A record is written only when it meets the hub record design (``registry_visibility.record_design_result``)
and its ``customMetadata.use_case`` is the hub scope. The registries are the Console's stage registries
(``AIGP_AGENT_REGISTRY_ARNS``, mapped by their ``aigp:stage`` tag). Only CUSTOM records are written: the other kinds
need a typed descriptor (an A2A card, an MCP server) the form does not collect.
"""
from __future__ import annotations

import json
import os
from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, ConfigDict, Field, ValidationError

from aigp_console_api import registry_visibility
from aigp_console_api.auth import ConsolePrincipal, resolve_principal
from aigp_console_api.build_review import RuleStatus

Principal = Annotated[ConsolePrincipal, Depends(resolve_principal)]
# shortcut: GetRegistryRecord per listed record to read its use_case; add a metadata filter when the registry has one.
MAX_RECORDS = 100


class HubRecordRequest(BaseModel):
    """Add a record (``record_id`` unset) or Edit one (``record_id`` set) in one stage registry."""
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)
    stage: str = Field(min_length=1, max_length=64)
    record_id: str | None = Field(default=None, min_length=1, max_length=128)
    name: str = Field(min_length=1, max_length=255)
    record_type: str = Field(min_length=1, max_length=32)
    display_name: str | None = Field(default=None, max_length=255)
    description: str = Field(min_length=1, max_length=4096)
    metadata: dict[str, str] = Field(default_factory=dict, max_length=32)


def _controls(state) -> dict:
    from aigp_console_api.control_sets import HUB, heads

    hub = heads(state).get(HUB)
    return dict(hub.controls) if hub else {}


def design_result(body: HubRecordRequest, hub_scope_ref: str, controls: dict, metadata_keys=None):
    """The hub record design check on the record as one RegistryRecord resource (the rule Build's templates meet)."""
    properties = {"Name": body.name, "RecordType": body.record_type.upper(), "Description": body.description,
                  "CustomMetadata": {**body.metadata, "use_case": hub_scope_ref}}
    if body.display_name:
        properties["DisplayName"] = body.display_name
    template = {"Resources": {"Record": {"Type": "AWS::AgentRegistry::RegistryRecord", "Properties": properties}}}
    return registry_visibility.record_design_result(json.dumps(template), hub_scope_ref, controls, metadata_keys)


def hub_records_router(state, access, *, control=None, registries=None, hub_scope_ref: str | None = None) -> APIRouter:
    """``control``: AgentRegistryControlPlane (None: 503); ``registries()``: stage -> registry id."""
    router = APIRouter(tags=["Hub records"])

    def need(principal, action: str) -> tuple[str, dict]:
        principal.require(action)
        if control is None or registries is None or not hub_scope_ref:
            raise HTTPException(503, "No stage Agent Registry or hub scope is configured for this Console.")
        access.authorize_scope(principal, action, hub_scope_ref)
        try:
            return hub_scope_ref, registries()
        except Exception as error:  # the AWS error class, never an empty list
            raise HTTPException(502, f"Agent Registry tags: {type(error).__name__}: {error}"[:2048]) from error

    def hub_record(registry_id: str, record_id: str) -> dict | None:
        record = control.get_record(registry_id, record_id)
        return record if (record.get("customMetadata") or {}).get("use_case") == hub_scope_ref else None

    @router.get("/v1/control/hub-records")
    def list_hub_records(principal: Principal) -> dict:
        """Every hub record of the stage registries (ListRegistryRecords, then GetRegistryRecord), and the design."""
        hub, stages = need(principal, "control:read")
        try:
            kinds = sorted(registry_visibility.allowed_kinds(state))
        except registry_visibility.RegistryKindsInvalid as error:
            raise HTTPException(503, str(error)) from error
        rows = []
        try:
            for stage, registry_id in sorted(stages.items()):
                for item in control.list_records(registry_id)[:MAX_RECORDS]:
                    record = hub_record(registry_id, item["recordId"])
                    if record is not None:
                        rows.append({"name": record.get("name"), "record_type": record.get("recordType"),
                                     "use_case": hub, "spoke": None, "status": record.get("status"),
                                     "updated_at": record.get("updatedAt"), "stage": stage, "hub": True,
                                     "record_id": item["recordId"], "record": record})
        except Exception as error:  # the AWS error verbatim
            raise HTTPException(502, f"{type(error).__name__}: {error}"[:2048]) from error
        controls = _controls(state)
        return {"stages": sorted(stages), "kinds": kinds, "records": rows,
                "required_metadata": [key for key in registry_visibility.required_metadata() if key != "use_case"],
                "required_fields": list(controls.get(registry_visibility.REQUIRED_FIELDS_FIELD) or ()),
                "name_prefix": controls.get(registry_visibility.NAME_PREFIX_FIELD)}

    @router.post("/v1/control/hub-records")
    def save_hub_record(body: HubRecordRequest, principal: Principal) -> dict:
        """Create (CreateRegistryRecord) or edit (UpdateRegistryRecord) one CUSTOM hub record that meets the design."""
        from aigp.control_plane.registry import CustomManifest, RegistrationRequirements
        from aigp.control_plane.registry.registration.descriptors import (
            CUSTOM_METADATA_FIELDS,
            aws_create_record_params,
        )

        hub, stages = need(principal, "control:write")
        registry_id = stages.get(body.stage)
        if registry_id is None:
            raise HTTPException(422, f"No Agent Registry is tagged aigp:stage={body.stage}.")
        if body.record_type.upper() != "CUSTOM":
            raise HTTPException(422, "The Console writes CUSTOM hub records only; other kinds need their descriptor.")
        design = design_result(body, hub, _controls(state))
        if design.status != RuleStatus.MET:
            raise HTTPException(422, {"message": "The record does not meet the hub record design.",
                                      "status": str(design.status), "reason": design.reason})
        unknown = sorted(set(body.metadata) - set(CUSTOM_METADATA_FIELDS))
        if unknown:
            raise HTTPException(422, f"Unknown metadata keys: {unknown}; known: {sorted(CUSTOM_METADATA_FIELDS)}")
        values = {CUSTOM_METADATA_FIELDS[key]: value for key, value in body.metadata.items() if value}
        if "keywords" in values:
            values["keywords"] = tuple(item.strip() for item in values["keywords"].split(",") if item.strip())
        try:
            manifest = CustomManifest(name=body.name, display_name=body.display_name or None,
                                      description=body.description, payload={"kind": "aigp-hub-record"},
                                      requirements=RegistrationRequirements(**values, use_case_ref=hub))
        except ValidationError as error:
            raise HTTPException(422, error.errors(include_url=False, include_context=False)) from error
        try:
            if body.record_id:
                if hub_record(registry_id, body.record_id) is None:
                    raise HTTPException(404, "No hub record with this ID in that registry.")
                control.update_record(registry_id, body.record_id, manifest)
                record_id = body.record_id
            else:
                record_id = control.client().create_registry_record(
                    **aws_create_record_params(registry_id, manifest))["recordId"]
            # The stage registries have no auto-approval rule, and the Controller is the approver for hub records:
            # submit, then approve, in the same save, so the record never stays DRAFT.
            control.submit_for_approval(registry_id, record_id)
            control.update_status(registry_id, record_id, status="APPROVED",
                                  reason=f"Hub record saved by the Controller {principal.identity.subject_key}"[:256])
        except HTTPException:
            raise
        except Exception as error:  # the AWS error verbatim
            raise HTTPException(502, f"{type(error).__name__}: {error}"[:2048]) from error
        return {"stage": body.stage, "record_id": record_id, "name": body.name}

    @router.delete("/v1/control/hub-records/{stage}/{record_id}")
    def remove_hub_record(stage: str, record_id: str, principal: Principal) -> dict:
        """Remove one hub record (DeleteRegistryRecord); a use case's record is refused (Build owns it)."""
        _, stages = need(principal, "control:write")
        registry_id = stages.get(stage)
        if registry_id is None:
            raise HTTPException(422, f"No Agent Registry is tagged aigp:stage={stage}.")
        try:
            if hub_record(registry_id, record_id) is None:
                raise HTTPException(404, "No hub record with this ID in that registry; use-case records change in Build.")
            control.delete_record(registry_id, record_id)
        except HTTPException:
            raise
        except Exception as error:  # the AWS error verbatim
            raise HTTPException(502, f"{type(error).__name__}: {error}"[:2048]) from error
        return {"stage": stage, "record_id": record_id, "removed": True}

    return router


def hub_records_from_environment(state, access, environ=os.environ) -> APIRouter:
    """The router on the Console's stage registries; 503 routes when none is configured. No AWS call here."""
    arns, region = environ.get("AIGP_AGENT_REGISTRY_ARNS"), environ.get("AWS_REGION")
    # The hub scope ref, read as build_review_router reads it.
    hub = environ.get("AIGP_GUARDRAILS", "").strip() or None
    if not arns or not region:
        return hub_records_router(state, access, hub_scope_ref=hub)
    from aigp.control_plane.registry import AgentRegistryControlPlane

    control = AgentRegistryControlPlane(region)
    return hub_records_router(state, access, control=control, registries=lambda: control.stage_registries(arns),
                              hub_scope_ref=hub)


__all__ = ["HubRecordRequest", "design_result", "hub_records_from_environment", "hub_records_router"]
