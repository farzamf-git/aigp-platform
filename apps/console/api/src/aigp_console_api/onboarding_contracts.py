"""Closed, versioned contracts for scoped application onboarding.

These records describe intent and evidence. None of them confer provider
authority, and publication never implies that ordinary traffic is admitted.
"""

from __future__ import annotations

from datetime import UTC, datetime
from enum import StrEnum
from typing import Annotated, Literal

from pydantic import (
    AwareDatetime,
    Field,
    StrictBool,
    StrictInt,
    field_validator,
    model_validator,
)

from aigp.shared.config.canonical import canonical_bytes as canonical_bytes
from aigp.shared.config.canonical import content_digest as content_digest
from aigp.shared.contracts import ImmutableSchema
from aigp_console_api.contracts import Reference

# The pre-v10 plan window; kept only because the Console Temporal routing-plan route still returns OnboardingPlan.
CONSOLE_PLAN_MAX_SECONDS = 20 * 60
Digest = Annotated[str, Field(pattern=r"^sha256:[0-9a-f]{64}$")]
Revision = Annotated[StrictInt, Field(ge=0)]
PositiveRevision = Annotated[StrictInt, Field(ge=1)]
SafeCode = Annotated[str, Field(min_length=1, max_length=128, pattern=r"^[a-zA-Z0-9_.:-]+$")]
Environment = Annotated[str, Field(pattern=r"^environment:[A-Za-z0-9_.:-]+$", max_length=512)]
Purpose = Literal["bootstrap", "contract_publication", "registration", "activation", "retirement", "compensation", "runtime_routing"]


# Common header of every stored onboarding record: ref, scope, revision and audit times.
class ModelHeader(ImmutableSchema):
    schema_version: Literal["aigp.onboarding.v1"] = "aigp.onboarding.v1"
    ref: Reference
    scope_ref: Reference
    revision: PositiveRevision = 1
    created_at: AwareDatetime
    created_by_ref: Reference
    updated_at: AwareDatetime
    updated_by_ref: Reference

    @field_validator("created_at", "updated_at")
    @classmethod
    def utc(cls, value: datetime) -> datetime:
        """Normalise a timestamp to UTC."""
        return value.astimezone(UTC)

    @model_validator(mode="after")
    def ordered_times(self):
        """Refuse an update time before the creation time."""
        if self.updated_at < self.created_at:
            raise ValueError("updated_at precedes creation")
        return self


# A content-addressed artifact: reference, digest, media type and size.
class ArtifactRef(ImmutableSchema):
    artifact_ref: Reference
    digest: Digest
    media_type: Annotated[str, Field(min_length=1, max_length=128)]
    size_bytes: Annotated[StrictInt, Field(ge=0, le=16 * 1024 * 1024)]
    schema_ref: Reference
    publisher_ref: Reference
    signature_ref: Reference | None = None


# The approved source repository, revision and SDK release a draft builds from.
class SourceBinding(ImmutableSchema):
    repository_ref: Reference
    revision: Annotated[str, Field(min_length=1, max_length=256)]
    source_artifact: ArtifactRef
    source_policy_ref: Reference
    sdk_release_ref: Reference


# One platform service allocated to an application, with its binding state.
class ServiceAllocation(ImmutableSchema):
    service_ref: Reference
    allocation_ref: Reference
    application_entry_ref: Reference
    owner_ref: Reference
    allocation_policy_ref: Reference
    binding_revision: PositiveRevision
    state: Literal["reserved", "verified", "released"]
    provider_binding_ref: Reference | None = None

    @model_validator(mode="after")
    def verified_handle(self):
        """Refuse a verified allocation that has no provider binding."""
        if self.state == "verified" and self.provider_binding_ref is None:
            raise ValueError("Verified allocation requires an actual provider binding")
        return self


# An output one planned effect produces for another effect to consume.
class PlannedOutputRef(ImmutableSchema):
    producing_effect_id: SafeCode
    owner: SafeCode
    output_key: SafeCode
    expected_schema_ref: Reference
    consumer_field_path: Reference
    resolution_policy_ref: Reference


