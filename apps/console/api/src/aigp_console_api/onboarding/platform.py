"""Approved platform catalogue registration, never inferred runtime admission.

This composition owns application entries in AIGP's scoped catalogue. Other
providers own workload deployment, identity administration, gateway routes,
budget enforcement and ordinary-traffic verification. Their absence cannot
be converted into a successful activation by registering metadata.
"""

from __future__ import annotations

from typing import Literal
from uuid import uuid4

from pydantic import Field, model_validator

from aigp.shared.contracts import ImmutableSchema
from aigp_console_api.onboarding.service import actor, header, invalid
from aigp_console_api.onboarding_contracts import (
    AllocationPolicy,
    ArtifactInventory,
    ArtifactRef,
    BootstrapInputBundleRef,
    ModelHeader,
    SourceBinding,
    canonical_bytes,
    content_digest,
)
from aigp_console_api.onboarding_repository import Write

ENTRY_KIND = "platform-service-entry"
ACTION = "registry:register"


class ApprovedService(ImmutableSchema):
    service_ref: str = Field(min_length=1, max_length=512)
    owner: Literal["contracts", "config", "aws", "identity", "observability", "context", "prompts",
                   "policies", "guardrails", "hitl", "evaluation", "health", "finops",
                   "agentcore_runtime", "inference", "orchestration", "durable", "memory",
                   "cache", "rag", "gateway", "registry", "routing", "deployment", "iam", "ci", "cd"]
    display_name: str = Field(min_length=1, max_length=256)
    provider_binding_ref: str | None = Field(default=None, min_length=1, max_length=512)
    configuration_digest: str = Field(pattern=r"^sha256:[0-9a-f]{64}$")
    policy_ref: str = Field(min_length=1, max_length=512)
    provider: str | None = Field(default=None, min_length=1, max_length=128)
    location_ref: str | None = Field(default=None, min_length=1, max_length=512)


class ApprovedRegistrationProfile(ImmutableSchema):
    allocation_policy: AllocationPolicy
    source_revision: str = Field(min_length=1, max_length=256)
    sdk_release_ref: str = Field(min_length=1, max_length=512)
    services: tuple[ApprovedService, ...] = Field(min_length=1, max_length=32)

    @model_validator(mode="after")
    def exact_profile(self):
        if not self.allocation_policy.application_ref or not self.allocation_policy.scope_ref:
            raise ValueError("Platform registration profiles require exact application/environment scopes")
        if (len(self.allocation_policy.permitted_repository_refs) != 1
                or not self.allocation_policy.permitted_owner_refs
                or not self.allocation_policy.permitted_data_classification_refs):
            raise ValueError("Registration profiles require one exact source and nonempty owner/classification policy")
        if len({service.service_ref for service in self.services}) != len(self.services):
            raise ValueError("Approved service references must be unique")
        return self


class PlatformConfiguration(ImmutableSchema):
    schema_version: Literal["aigp.platform-registration.v1"] = "aigp.platform-registration.v1"
    profiles: tuple[ApprovedRegistrationProfile, ...] = Field(min_length=1, max_length=128)
    # Private deployment-owned actor lookup; never included in public projections.
    actor_usernames: dict[str, str] = Field(default_factory=dict, max_length=1024)

    @model_validator(mode="after")
    def unique_scopes(self):
        scopes = [profile.allocation_policy.scope_ref for profile in self.profiles]
        identities = [(profile.allocation_policy.application_ref, profile.allocation_policy.environment)
                      for profile in self.profiles]
        policies = [profile.allocation_policy.policy_ref for profile in self.profiles]
        if (len(scopes) != len(set(scopes)) or len(identities) != len(set(identities))
                or len(policies) != len(set(policies))):
            raise ValueError("Platform registration profiles require unique scopes and composite identities")
        if any(not key or not value or len(key) > 512 or len(value) > 256
               or key != key.strip() or value != value.strip()
               or any(ord(char) < 32 or ord(char) == 127 for char in key + value)
               for key, value in self.actor_usernames.items()):
            raise ValueError("Platform actor lookup is invalid")
        return self


def registration_configuration_digest(configuration):
    """Preserve approved registration authority when presentation evidence changes.

    Retain every pre-existing configuration field, including actor lookup and
    approved native runtime bindings. Only newly introduced inventory/ownership
    projections are excluded; the separately pinned artifact still protects
    their full content integrity.
    """
    values = configuration.model_dump(
        mode="json", exclude={"resource_inventory", "application_ownership"})
    # Empty optional native seams were absent from already-approved receipts.
    # Any selected adapter/feed authority must still bind those receipt bytes.
    for key in ("application_adapters", "consumer_projection_bindings"):
        if values.get(key) == []:
            values.pop(key)
    if values.get("shared_gateway") is None:
        values.pop("shared_gateway", None)
    # Legacy catalogue/runtime-only registrations have no retention consumer.
    # Keep any selected native feed, Gateway or opaque application adapter bound
    # to the reviewed value; the full pinned artifact always retains the field.
    if not values.get("consumer_projection_bindings") and not values.get("shared_gateway") \
            and not values.get("application_adapters"):
        values.pop("consumer_observation_retention_seconds", None)
    return content_digest(values)


