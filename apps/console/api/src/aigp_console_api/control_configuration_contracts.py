"""Console projections of configuration contracts owned by AIGP capabilities."""
from __future__ import annotations

from datetime import datetime
from enum import StrEnum
from typing import Any, Literal

from pydantic import AwareDatetime, Field, model_validator

from aigp.shared.config.canonical import canonical_bytes
from aigp.shared.contracts import ImmutableSchema
from aigp_console_api.contracts import Reference

_DIGEST = r"^sha256:[0-9a-f]{64}$"


class ControlConfigurationField(ImmutableSchema):
    name: str
    label: str
    required: bool
    type: str
    description: str
    enum_values: tuple[str, ...] = ()
    default_value: Any = None


class ControlConfigurationRecord(ImmutableSchema):
    application_ref: Reference
    capability: str
    version: int = Field(ge=1)
    configuration: dict[str, Any]
    digest: str
    updated_at: datetime
    updated_by_ref: Reference


class ControlConfigurationEntry(ImmutableSchema):
    capability: str
    label: str
    profile_refs: tuple[Reference, ...] = ()
    source_path: str
    schema_name: str
    configuration_schema: dict[str, Any]
    fields: tuple[ControlConfigurationField, ...]
    configuration: dict[str, Any] | None = None
    version: int = 0
    digest: str | None = None
    status: Literal["configured", "binding-only", "not-configured"]
    apply_status: Literal["recorded-for-certification", "not-applied"]
    inherited: Literal[True] = True
    required: bool


class IdentityDirectoryUser(ImmutableSchema):
    user_ref: Reference
    enabled: bool
    status: str


class IdentityDirectoryGroup(ImmutableSchema):
    group_ref: Reference
    actions: tuple[str, ...]
    scope_refs: tuple[str, ...]
    users: tuple[IdentityDirectoryUser, ...] = ()
    membership_complete: bool = False


class IdentityConfiguration(ImmutableSchema):
    provider_kind: str
    issuer: str | None = None
    client_ids: tuple[str, ...] = ()
    required_oauth_scope: str | None = None
    scope_claim: str
    security_domain_ref: str | None = None
    groups: tuple[IdentityDirectoryGroup, ...] = ()
    pool_configuration: dict[str, Any] = Field(default_factory=dict)
    client_configurations: tuple[dict[str, Any], ...] = ()
    identity_providers: tuple[dict[str, Any], ...] = ()
    directory_status: Literal["available", "unavailable", "not-configured"]
    directory_reason: str
    source: str
    observed_at: datetime | None = None
    management_status: Literal["external-identity-administrator"] = "external-identity-administrator"


class ControlConfigurationProjection(ImmutableSchema):
    application_ref: Reference
    governance_digest: str
    configuration_digest: str | None = None
    entries: tuple[ControlConfigurationEntry, ...]
    identity: IdentityConfiguration


# --- Layered control-set store (roadmap 1.1, built by 2.E) ---------------------------------------------------------
# Control edits never create a hub version: each save is a signed, versioned, audited control-set version per level.
# Spokes and use cases may only tighten the hub (CTL-2 plus a use-case layer); the store, not this contract, decides
# what "tighter" means per field.

class ControlLevel(StrEnum):
    HUB = "hub"
    SPOKE = "spoke"
    USE_CASE = "use-case"


class ControlSetVersion(ImmutableSchema):
    """One saved control set: signed with the release key, audited, applied at runtime."""
    schema_version: Literal["aigp.console.control-set.v1"] = "aigp.console.control-set.v1"
    level: ControlLevel
    scope_ref: Reference  # "hub", "spoke:<id>" or "use-case:<id>"
    version: int = Field(ge=1)
    digest: str = Field(pattern=_DIGEST)  # over the canonical control set
    signature_ref: Reference  # the KMS signature over digest; the Gateway refuses a set without a valid one
    signing_key_ref: Reference
    author_ref: Reference
    created_at: AwareDatetime
    audit_ref: Reference
    reason: str = Field(min_length=1, max_length=1024)


class ControlFieldLayers(ImmutableSchema):
    """One control field across the layers. None means the layer does not set it (inherits)."""
    field: str = Field(min_length=1, max_length=256)
    hub: Any = None
    spoke: Any = None
    use_case: Any = None
    in_effect: Any = None
    in_effect_level: ControlLevel | None = None  # None: no layer sets it yet
    tightenable: bool = False  # a spoke or a use case may set it (control_sets.TIGHTENABLE); else hub-only


class LayeredControlRead(ImmutableSchema):
    """GET the layered controls of a use case: each level's signed head plus the value in effect per field."""
    schema_version: Literal["aigp.console.control-layers.v1"] = "aigp.console.control-layers.v1"
    use_case_ref: Reference  # or "hub" / "spoke:<id>" for a level read with no use case
    spoke_ref: Reference | None = None  # None: a hub read
    hub: ControlSetVersion | None = None  # None: no hub control set is saved yet (the hub editor saves v1)
    spoke: ControlSetVersion | None = None
    use_case: ControlSetVersion | None = None
    fields: tuple[ControlFieldLayers, ...]
    observed_at: AwareDatetime

    @model_validator(mode="after")
    def _levels_match(self):
        for head, level in ((self.hub, ControlLevel.HUB), (self.spoke, ControlLevel.SPOKE),
                            (self.use_case, ControlLevel.USE_CASE)):
            if head is not None and head.level != level:
                raise ValueError(f"The {level} head must be a {level} control set")
        if len({item.field for item in self.fields}) != len(self.fields):
            raise ValueError("Each control field appears once")
        return self


class MemberApply(ImmutableSchema):
    """One member use case after a save: its re-rendered settings applied as the executor, or why not."""
    use_case_ref: Reference
    outcome: str = Field(min_length=1, max_length=64)  # the settings run's outcome, "unchanged" or "not applied"
    settings_artifact_digest: str | None = Field(default=None, max_length=80)
    reason: str | None = Field(default=None, max_length=2048)


class ControlSetSaved(ControlSetVersion):
    """POST /v1/control/control-sets: the saved version (the Controller's save is the approval) and each member use
    case's re-applied settings."""
    applied: tuple[MemberApply, ...] = ()


class ControlSetSave(ImmutableSchema):
    """Save a control set at one level. Optimistic: expected_version is the head on screen (0 for the first save)."""
    level: ControlLevel
    scope_ref: Reference
    expected_version: int = Field(ge=0)
    controls: dict[str, Any]
    reason: str = Field(min_length=1, max_length=1024)


def control_set_payload(record: ControlSetVersion, controls: dict[str, Any]) -> bytes:
    """The exact bytes a control set's signature covers; ``record.digest`` is their content digest."""
    return canonical_bytes({"schema_version": record.schema_version, "level": record.level.value,
                            "scope_ref": record.scope_ref, "version": record.version, "controls": controls})


class SignedControlSet(ImmutableSchema):
    """One level's control-set head as the Gateway reads it: the audited record, its controls and the KMS signature."""
    record: ControlSetVersion
    controls: dict[str, Any] = Field(max_length=128)
    signature: str = Field(min_length=1, max_length=1024)  # base64 of the KMS ECDSA signature over the payload digest

    @property
    def version(self) -> int:  # the store's CAS reads ``version`` (work.document_version)
        return self.record.version