# One observed subject a plan depends on, with the fence that detects its change.
class ReadSetSubject(ImmutableSchema):
    subject_ref: Reference
    subject_kind: SafeCode
    logical_revision: Revision | None = None
    digest: Digest | None = None
    provider_version: Annotated[str, Field(min_length=1, max_length=512)] | None = None
    observed_at: AwareDatetime
    expires_at: AwareDatetime | None = None
    invalidation_rule_ref: Reference
    unsupported_precondition_policy_ref: Reference | None = None

    @model_validator(mode="after")
    def authoritative_fence(self):
        """Require at least one fence value and an expiry after the observation."""
        if all(value is None for value in (
            self.logical_revision, self.digest, self.provider_version,
            self.unsupported_precondition_policy_ref,
        )):
            raise ValueError("Read-set subject lacks an authoritative fence")
        if self.expires_at is not None and self.expires_at <= self.observed_at:
            raise ValueError("Read-set expiry must follow observation")
        return self


# Reference to an effect's owner-schema payload artifact.
class EffectPayloadRef(ImmutableSchema):
    kind: SafeCode
    owner_schema_ref: Reference
    owner_schema_version: Annotated[str, Field(min_length=1, max_length=128)]
    input_artifact: ArtifactRef


# What must still hold before an effect runs: receipts, grants, read set and target epoch.
class EffectPrecondition(ImmutableSchema):
    ownership_receipt_ref: Reference
    required_grant_actions: tuple[SafeCode, ...] = Field(min_length=1, max_length=32)
    read_set_subject_refs: tuple[Reference, ...] = Field(default=(), max_length=256)
    target_epoch: Revision
    provider_precondition_artifact: ArtifactRef | None = None
    conflict_policy_ref: Reference


# A check that must pass on a subject before the plan counts as verified.
class VerificationRequirement(ImmutableSchema):
    check_id: SafeCode
    check_version: Annotated[str, Field(min_length=1, max_length=128)]
    owner: SafeCode
    subject_binding_ref: Reference
    subject_digest: Digest
    required: StrictBool = True
    freshness_policy_ref: Reference
    evidence_schema_ref: Reference
    verification_adapter_ref: Reference


# How a plan's owned effects are reversed.
class CompensationPolicy(ImmutableSchema):
    mode: Literal["none", "conditional", "separately_approved"]
    owned_effect_ids: tuple[SafeCode, ...] = Field(default=(), max_length=128)
    expected_postcondition_rule_ref: Reference
    compensation_payload_refs: tuple[EffectPayloadRef, ...] = Field(default=(), max_length=128)
    current_authority_required: StrictBool = True

    @model_validator(mode="after")
    def authority_required(self):
        """Refuse a compensation policy that does not require current authority."""
        if not self.current_authority_required:
            raise ValueError("Compensation always requires current authority")
        return self


# Plan subject for bootstrap: the input bundle and its declared outputs.
class BootstrapInputBundleRef(ImmutableSchema):
    kind: Literal["bootstrap-input-bundle"]
    input_artifact: ArtifactRef
    approved_source_binding: SourceBinding
    declared_output_refs: tuple[PlannedOutputRef, ...] = Field(default=(), max_length=128)
    quarantine_policy_ref: Reference


# Plan subject for contract publication: schema and validator manifests.
class ContractPublicationBundleRef(ImmutableSchema):
    kind: Literal["contract-publication-bundle"]
    approved_source_binding: SourceBinding
    schema_manifest: ArtifactRef
    validator_manifest: ArtifactRef
    contract_policy_ref: Reference
    source_model_ci_attestation_ref: Reference


# Plan subject naming an effective binding snapshot by ref and digest.
class EffectiveBindingSnapshotRef(ImmutableSchema):
    kind: Literal["effective-binding-snapshot"]
    snapshot_ref: Reference
    snapshot_digest: Digest


# Plan subject for runtime routing: the input artifact and runtime binding.
class RuntimeRoutingSubjectRef(ImmutableSchema):
    kind: Literal["runtime-routing-input"]
    input_artifact: ArtifactRef
    runtime_binding_ref: Reference


# Plan subject for compensation: the original plan, its owned effects and observations.
class CompensationSubjectRef(ImmutableSchema):
    kind: Literal["compensation-subject"]
    original_plan_ref: Reference
    original_plan_digest: Digest
    original_operation_ref: Reference
    owned_effect_refs: tuple[Reference, ...] = Field(min_length=1, max_length=128)
    recorded_postcondition_verification_refs: tuple[Reference, ...] = Field(max_length=128)
    current_target_observation_refs: tuple[Reference, ...] = Field(min_length=1, max_length=128)
    compensation_artifact: ArtifactRef
    retention_policy_ref: Reference