class RegistrationInput(ModelHeader):
    subject: BootstrapInputBundleRef
    service_refs: tuple[str, ...]
    configuration_digest: str
    coverage: Literal["platform-catalogue-registration-only"] = "platform-catalogue-registration-only"


class RegisteredService(ModelHeader):
    application_ref: str
    environment: str
    service: ApprovedService
    content_digest: str
    operation_ref: str
    # This is deliberately a catalogue condition, not a provider observation.
    status: Literal["registered"] = "registered"
    coverage: Literal["platform-catalogue-registration-only"] = "platform-catalogue-registration-only"


def profile_for(configuration, binding):
    profile = next((value for value in configuration.profiles
                    if value.allocation_policy.scope_ref == binding.scope_ref
                    and value.allocation_policy.application_ref == binding.application_ref
                    and value.allocation_policy.environment == binding.environment), None)
    if profile is None:
        raise invalid("No approved registration profile exists for this exact application/environment.",
                      "registration_profile_unavailable", 503)
    policy = profile.allocation_policy
    if (policy.security_domain_ref != binding.security_domain_ref
            or policy.policy_ref != binding.environment_policy_ref
            or policy.source_policy_ref != binding.source_policy_ref
            or policy.platform_baseline_ref != binding.platform_baseline_ref
            or policy.platform_baseline_version != binding.platform_baseline_version
            or policy.platform_baseline_digest != binding.platform_baseline_digest):
        raise invalid("The allocated baseline differs from the approved platform registration profile.",
                      "registration_profile_changed", 409)
    return profile


def artifact(content, *, schema_ref, publisher="service:aigp-platform-registration"):
    data = canonical_bytes(content)
    descriptor = ArtifactRef(
        artifact_ref="artifact:" + content_digest(content).removeprefix("sha256:"),
        digest=content_digest(content), media_type="application/json", size_bytes=len(data),
        schema_ref=schema_ref, publisher_ref=publisher,
    )
    return descriptor, data


class PlatformRegistrationComposition:
    def __init__(self, service, configuration, *, principal_resolver):
        self.service, self.repository, self.configuration = service, service.repository, configuration
        service.platform_registration = self

    def prepare(self, binding, principal, key, envelope):
        self.service._create(envelope)
        principal.require("onboarding:plan", binding.scope_ref)
        principal.require(ACTION, binding.scope_ref)
        previous, _, _ = self.service._existing(
            binding.scope_ref, "onboarding:registration-input", principal, key, envelope)
        if previous:
            return self.service.replay_result(previous, RegistrationInput)
        profile = profile_for(self.configuration, binding)
        requested = set(envelope.payload.service_refs)
        if requested - {item.service_ref for item in profile.services}:
            raise invalid("Requested service is not in this application's approved platform profile.", status=403)
        descriptor, data = artifact({
            "application_ref": binding.application_ref, "environment": binding.environment,
            "scope_ref": binding.scope_ref, "configuration_digest": registration_configuration_digest(self.configuration),
            "services": [item.model_dump(mode="json") for item in profile.services if item.service_ref in requested],
        }, schema_ref="schema:platform-registration-input@v1")
        self.repository.put_artifact(binding.scope_ref, descriptor, data)
        inventory = ArtifactInventory(
            **header(descriptor.artifact_ref, binding.scope_ref, actor(principal)),
            artifact=descriptor, required_read_actions=("onboarding:artifact:read", ACTION),
        )
        existing = self.repository.get(binding.scope_ref, "artifact", descriptor.artifact_ref, ArtifactInventory)
        if existing is not None and existing.artifact != descriptor:
            raise invalid("Approved registration artifact inventory differs.", status=409)
        # A deployment-approved platform metadata source, not application CI.
        source = SourceBinding(
            repository_ref=profile.allocation_policy.permitted_repository_refs[0],
            revision=profile.source_revision, source_artifact=descriptor,
            source_policy_ref=profile.allocation_policy.source_policy_ref,
            sdk_release_ref=profile.sdk_release_ref,
        )
        result = RegistrationInput(
            **header("registration-input:" + str(uuid4()), binding.scope_ref, actor(principal)),
            subject=BootstrapInputBundleRef(
                kind="bootstrap-input-bundle", input_artifact=descriptor, approved_source_binding=source,
                quarantine_policy_ref=profile.allocation_policy.policy_ref,
            ),
            service_refs=tuple(sorted(requested)), configuration_digest=registration_configuration_digest(self.configuration),
        )
        writes = (Write(binding.scope_ref, "registration-input", result.ref, result),)
        if existing is None:
            writes += (Write(binding.scope_ref, "artifact", inventory.ref, inventory),)
        return self.service._commit(binding.scope_ref, "onboarding:registration-input",
                                    principal, key, envelope, writes, "registration-input", result)