# Plan subject for retirement: the environment binding, its inventory and policies.
class RetirementSubjectRef(ImmutableSchema):
    kind: Literal["retirement-subject"]
    environment_binding_ref: Reference
    environment_binding_revision: PositiveRevision
    owned_inventory: ArtifactRef
    outstanding_operation_refs: tuple[Reference, ...] = Field(default=(), max_length=128)
    drain_policy_ref: Reference
    financial_reconciliation_policy_ref: Reference
    retention_policy_ref: Reference
    latest_snapshot_ref: Reference | None = None
    readiness_ref: Reference | None = None


PlanSubject = Annotated[
    BootstrapInputBundleRef | ContractPublicationBundleRef | EffectiveBindingSnapshotRef
    | CompensationSubjectRef | RetirementSubjectRef | RuntimeRoutingSubjectRef,
    Field(discriminator="kind"),
]


# One effect in a plan: owner, adapter, action, target, dependencies and payload.
class PlannedEffect(ImmutableSchema):
    effect_id: SafeCode
    owner: SafeCode
    adapter_ref: Reference
    adapter_version: Annotated[str, Field(min_length=1, max_length=128)]
    action: SafeCode
    target_binding_ref: Reference
    dependency_ids: tuple[SafeCode, ...] = Field(default=(), max_length=128)
    payload: EffectPayloadRef
    precondition: EffectPrecondition
    desired_postcondition_digest: Digest


# An application registered for onboarding, with its owner and classification.
class ApplicationRegistration(ModelHeader):
    organisation_ref: Reference
    application_ref: Annotated[str, Field(pattern=r"^application:[A-Za-z0-9_.:-]+$", max_length=512)]
    display_name: Annotated[str, Field(min_length=1, max_length=256)]
    use_case_ref: Reference
    owner_ref: Reference
    security_domain_ref: Reference
    data_classification_ref: Reference
    source_repository_ref: Reference
    environment_refs: tuple[Environment, ...] = Field(min_length=1, max_length=32)
    registration_state: Literal["allocated", "active", "retiring", "retired"] = "allocated"


class ApplicationWorkspaceMetadata(ImmutableSchema):
    """Declared public workspace labels, never grants or provider observations.

    Embed this projection in the allocation's binding write. Readers with the
    exact composite grant do not need organisation-directory/source access.
    """

    application_ref: Annotated[str, Field(pattern=r"^application:[A-Za-z0-9_.:-]+$", max_length=512)]
    environment: Environment
    scope_ref: Reference
    display_name: Annotated[str, Field(min_length=1, max_length=256)]
    use_case_ref: Reference
    owner_ref: Reference


# An application's binding to one environment and the platform baseline it uses.
class EnvironmentBinding(ModelHeader):
    # Resource revision fences every write; generation advances only when the
    # trusted desired binding changes. Observations never advance generation.
    desired_generation: PositiveRevision = 1
    security_domain_ref: Reference | None = None
    application_ref: Reference
    environment: Environment
    environment_policy_ref: Reference
    platform_baseline_ref: Reference
    platform_baseline_version: PositiveRevision
    platform_baseline_digest: Digest
    application_baseline_ref: Reference
    application_baseline_version: PositiveRevision
    application_baseline_digest: Digest
    service_allocations: tuple[ServiceAllocation, ...] = Field(default=(), max_length=128)
    source_policy_ref: Reference
    admission_ref: Reference
    workspace_metadata: ApplicationWorkspaceMetadata | None = None

    @model_validator(mode="after")
    def scoped_public_metadata(self):
        """Refuse workspace metadata that names another application or environment."""
        if self.workspace_metadata is not None and (
            self.workspace_metadata.application_ref, self.workspace_metadata.environment,
            self.workspace_metadata.scope_ref,
        ) != (self.application_ref, self.environment, self.scope_ref):
            raise ValueError("Public workspace metadata belongs to another application/environment scope")
        return self


# A digest-bound plan of effects, read set, verifications and compensation for one purpose.
class OnboardingPlan(ModelHeader):
    purpose: Purpose
    subject: PlanSubject
    allow_removals: StrictBool = False
    allow_replacements: StrictBool = False
    read_set: tuple[ReadSetSubject, ...] = Field(default=(), max_length=256)
    effects: tuple[PlannedEffect, ...] = Field(max_length=128)
    verification_requirements: tuple[VerificationRequirement, ...] = Field(default=(), max_length=128)
    compensation_policy: CompensationPolicy
    expires_at: AwareDatetime
    plan_digest: Digest
    issuer_ref: Reference

    @model_validator(mode="after")
    def valid_plan(self):
        """Check subject kind against purpose, expiry window, unique effect IDs and an acyclic dependency graph."""
        matching = {
            "bootstrap": "bootstrap-input-bundle",
            "contract_publication": "contract-publication-bundle",
            "registration": "effective-binding-snapshot",
            "activation": "effective-binding-snapshot",
            "compensation": "compensation-subject",
            "retirement": "retirement-subject",
            "runtime_routing": "runtime-routing-input",
        }
        if self.subject.kind != matching[self.purpose]:
            raise ValueError("Plan purpose does not match its subject")
        if self.expires_at <= self.created_at:
            raise ValueError("Plan expiry must follow creation")
        if (self.issuer_ref == "issuer:aigp-console-onboarding"
                and (self.expires_at - self.created_at).total_seconds()
                > CONSOLE_PLAN_MAX_SECONDS):
            raise ValueError("Console onboarding plan exceeds twenty minutes")
        effects = {value.effect_id: value for value in self.effects}
        if len(effects) != len(self.effects):
            raise ValueError("Effect IDs must be unique")
        visited, visiting = set(), set()

        def visit(effect_id):
            if effect_id not in effects or effect_id in visiting:
                raise ValueError("Effect dependency graph is missing a node or cyclic")
            if effect_id in visited:
                return
            visiting.add(effect_id)
            for dependency in effects[effect_id].dependency_ids:
                visit(dependency)
            visiting.remove(effect_id)
            visited.add(effect_id)

        for effect_id in effects:
            visit(effect_id)
        return self

    def content(self):
        """Return the plan as JSON without its digest, the input to the digest."""
        return self.model_dump(mode="json", exclude={"plan_digest"})


# The current state of a plan: approval, operation and invalidation.
class PlanStatus(ModelHeader):
    plan_ref: Reference
    plan_digest: Digest
    state: Literal["ready", "approved", "applying", "completed", "rejected", "invalidated", "expired"] = "ready"
    approval_ref: Reference | None = None
    operation_ref: Reference | None = None
    invalidated_reason_code: SafeCode | None = None
    eligibility_verification_refs: tuple[Reference, ...] = ()


# One approved execution of a plan.
class VerificationRecord(ModelHeader):
    subject_ref: Reference
    subject_digest: Digest
    check_id: SafeCode
    check_version: str
    source: SafeCode
    outcome: Literal["passed", "failed", "unavailable", "unsupported"]
    observed_at: AwareDatetime
    expires_at: AwareDatetime
    evidence_artifact: ArtifactRef
    coverage: Annotated[str, Field(min_length=1, max_length=1024)]
    reason_code: SafeCode | None = None

    @model_validator(mode="after")
    def ordered_evidence_time(self):
        """Refuse an expiry at or before the observation time."""
        if self.expires_at <= self.observed_at:
            raise ValueError("Verification expiry must follow its observation")
        return self


class LifecycleCondition(ImmutableSchema):
    type: Literal["OrdinaryTrafficVerified"]
    status: Literal["True", "False", "Unknown"]
    observed_generation: PositiveRevision | None
    last_transition_time: AwareDatetime
    reason_code: SafeCode
    observed_at: AwareDatetime | None = None
    valid_until: AwareDatetime | None = None


# Whether an application environment is admitted for traffic and on which release.
class ApplicationAdmission(ModelHeader):
    application_ref: Reference
    environment: Environment
    state: Literal["quarantined", "active", "blocked", "draining", "retired"] = "quarantined"
    active_release_binding_ref: Reference | None = None
    activation_plan_ref: Reference | None = None
    activation_plan_digest: Digest | None = None
    verification_refs: tuple[Reference, ...] = ()
    observed_generation: PositiveRevision | None = None
    policy_ref: Reference
    last_transition_reason: SafeCode


class AllocationPolicy(ImmutableSchema):
    """Trusted deployment configuration, never a client-writeable grant."""
    policy_ref: Reference
    organisation_ref: Reference
    environment: Environment
    security_domain_ref: Reference
    permitted_owner_refs: tuple[Reference, ...]
    permitted_repository_refs: tuple[Reference, ...]
    permitted_data_classification_refs: tuple[Reference, ...]
    platform_baseline_ref: Reference
    platform_baseline_version: PositiveRevision
    platform_baseline_digest: Digest
    source_policy_ref: Reference
    application_ref: Reference | None = None
    scope_ref: Reference | None = None


# Request body that allocates an application and its services.
class AllocationPayload(ImmutableSchema):
    organisation_ref: Reference
    display_name: Annotated[str, Field(min_length=1, max_length=256)]
    use_case_ref: Reference
    owner_ref: Reference
    security_domain_ref: Reference
    data_classification_ref: Reference
    source_repository_ref: Reference
    environment_refs: tuple[Environment, ...] = Field(min_length=1, max_length=32)
    # Explicit approved choices disambiguate several application profiles in
    # the same organisation/environment. A policy reference never grants access.
    allocation_policy_refs: tuple[Reference, ...] = Field(default=(), max_length=32)

    @model_validator(mode="after")
    def unique_policy_choices(self):
        """Refuse duplicate allocation policy references."""
        if len(self.allocation_policy_refs) != len(set(self.allocation_policy_refs)):
            raise ValueError("Allocation policy references must be unique")
        return self


# Versioned wrapper for every mutation: expected revision, subject and payload.
class MutationEnvelope[PayloadT](ImmutableSchema):
    schema_version: Literal["aigp.onboarding.v1"]
    expected_revision: Revision
    subject_ref: Reference | None = None
    payload: PayloadT


# The stored result of a command, replayed for a repeated request.
class CommandResult(ModelHeader):
    action: SafeCode
    actor_ref: Reference
    request_digest: Digest
    result_kind: SafeCode
    result_ref: Reference
    result_json: Annotated[str, Field(max_length=32 * 1024)] | None = None
    result_artifact: ArtifactRef | None = None

    @model_validator(mode="after")
    def detached_response(self):
        """Require exactly one of result_json and result_artifact."""
        if (self.result_json is None) == (self.result_artifact is None):
            raise ValueError("Command needs exactly one detached response")
        return self


# One ordered event in an operation's history.
class ServiceProjection(ModelHeader):
    owner: SafeCode
    display_name: str
    state: Literal["configured", "verified", "unavailable", "stale"]
    policy_ref: Reference
    observation_ref: Reference | None = None


# Index from application environment to its binding and scope.
class ScopeBindingIndex(ModelHeader):
    application_ref: Reference
    environment: Environment
    environment_binding_ref: Reference
    binding_scope_ref: Reference


# An artifact and the read actions it requires.
class ArtifactInventory(ModelHeader):
    artifact: ArtifactRef
    required_read_actions: tuple[SafeCode, ...] = Field(
        default=("onboarding:artifact:read",), min_length=1, max_length=8,
    )


# Read view of a plan, its status and eligibility.
class PlanProjection(ImmutableSchema):
    plan: OnboardingPlan
    status: PlanStatus
    status_revision: PositiveRevision
    eligibility: Literal["ready", "approved", "rejected", "applying", "completed", "invalidated", "expired"]


# Read view of an operation and its effects.
def changed(record, actor_ref: str, **updates):
    """Revalidate updates and detach nested data before incrementing a revision."""
    values = record.model_dump(mode="json")
    values.update(updates, revision=record.revision + 1,
                  updated_at=datetime.now(UTC), updated_by_ref=actor_ref)
    return type(record).model_validate(values)


# --- Executor onboarding: Allowed to deploy, Check it's live, Onboarded (roadmap 1.1, built by 2.D and 3.L) ---------

class OnboardingState(StrEnum):
    ALLOWED_TO_DEPLOY = "allowed-to-deploy"
    CHECK_FAILED = "check-failed"
    ONBOARDED = "onboarded"


class LiveCheckKind(StrEnum):
    DIGEST_MATCH = "digest-match"
    HUB_SECURITY = "hub-security"  # encryption and denied IAM actions
    COST_MEASURED = "cost-measured"  # a v2 cost row with a cost above 0 in the last 14 days
    TELEMETRY_SEEN = "telemetry-seen"  # traces and metrics
    GATEWAY_TARGET_PRESENT = "gateway-target-present"
    REGISTRY_RECORD_PRESENT = "registry-record-present"
    HEALTH_GATE = "health-gate"  # the SDK health gate (governance/health HealthService.gate), health_gate.py

    @classmethod
    def _missing_(cls, value):
        return cls.COST_MEASURED if value == "cost-tag-seen" else None  # stored before the 30 Dec rename


class LiveCheckOutcome(StrEnum):
    PASS = "PASS"
    FAIL = "FAIL"
    UNKNOWN = "UNKNOWN"  # missing evidence; blocks onboarding like FAIL, except the cost check (onboarded_by)


class DeployCommand(ImmutableSchema):
    """One command of the candidate's bundled CloudFormation, shown verbatim for the executor to run by hand."""
    step: PositiveRevision
    description: str = Field(min_length=1, max_length=512)
    command: str = Field(min_length=1, max_length=8192)


class AllowedToDeploy(ImmutableSchema):
    """An approved candidate waiting for the executor's manual deploy (also a rollback to v<N-1>)."""
    schema_version: Literal["aigp.console.allowed-to-deploy.v1"] = "aigp.console.allowed-to-deploy.v1"
    use_case_ref: Reference
    candidate_ref: Reference
    version: PositiveRevision
    approved_digest: Digest
    approved_by_ref: Reference
    approved_at: AwareDatetime
    deploy_notes: str = Field(max_length=8192)
    commands: tuple[DeployCommand, ...] = Field(min_length=1)
    rollback_from_version: PositiveRevision | None = None  # set when this entry is a rollback

    @model_validator(mode="after")
    def _rollback_is_previous(self):
        if self.rollback_from_version is not None and self.version != self.rollback_from_version - 1:
            raise ValueError("A rollback redeploys v<N-1>")
        if [command.step for command in self.commands] != list(range(1, len(self.commands) + 1)):
            raise ValueError("Deploy commands are numbered 1..n in order")
        return self


class LiveCheck(ImmutableSchema):
    kind: LiveCheckKind
    outcome: LiveCheckOutcome
    detail: str = Field(min_length=1, max_length=2048)
    evidence_refs: tuple[Reference, ...] = ()
    observed_at: AwareDatetime


def onboarded_by(checks) -> bool:
    """Onboarded when every check is PASS, except cost, which may also be UNKNOWN (a warning; cost FAIL blocks).

    The cost rollup prices a use case some time after its first traffic, so cost UNKNOWN is a warning.
    """
    return bool(checks) and all(
        check.outcome == LiveCheckOutcome.PASS
        or (check.kind == LiveCheckKind.COST_MEASURED and check.outcome == LiveCheckOutcome.UNKNOWN)
        for check in checks)


class LiveCheckResult(ImmutableSchema):
    """The result of Check it's live: every check once; onboarded only as onboarded_by says."""
    schema_version: Literal["aigp.console.live-check.v1"] = "aigp.console.live-check.v1"
    use_case_ref: Reference
    candidate_ref: Reference
    approved_digest: Digest
    observed_digest: Digest | None = None
    checks: tuple[LiveCheck, ...]
    onboarded: StrictBool
    checked_by_ref: Reference
    checked_at: AwareDatetime

    @model_validator(mode="after")
    def _fail_closed(self):
        if sorted(check.kind for check in self.checks) != sorted(LiveCheckKind):
            raise ValueError("Check it's live reports each check exactly once")
        if self.onboarded != onboarded_by(self.checks):
            raise ValueError("Onboarded only when every check passes; UNKNOWN counts as fail except for cost")
        return self


class OnboardingEntry(ImmutableSchema):
    """One use case on Execute > Onboarding."""
    use_case_ref: Reference
    state: OnboardingState
    allowed: AllowedToDeploy
    last_check: LiveCheckResult | None = None
    # Set when a Check it's live run after onboarding fails the health gate (health_gate.flags_rollback). A flag for
    # the Dashboard only: nothing rolls back automatically.
    rollback_candidate: StrictBool = False

    @model_validator(mode="after")
    def _state_matches_check(self):
        if self.rollback_candidate and (self.last_check is None or any(
                check.kind == LiveCheckKind.HEALTH_GATE and check.outcome == LiveCheckOutcome.PASS
                for check in self.last_check.checks)):
            raise ValueError("A rollback candidate's last check failed the health gate")
        expected = (OnboardingState.ALLOWED_TO_DEPLOY if self.last_check is None
                    else OnboardingState.ONBOARDED if self.last_check.onboarded else OnboardingState.CHECK_FAILED)
        if self.state != expected:
            raise ValueError(f"State must be {expected} for this check result")
        if self.last_check is not None and self.last_check.approved_digest != self.allowed.approved_digest:
            raise ValueError("The check must be against the approved digest")
        return self


class UseCaseRollbackRequest(ImmutableSchema):
    """Roll back to v<N-1>: pauses the use case and puts v<N-1> in Onboarding as Allowed to deploy."""
    use_case_ref: Reference
    from_version: Annotated[StrictInt, Field(ge=2)]
    to_version: PositiveRevision
    reason: str = Field(min_length=1, max_length=1024)

    @model_validator(mode="after")
    def _previous_version(self):
        if self.to_version != self.from_version - 1:
            raise ValueError("Roll back targets v<N-1>")
        return self
