"""Contracts for native enforcement: AgentCore Policy, Gateway rate limits and targets, read and changed by the Console.

Typed shapes only (lane C1). The routes that return them are declared in ``native_routes`` and answer 501 until
their lanes land (P5a settings and audit, P6 pause and rollback, P7 Check it's live and metrics).
Unknown stays unknown: a value that was not read is None or UNKNOWN, never a zero or a pass.
"""
from __future__ import annotations

import hashlib
import re
from enum import StrEnum
from typing import Annotated, Literal

from pydantic import AwareDatetime, Field, StrictBool, StrictInt, model_validator

from aigp.shared.config.canonical import content_digest
from aigp.shared.contracts import ImmutableSchema
from aigp_console_api.contracts import Reference
from aigp_console_api.onboarding_contracts import (
    DeployCommand,
    Digest,
    LiveCheckOutcome,
    PositiveRevision,
    Revision,
)
from aigp_console_api.operations_contracts import Availability, _numbers_match_status
from aigp_console_api.use_case_registry import Kit, RuntimeTarget

Count = Annotated[StrictInt, Field(ge=0)]
Reasons = tuple[Annotated[str, Field(min_length=1, max_length=2048)], ...]
Name = Annotated[str, Field(min_length=1, max_length=256, pattern=r"\S")]


class EngineMode(StrEnum):
    """The Gateway's policy engine mode; LOG_ONLY on the engine overrides every policy."""
    LOG_ONLY = "LOG_ONLY"
    ENFORCE = "ENFORCE"


class PolicyEnforcementMode(StrEnum):
    """Per-policy enforcementMode on CreatePolicy/UpdatePolicy (shadow-test a rule as LOG_ONLY)."""
    ACTIVE = "ACTIVE"
    LOG_ONLY = "LOG_ONLY"


class PolicyStatus(StrEnum):
    """AgentCore Policy status as GetPolicy returns it."""
    CREATING = "CREATING"
    ACTIVE = "ACTIVE"
    UPDATING = "UPDATING"
    DELETING = "DELETING"
    CREATE_FAILED = "CREATE_FAILED"
    UPDATE_FAILED = "UPDATE_FAILED"
    DELETE_FAILED = "DELETE_FAILED"


class RateLimitMetric(StrEnum):
    REQUESTS = "requests"
    TOKENS = "tokens"
    CONNECTIONS = "connections"


# --- Native settings read ----------------------------------------------------------------------------------------

class NativePolicyRead(ImmutableSchema):
    """One live Cedar policy; ``status_reasons`` verbatim from GetPolicy."""
    policy_id: Name
    name: Name
    status: PolicyStatus
    status_reasons: Reasons = ()
    enforcement_mode: PolicyEnforcementMode
    definition_digest: Digest  # SHA-256 of the live Cedar text, compared byte-equal with the approved artifact


class RateLimitEntry(ImmutableSchema):
    """One entry of a Gateway rate limit: dimension values (``*`` is the default entry) and the allowed rate."""
    values: tuple[Annotated[str, Field(min_length=1, max_length=512)], ...] = Field(min_length=1)
    metric: RateLimitMetric
    limit: Count  # 0 blocks
    period_seconds: Annotated[StrictInt, Field(ge=1)]


class NativeRateLimitRead(ImmutableSchema):
    """One live GatewayRateLimit. Fail-open traffic shaping, not a security boundary."""
    rate_limit_id: Name
    name: Name
    dimension_keys: tuple[Annotated[str, Field(min_length=1, max_length=256)], ...] = Field(min_length=1)
    entries: tuple[RateLimitEntry, ...]
    status: Name  # verbatim AWS value
    status_reasons: Reasons = ()


class NativeGatewayTargetRead(ImmutableSchema):
    target_id: Name
    name: Name
    status: Name  # verbatim AWS value; Check it's live wants READY
    status_reasons: Reasons = ()


class NativeSettingsRead(ImmutableSchema):
    """What is live on the Gateway and its policy engine for one use case. Unavailable: a reason and nothing else."""
    schema_version: Literal["aigp.console.native-settings.v1"] = "aigp.console.native-settings.v1"
    use_case_ref: Reference
    gateway_ref: Reference
    status: Availability
    reason: str | None = None
    engine_mode: EngineMode | None = None
    policies: tuple[NativePolicyRead, ...] = ()
    rate_limits: tuple[NativeRateLimitRead, ...] = ()
    gateway_targets: tuple[NativeGatewayTargetRead, ...] = ()
    observed_at: AwareDatetime

    @model_validator(mode="after")
    def _unknown_stays_unknown(self):
        _numbers_match_status(self.status, (self.engine_mode,), self.reason)
        if self.status == "unavailable" and (self.policies or self.rate_limits or self.gateway_targets):
            raise ValueError("An unavailable read carries a reason and no numbers")
        return self


# --- Settings-change artifact and the use-case CloudFormation artifact ---------------------------------------------

class CedarPolicySpec(ImmutableSchema):
    name: Name  # prefixed aigp-<level>-
    definition: str = Field(min_length=1, max_length=10240)  # 10 KB per policy
    enforcement_mode: PolicyEnforcementMode = PolicyEnforcementMode.ACTIVE


class RateLimitSpec(ImmutableSchema):
    name: Name
    dimension_keys: tuple[Annotated[str, Field(min_length=1, max_length=256)], ...] = Field(min_length=1)
    entries: tuple[RateLimitEntry, ...] = Field(min_length=1)


class GatewayTargetSpec(ImmutableSchema):
    name: Name
    target_ref: Reference  # the target configuration the renderer resolved (Lambda, OpenAPI or MCP server)


RouteRef = Annotated[str, Field(pattern=r"^route:[a-z][a-z0-9-]{1,40}$")]
# A system inference profile ID: the routes stack copies it into the route's tagged application profile
# (model-routes.yaml Route<N> slot pattern).
ModelId = Annotated[str, Field(pattern=r"^[a-z]{2,6}\.[a-z0-9.:-]{1,200}$")]
RouteCap = Annotated[StrictInt, Field(ge=1, le=1_000_000)]  # at most 7 digits (the slot pattern)


class HubModelRoute(ImmutableSchema):
    """One hub model route: a Gateway inference target on the shared Gateway (the routes stack). ``max_tokens`` is the
    route's cap; a use case's own cap on the route is at most this. ``status``: live in the routes stack, or approved
    and waiting for Execute to create it."""
    route_ref: RouteRef
    model_id: ModelId
    max_tokens: RouteCap
    target_name: Annotated[str, Field(pattern=r"^aigp-route-[a-z0-9-]{1,40}$")]
    status: Literal["live", "pending"] = "live"


class ModelRoutesRead(ImmutableSchema):
    """The hub routes document (AppConfig) as Build and Control read it; ``reason`` says why it could not be read."""
    routes: tuple[HubModelRoute, ...] = ()
    reason: str | None = None


class NewModelRoute(ImmutableSchema):
    model_id: ModelId
    max_tokens: RouteCap


class ModelRouteChoice(ImmutableSchema):
    """Build's suggestion: an existing hub route, or a new one (approved with the candidate, created by Execute)."""
    route_ref: RouteRef | None = None
    new: NewModelRoute | None = None

    @model_validator(mode="after")
    def _one(self):
        if (self.route_ref is None) == (self.new is None):
            raise ValueError("A model route is either an existing route_ref or a new route, exactly one")
        return self


class CandidateModelRoute(ImmutableSchema):
    """The candidate's route as Control sees it: in the hub list (pre-approved) or new (approved with the candidate)."""
    route_ref: RouteRef
    state: Literal["pre-approved", "new"]


class RequestLimits(ImmutableSchema):
    """The model request limits the size interceptor measures on a model route call, in effect for one client (the
    hub, spoke and use-case ``gateway.model_request.*`` values; lower is tighter). Cedar cannot measure text, so
    these ride in the settings artifact and the request-limits document, never in a policy."""
    system_chars: Annotated[StrictInt, Field(ge=1, le=100_000)]
    history_turns: Annotated[StrictInt, Field(ge=0, le=20)]
    history_turn_chars: Annotated[StrictInt, Field(ge=1, le=100_000)]
    request_turn_chars: Annotated[StrictInt, Field(ge=1, le=100_000)]


class RequestLimitsDocument(ImmutableSchema):
    """The AppConfig ``limits`` profile the size interceptor reads: client_id -> limits, ``*`` the hub's (a client
    with no entry gets the hub's). The settings publish writes it whole from the controls in effect."""
    schema_version: Literal["aigp.console.request-limits.v1"] = "aigp.console.request-limits.v1"
    clients: dict[Annotated[str, Field(min_length=1, max_length=128)], RequestLimits] = Field(max_length=1024)


class SettingsChangeArtifact(ImmutableSchema):
    """The approved settings change, addressed by ``digest`` (SHA-256 of its canonical JSON without the digest).
    Guardrail rules are Cedar ``when guardrails`` policies kept apart so Control can show them."""
    schema_version: Literal["aigp.console.settings-change.v1"] = "aigp.console.settings-change.v1"
    use_case_ref: Reference  # "hub" and "spoke:<id>" artifacts carry no gateway target (owner 22 Dec 15:56)
    digest: Digest
    gateway_target: GatewayTargetSpec | None = None
    rate_limits: tuple[RateLimitSpec, ...] = ()
    cedar_policies: tuple[CedarPolicySpec, ...] = ()
    guardrail_rules: tuple[CedarPolicySpec, ...] = ()
    agent_flags: dict[Name, StrictBool | StrictInt | str] = Field(default_factory=dict, max_length=50)  # A2
    # The model route the use case calls (Build's suggestion, resolved); the digest omits it when None.
    model_route: HubModelRoute | None = None
    # The size interceptor's measured limits in effect for the use case's client; the digest omits them when None.
    request_limits: RequestLimits | None = None


class UseCaseStackArtifactRef(ImmutableSchema):
    """The use case's CloudFormation template, by reference and digest."""
    schema_version: Literal["aigp.console.use-case-stack-artifact.v1"] = "aigp.console.use-case-stack-artifact.v1"
    use_case_ref: Reference
    stack_name: Name
    template_ref: Reference
    template_digest: Digest


class NativeApproval(ImmutableSchema):
    """An approval names both artifacts by digest; the runner applies only what these digests name."""
    schema_version: Literal["aigp.console.native-approval.v1"] = "aigp.console.native-approval.v1"
    use_case_ref: Reference
    version: PositiveRevision
    settings_artifact_digest: Digest
    stack_artifact: UseCaseStackArtifactRef
    approved_by_ref: Reference
    # The approver's sign-in name (the Cognito username, which is the invited email) from the verified claims of the
    # approval request; None on records approved before the field existed. Display only: approved_by_ref is the identity.
    approved_by_name: str | None = Field(default=None, max_length=256)
    approved_at: AwareDatetime
    audit_ref: Reference


class SettingsRunRequest(ImmutableSchema):
    """Execute runs the approved settings artifact (an AppConfig deployment of the version with this digest)."""
    use_case_ref: Reference
    settings_artifact_digest: Digest


class SettingsOutcome(StrEnum):
    EFFECTIVE = "effective"
    NOT_EFFECTIVE = "not-effective"
    # W5c: written by the Console, not yet read back ACTIVE; Execute polls the live read until it is (or fails).
    PENDING = "pending"


class SettingsPublishStatus(ImmutableSchema):
    """A1 then A2 after an effective run: each AppConfig deployment's state (None: not started; "none": no flags)."""
    use_case_ref: Reference
    settings_artifact_digest: Digest
    settings: str | None = None
    effective: str | None = None
    flags: str | None = None
    limits: str | None = None  # A3: the request-limits document (size interceptor), after the flags
    complete: bool


class SettingsSaveResult(ImmutableSchema):
    """Effective only when every policy, rate limit and target read back as applied; otherwise the reasons."""
    schema_version: Literal["aigp.console.settings-save-result.v1"] = "aigp.console.settings-save-result.v1"
    use_case_ref: Reference
    settings_artifact_digest: Digest
    outcome: SettingsOutcome
    reasons: Reasons = ()
    audit_digest: Digest
    observed_at: AwareDatetime

    @model_validator(mode="after")
    def _reasons(self):
        if (self.outcome == SettingsOutcome.NOT_EFFECTIVE) != bool(self.reasons):
            raise ValueError("Not effective carries its reasons; effective carries none")
        return self


# --- Build: needs, preview, Control checks, approval (B2 to B5) and the effective-settings projection (A1) ----------

class BuildNeeds(ImmutableSchema):
    """What a use case declares in Define build. ``tools`` are Gateway tool names ``<target>___<tool>``."""
    tools: tuple[Name, ...] = Field(min_length=1, max_length=100)
    models: tuple[Name, ...] = Field(default=(), max_length=20)
    max_tokens: Annotated[StrictInt, Field(ge=1, le=1_000_000)]
    rpm: Annotated[StrictInt, Field(ge=1, le=10_000_000)]
    tpm: Annotated[StrictInt, Field(ge=1, le=1_000_000_000)]
    target_ref: Reference
    # The use case's own Gateway inference target (its model calls); the max_tokens and model caps scope to its action
    # group. None: no model call goes through the Gateway, so no cap renders.
    model_target: Name | None = None
    guardrail_input: Annotated[str, Field(pattern=r"^[A-Za-z_][A-Za-z0-9_]{0,63}$")] | None = None  # context.input.<x>
    agent_flags: dict[Name, StrictBool | StrictInt | str] = Field(default_factory=dict, max_length=50)
    # The model route Build suggests; its target becomes model_target (the cap and model forbids scope to it).
    model_route: ModelRouteChoice | None = None


# Control-set values Build proposes for its use case (field -> value, as ControlSetSave.controls). Build only proposes:
# the Controller's candidate approval saves them as the use case's control set, and only Control edits them after.
ControlValue = StrictBool | StrictInt | float | str | list[StrictBool | StrictInt | float | str]
ProposedControls = Annotated[dict[str, ControlValue], Field(max_length=128)]


class BuildPreviewRequest(ImmutableSchema):
    use_case_ref: Reference
    needs: BuildNeeds
    stack_artifact: UseCaseStackArtifactRef | None = None
    proposed_controls: ProposedControls = Field(default_factory=dict)
    # The template text (A35): with it the preview runs Control's candidate check on the draft.
    stack_template: str | None = Field(default=None, min_length=1, max_length=300_000)


class ControlConflict(ImmutableSchema):
    """A hub or spoke forbid or cap that would deny a declared need (B3, deterministic)."""
    level: Literal["hub", "spoke", "use-case"]
    policy_name: Name
    need: Name
    reason: str = Field(min_length=1, max_length=2048)


class BuildPreview(ImmutableSchema):
    """None for the settings artifact when it cannot be rendered yet; ``reason`` then says why (fail closed)."""
    settings_artifact: SettingsChangeArtifact | None = None
    stack_artifact: UseCaseStackArtifactRef | None = None
    conflicts: tuple[ControlConflict, ...] = ()
    reason: str | None = Field(default=None, max_length=2048)
    # A35: Control's candidate check (native_settings.check) on the draft; None until the template text is given.
    check: NativeCandidateCheck | None = None
    # A30: the catalogue record design, item by item, for the draft's template.
    record_design: tuple[RecordDesignItem, ...] = ()

    @model_validator(mode="after")
    def _reason(self):
        if (self.settings_artifact is None) != bool(self.reason):
            raise ValueError("An unrendered artifact carries its reason")
        return self


class GatewayClientRequest(ImmutableSchema):
    """O5: the use case and environment whose Gateway caller client Build > New use case creates."""
    use_case_id: str = Field(pattern=r"^[a-z][a-z0-9-]{0,31}$")
    environment: str = Field(pattern=r"^[a-z][a-z0-9-]{0,15}$")


class GatewayClientCreated(ImmutableSchema):
    """O5: the use case's new Gateway caller client (client credentials); its secret is only in Token Vault."""
    client_name: Name
    client_id: str = Field(pattern=r"^[A-Za-z0-9]{1,128}$")


# The placeholders a deploy step may name; the Console fills them from the approval (any other is refused).
DEPLOY_STEP_PLACEHOLDERS = ("{{stack_name}}", "{{template_digest}}", "{{use_case_ref}}", "{{approved_tags}}",
                            "{{environment}}", "{{gateway_id}}", "{{region}}", "{{user_pool_id}}",
                            "{{gateway_client_id}}", "{{registry_arn}}")


class DeployStep(ImmutableSchema):
    """One step of a use case's deploy-steps file (``aigp.deploy-steps.v1``): run from the kit's checkout, in order.
    ``deploy`` steps come before the settings run; ``verify`` steps (a first call through the Gateway) after it."""
    description: str = Field(min_length=1, max_length=512)
    command: str = Field(min_length=1, max_length=8192)
    phase: Literal["deploy", "verify"] = "deploy"

    @model_validator(mode="after")
    def _known_placeholders(self):
        unknown = set(re.findall(r"\{\{[^}]*\}\}", self.command)) - set(DEPLOY_STEP_PLACEHOLDERS)
        if unknown:
            raise ValueError(f"Unknown deploy-step placeholders {sorted(unknown)}; allowed: {DEPLOY_STEP_PLACEHOLDERS}")
        return self


class StackParameter(ImmutableSchema):
    """One stack parameter of the candidate; the value may name the Console's deploy placeholders."""
    key: Name
    value: str = Field(default="", max_length=4096)


class NativeBundle(ImmutableSchema):
    """The Build bundle the approved stack reads: the code zip's exact version and the documents' prefix."""
    code_key: Annotated[str, Field(pattern=r"^native/[a-z0-9-]+/[A-Za-z0-9-]+/code/[A-Za-z0-9._-]+$")]
    code_version_id: Name
    documents_prefix: Annotated[str, Field(pattern=r"^native/[a-z0-9-]+/[A-Za-z0-9-]+/documents/$")]


class BundleUploadRequest(ImmutableSchema):
    use_case_ref: Reference
    code_name: Annotated[str, Field(pattern=r"^[A-Za-z0-9._-]{1,128}\.zip$")]
    document_names: tuple[Annotated[str, Field(pattern=r"^[A-Za-z0-9._-]{1,128}$")], ...] = Field(min_length=1,
                                                                                                max_length=200)


class KitImportRequest(ImmutableSchema):
    """Build > From S3: one kit folder under the bundle bucket's kits/ prefix, holding a manifest.json."""
    use_case_ref: Reference
    uri: Annotated[str, Field(pattern=r"^s3://[a-z0-9.-]{3,63}/kits/[A-Za-z0-9._/-]+/$", max_length=1024)]


class KitImport(ImmutableSchema):
    """The kit's files, each checked against the manifest sha256: the template and parameters text the upload path
    reads in the browser, and the code zip and documents already copied into a new bundle prefix of this use case."""
    template_name: str
    template_text: str
    parameters_text: str
    bundle: NativeBundle
    code_name: str
    document_names: tuple[str, ...]


class BundleUploadUrls(ImmutableSchema):
    """Presigned PUT URLs (15 minutes) under the bundle's own prefix; the browser uploads each file once."""
    code_key: str
    code_url: str
    documents_prefix: str
    document_urls: dict[str, str]


class StackEvent(ImmutableSchema):
    """The newest stack event: one resource's status, and the reason as AWS gave it (on failure)."""
    logical_id: str
    status: str
    reason: str | None = None
    at: AwareDatetime


class StackProgress(ImmutableSchema):
    """Once the stack exists (busy, failed or finished): resources done out of the change set's total, those in progress and the
    newest event (DescribeStackResources and DescribeStackEvents on this one stack)."""
    resources_total: Count
    resources_complete: Count
    in_progress: tuple[str, ...] = ()
    latest_event: StackEvent | None = None
    # The stack's recent events, newest first (the first DescribeStackEvents page): each tile's own timeline.
    events: tuple[StackEvent, ...] = ()


class StackDeployState(ImmutableSchema):
    """Execute > Deploy approved stack: the change set and the stack, each reason as AWS gave it."""
    use_case_ref: Reference
    stack_name: Name
    change_set_name: Name
    change_set_status: str | None = None
    change_set_reason: str | None = None
    execution_status: str | None = None
    changes: tuple[str, ...] = ()
    # The change set's parameter values ("Key=Value"), filled ones included, for the Executor's review.
    parameters: tuple[str, ...] = ()
    # A new model route is being created in the routes stack first; call Create change set again with poll.
    route_pending: StrictBool = False
    route_ref: str | None = None
    route_status: str | None = None
    stack_status: str | None = None
    stack_reason: str | None = None
    progress: StackProgress | None = None
    # "A B": resource A needs resource B (DependsOn, Ref, Fn::GetAtt, Fn::Sub ${B}), read from the approved template.
    edges: tuple[str, ...] = ()
    # "A F": Custom resource A's ServiceToken names Lambda function F (from the approved template), for its logs link.
    custom_functions: tuple[str, ...] = ()
    # The deep-link values: the Region, the settings-hook Lambda and the Console worker (None: no link).
    region: str | None = None
    settings_function: str | None = None
    worker_function: str | None = None
    observed_at: AwareDatetime


class NativeAskRequest(ImmutableSchema):
    question: str = Field(min_length=1, max_length=1000)
    # The answer's output cap for this one call (the cap check: above the use case's max_tokens, the Gateway denies).
    max_tokens: Annotated[StrictInt, Field(ge=1, le=8192)] | None = None


class NativeCandidateSubmit(ImmutableSchema):
    """Build submits both artifacts; a use case's candidate always names its CloudFormation artifact. The template
    text (its SHA-256 is the stack artifact's digest) lets Control check it; the deploy steps are what Onboarding
    prints for the executor."""
    settings_artifact: SettingsChangeArtifact
    stack_artifact: UseCaseStackArtifactRef | None = None
    stack_template: str | None = Field(default=None, min_length=1, max_length=300_000)
    deploy_steps: tuple[DeployStep, ...] = Field(default=(), max_length=20)
    stack_parameters: tuple[StackParameter, ...] = Field(default=(), max_length=60)
    bundle: NativeBundle | None = None
    proposed_controls: ProposedControls = Field(default_factory=dict)
    # Item 20: the kit (repository, commit, path) and runtime target this build is made from (None on older records).
    kit: Kit | None = None
    runtime_target: RuntimeTarget | None = None

    @model_validator(mode="after")
    def _both(self):
        ref = self.settings_artifact.use_case_ref
        if ref.startswith("use-case:") and (self.stack_artifact is None or self.stack_artifact.use_case_ref != ref):
            raise ValueError("A use-case candidate names its own CloudFormation artifact")
        if self.stack_template is not None and (self.stack_artifact is None or self.stack_artifact.template_digest
                                                != "sha256:" + hashlib.sha256(self.stack_template.encode()).hexdigest()):
            raise ValueError("The template text does not match the stack artifact's template_digest")
        return self


class BuildCandidateSubmit(NativeCandidateSubmit):
    """Build's Submit: the candidate plus the Build Review agent's notes per check row, as Build showed them. The notes
    go only into the evidence record (A35), never into the candidate."""
    agent_notes: tuple[CheckNote, ...] = Field(default=(), max_length=40)


class NativeCandidate(NativeCandidateSubmit):
    """A submitted candidate (keyed by the settings artifact digest); Control reviews and approves exactly this."""
    schema_version: Literal["aigp.console.native-candidate.v1"] = "aigp.console.native-candidate.v1"
    submitted_by_ref: Reference
    # The submitter's sign-in name, as NativeApproval.approved_by_name (display only; None on older records).
    submitted_by_name: str | None = Field(default=None, max_length=256)
    submitted_at: AwareDatetime
    # A hub or spoke save re-rendered this candidate from Build's candidate with this settings digest (None: Build's).
    rendered_from: Annotated[str, Field(pattern=r"^sha256:[0-9a-f]{64}$")] | None = None
    # Filled on read (GET candidates) from the hub routes document; never stored.
    model_route: CandidateModelRoute | None = None


class NativeCheckRow(ImmutableSchema):
    name: Name
    artifact: Literal["settings", "stack"]
    outcome: LiveCheckOutcome
    detail: str = Field(min_length=1, max_length=4096)
    # The level whose control value this row checked (None: a platform rule no level sets).
    level: Literal["hub", "spoke", "use-case"] | None = None


class CheckNote(ImmutableSchema):
    """The Build Review agent's short why note for one check row. It proposes only; the row's outcome decides."""
    row: Name
    note: str = Field(min_length=1, max_length=1000)


class RecordDesignItem(ImmutableSchema):
    """A30: one item of the catalogue record design, and whether the draft's template meets it."""
    rule: Name
    required: str = Field(min_length=1, max_length=2048)
    in_draft: str = Field(max_length=2048)
    status: Literal["met", "missing", "unknown"]


class NativeCandidateCheck(ImmutableSchema):
    """Control checks both artifacts (B4). ``passed``: no row FAILs; UNKNOWN rows stay visible to the approver."""
    schema_version: Literal["aigp.console.native-candidate-check.v1"] = "aigp.console.native-candidate-check.v1"
    use_case_ref: Reference
    settings_artifact_digest: Digest
    stack_template_digest: Digest | None = None
    rows: tuple[NativeCheckRow, ...] = Field(min_length=1)
    passed: StrictBool
    checked_at: AwareDatetime

    @model_validator(mode="after")
    def _passed(self):
        if self.passed != all(row.outcome != LiveCheckOutcome.FAIL for row in self.rows):
            raise ValueError("Passed only when no row fails")
        return self


class NativeBuildEvidence(ImmutableSchema):
    """A35: what Build saw at Submit, saved once and never changed. The check rows and the agent notes, bound to the
    settings artifact digest and the CloudFormation template digest; ``digest`` is the content digest of the rest."""
    schema_version: Literal["aigp.console.native-build-evidence.v1"] = "aigp.console.native-build-evidence.v1"
    use_case_ref: Reference
    settings_artifact_digest: Digest
    stack_template_digest: Digest
    rows: tuple[NativeCheckRow, ...] = Field(min_length=1)
    agent_notes: tuple[CheckNote, ...] = ()
    # The build's own kit and runtime target (item 20), so the evidence digest binds the commit it was made from.
    kit: Kit | None = None
    runtime_target: RuntimeTarget | None = None
    recorded_by_ref: Reference
    recorded_at: AwareDatetime
    digest: Digest

    @staticmethod
    def digest_of(fields: dict) -> str:
        """The content digest of every field except ``digest`` (JSON mode)."""
        return content_digest({key: value for key, value in fields.items() if key != "digest"})

    @model_validator(mode="after")
    def _digest(self):
        if self.digest != self.digest_of(self.model_dump(mode="json")):
            raise ValueError("The evidence digest does not match its content")
        return self


class NativeCheckRequest(ImmutableSchema):
    use_case_ref: Reference
    settings_artifact_digest: Digest
    stack_artifact: UseCaseStackArtifactRef | None = None


class NativeApprovalRequest(NativeCheckRequest):
    reason: str = Field(min_length=1, max_length=1024)


class EffectiveSettings(ImmutableSchema):
    """A1: read-only projection of the settings in effect, published to AppConfig after a run. Not the source of
    truth: that is the approved audit record and live Cedar (``audit_digest`` names the record)."""
    schema_version: Literal["aigp.console.effective-settings.v1"] = "aigp.console.effective-settings.v1"
    projection_of: Literal["approved-audit-record"] = "approved-audit-record"
    use_case_ref: Reference
    settings_artifact_digest: Digest
    audit_digest: Digest
    tools: tuple[Name, ...]
    models: tuple[Name, ...]
    max_tokens: Annotated[StrictInt, Field(ge=1)] | None = None
    rpm: Annotated[StrictInt, Field(ge=1)] | None = None
    tpm: Annotated[StrictInt, Field(ge=1)] | None = None
    monthly_budget_usd: str | None = None  # None: a level holds a malformed budget (unknown, never "no budget")
    agent_flags: dict[Name, StrictBool | StrictInt | str] = Field(default_factory=dict)


# --- Audit hash chain (demo mode: SHA-256 chain, no KMS signing) ----------------------------------------------------

class AuditRecord(ImmutableSchema):
    sequence: Revision
    record_digest: Digest  # SHA-256 over previous_digest and the canonical payload
    previous_digest: Digest | None = None  # None only for sequence 0
    payload_digest: Digest
    action: Name
    subject_ref: Reference
    actor_ref: Reference
    recorded_at: AwareDatetime


class AuditChain(ImmutableSchema):
    schema_version: Literal["aigp.console.audit-chain.v1"] = "aigp.console.audit-chain.v1"
    scope_ref: Reference
    records: tuple[AuditRecord, ...]

    @model_validator(mode="after")
    def _linked(self):
        for index, record in enumerate(self.records):
            previous = self.records[index - 1].record_digest if index else None
            if record.sequence != (self.records[0].sequence + index) or (index and record.previous_digest != previous):
                raise ValueError("Audit records are contiguous and each names the previous record's digest")
        if self.records and self.records[0].sequence == 0 and self.records[0].previous_digest is not None:
            raise ValueError("The first audit record names no previous digest")
        return self


class AuditChainVerification(ImmutableSchema):
    """The chain recomputed from its first record. UNKNOWN (a record could not be read) is not a pass."""
    schema_version: Literal["aigp.console.audit-verification.v1"] = "aigp.console.audit-verification.v1"
    scope_ref: Reference
    mode: Literal["demo"] = "demo"
    algorithm: Literal["sha256-chain"] = "sha256-chain"
    outcome: LiveCheckOutcome
    records_checked: Count
    head_digest: Digest | None = None
    first_broken_sequence: Revision | None = None
    reason: str | None = Field(default=None, max_length=2048)
    verified_at: AwareDatetime

    @model_validator(mode="after")
    def _evidence(self):
        if self.outcome == LiveCheckOutcome.PASS and (self.head_digest is None or self.first_broken_sequence is not None):
            raise ValueError("A passing chain names its head and no broken record")
        if self.outcome != LiveCheckOutcome.PASS and not self.reason:
            raise ValueError("A failed or unknown verification carries a reason")
        return self


# --- Pause forbid and rollback -------------------------------------------------------------------------------------

class PauseForbidStatus(StrEnum):
    PAUSED = "paused"
    PENDING = "pending"  # the forbid is written and not ACTIVE yet: nothing is refused until it is
    RUNNING = "running"
    UNKNOWN = "unknown"


class ForbidAction(StrEnum):
    """What one Cedar forbid stops. Pause and drain stop every tool call of the use case's clients (drain: calls
    already admitted finish, new ones are refused); disable-tool stops one tool; automatic-pause is the trigger's."""
    PAUSE = "pause"
    DRAIN = "drain"
    DISABLE_TOOL = "disable-tool"
    AUTOMATIC_PAUSE = "automatic-pause"


class PauseForbidRequest(ImmutableSchema):
    """Executor: write one forbid (pause, drain, disable-tool). Resume deletes it (Controller only)."""
    use_case_ref: Reference
    action: ForbidAction
    tool_name: Name | None = None
    reason: str = Field(min_length=1, max_length=1024)

    @model_validator(mode="after")
    def _tool_only_for_disable(self):
        if (self.action == ForbidAction.DISABLE_TOOL) != (self.tool_name is not None):
            raise ValueError("disable-tool names exactly one tool; pause and drain name none")
        return self


class PauseForbidState(ImmutableSchema):
    """Pause is a Cedar forbid only. Paused means the forbid is live and ACTIVE; unread is UNKNOWN."""
    schema_version: Literal["aigp.console.pause-forbid.v1"] = "aigp.console.pause-forbid.v1"
    use_case_ref: Reference
    state: PauseForbidStatus
    action: ForbidAction = ForbidAction.PAUSE
    tool_name: Name | None = None
    audit_digest: Digest | None = None  # the audit record of the write or delete that produced this state
    forbid_policy_name: Name | None = None
    policy_status: PolicyStatus | None = None
    status_reasons: Reasons = ()
    reason: str | None = Field(default=None, max_length=2048)
    observed_at: AwareDatetime

    @model_validator(mode="after")
    def _evidence(self):
        if self.state == PauseForbidStatus.PAUSED and (self.forbid_policy_name is None
                                                or self.policy_status != PolicyStatus.ACTIVE):
            raise ValueError("Paused names an ACTIVE forbid policy")
        if self.state == PauseForbidStatus.UNKNOWN and not self.reason:
            raise ValueError("An unknown pause state carries a reason")
        return self


class NativeRollbackRequest(ImmutableSchema):
    """Run the settings artifact v<N-1> approved; the stack artifact of v<N-1> is redeployed by the executor."""
    use_case_ref: Reference
    from_version: Annotated[StrictInt, Field(ge=2)]
    to_version: PositiveRevision
    reason: str = Field(min_length=1, max_length=1024)

    @model_validator(mode="after")
    def _previous_version(self):
        if self.to_version != self.from_version - 1:
            raise ValueError("Roll back targets v<N-1>")
        return self


class NativeOnboardingPlan(ImmutableSchema):
    """Execute > Onboarding: both approved artifacts and the exact commands, in order. The owner runs the Cognito
    step before the settings run; until the settings artifact runs there is no traffic (default deny)."""
    schema_version: Literal["aigp.console.native-onboarding.v1"] = "aigp.console.native-onboarding.v1"
    approval: NativeApproval
    commands: tuple[DeployCommand, ...] = Field(min_length=1)
    # Onboarded: when Check it's live last passed every row on the approved template (its audit record). None: not yet.
    onboarded_at: AwareDatetime | None = None


# --- Native Check it's live ----------------------------------------------------------------------------------------

class NativeLiveCheckKind(StrEnum):
    STACK_DIGEST_MATCH = "stack-digest-match"  # the stack's aigp:approved-digest tag equals the approved template
    GATEWAY_ENFORCED = "gateway-enforced"  # authorizer, engine attached, ENFORCE
    POLICIES_ACTIVE_AND_EQUAL = "policies-active-and-equal"
    RATE_LIMITS_EQUAL = "rate-limits-equal"
    TARGET_READY = "target-ready"
    RUNTIME_ON_APPROVED_VERSION = "runtime-on-approved-version"
    HUB_SECURITY = "hub-security"
    COST_MEASURED = "cost-measured"  # a v2 cost row with a cost above 0 in the last 14 days
    TELEMETRY_SEEN = "telemetry-seen"
    REGISTRY_RECORD = "registry-record"
    ROUTE_CAP_ENFORCED = "route-cap-enforced"  # a call above the use case's max_tokens on its model route is denied
    BUDGET_IN_EFFECT = "budget-in-effect"  # the monthly budget the automatic pause holds the use case to
    RETENTION_IN_EFFECT = "retention-in-effect"  # the stack's log retention is at least the value in effect

    @classmethod
    def _missing_(cls, value):
        return cls.COST_MEASURED if value == "cost-tag-seen" else None  # stored before the 30 Dec rename


class NativeLiveCheckRow(ImmutableSchema):
    kind: NativeLiveCheckKind
    outcome: LiveCheckOutcome
    detail: str = Field(min_length=1, max_length=4096)
    observed_at: AwareDatetime
    # An expected UNKNOWN: cost pending (no priced row yet) or telemetry awaiting the first call. Still not a PASS.
    expected: StrictBool = False

    @model_validator(mode="after")
    def _expected_unknown(self):
        if self.expected and (self.outcome != LiveCheckOutcome.UNKNOWN or self.kind not in {
                NativeLiveCheckKind.COST_MEASURED, NativeLiveCheckKind.TELEMETRY_SEEN}):
            raise ValueError("Only an UNKNOWN cost or telemetry row is expected")
        return self


class NativeLiveCheckResult(ImmutableSchema):
    """Every row once; live only when every row passes (UNKNOWN counts as fail)."""
    schema_version: Literal["aigp.console.native-live-check.v1"] = "aigp.console.native-live-check.v1"
    use_case_ref: Reference
    approval: NativeApproval
    rows: tuple[NativeLiveCheckRow, ...]
    live: StrictBool
    # Cost UNKNOWN (no priced row yet) is a warning, not a fail: every other row passing is live.
    cost_pending: StrictBool = False
    checked_by_ref: Reference
    checked_at: AwareDatetime

    @model_validator(mode="after")
    def _fail_closed(self):
        # The route cap row is there only when the approved artifact names a model route.
        kinds = sorted(row.kind for row in self.rows if row.kind != NativeLiveCheckKind.ROUTE_CAP_ENFORCED)
        if kinds != sorted(set(NativeLiveCheckKind) - {NativeLiveCheckKind.ROUTE_CAP_ENFORCED}) or sum(
                row.kind == NativeLiveCheckKind.ROUTE_CAP_ENFORCED for row in self.rows) > 1:
            raise ValueError("Check it's live reports each row exactly once")
        cost = next(row for row in self.rows if row.kind == NativeLiveCheckKind.COST_MEASURED)
        if self.cost_pending and cost.outcome != LiveCheckOutcome.UNKNOWN:
            raise ValueError("Cost is pending only while its row is UNKNOWN")
        if self.live != all(row.outcome == LiveCheckOutcome.PASS or (row is cost and self.cost_pending)
                            for row in self.rows):
            raise ValueError("Live only when every row passes; UNKNOWN counts as fail (cost UNKNOWN is a warning)")
        return self


# --- Native metrics (CloudWatch AWS/Bedrock-AgentCore) --------------------------------------------------------------

class PolicyBlockKind(StrEnum):
    BLOCKED = "blocked"  # DenyDecisions: the policy denied the call
    NOT_EVALUATED = "not_evaluated"  # PolicyMismatch or MismatchErrors: the policy could not be evaluated
    TOOL = "tool"  # DenyDecisions of an Execute forbid (pause, drain, disable-tool) of the use case


class PolicyBlockRow(ImmutableSchema):
    """One use-case policy's CloudWatch count in the window (a sum of per-minute datapoints, not requests); the
    policy's versions on the engine are merged under its friendly name."""
    label: str
    kind: PolicyBlockKind
    count: Count


class NativeMetricsRead(ImmutableSchema):
    """Policy Allow/Deny decisions and Gateway throttles in one window. Unavailable: a reason and no numbers.
    ``policy_blocks`` (AWS/Bedrock-AgentCore per Policy) is read apart: None with ``policy_blocks_reason`` is unknown."""
    schema_version: Literal["aigp.console.native-metrics.v1"] = "aigp.console.native-metrics.v1"
    use_case_ref: Reference
    window_start: AwareDatetime
    window_end: AwareDatetime
    status: Availability
    reason: str | None = None
    allow_decisions: Count | None = None
    deny_decisions: Count | None = None
    no_determining_policies: Count | None = None
    throttles: Count | None = None
    policy_blocks: tuple[PolicyBlockRow, ...] | None = None
    policy_blocks_reason: str | None = None
    observed_at: AwareDatetime

    @model_validator(mode="after")
    def _evidence(self):
        if self.window_end <= self.window_start:
            raise ValueError("The metrics window must advance")
        if self.policy_blocks is not None and self.policy_blocks_reason is not None:
            raise ValueError("Policy blocks are either read or carry the reason they are unknown")
        _numbers_match_status(self.status, (self.allow_decisions, self.deny_decisions,
                                            self.no_determining_policies, self.throttles), self.reason)
        return self



def statement_of(policy: dict) -> str:
    """A listed AgentCore policy's statement, from whichever definition member holds it (cedar, or policy for a
    guardrail rule)."""
    definition = policy.get("definition") or {}
    return str((definition.get("cedar") or definition.get("policy") or {}).get("statement") or "")

__all__ = [
    "AuditChain", "AuditChainVerification", "AuditRecord", "BuildNeeds", "BuildPreview", "BuildPreviewRequest",
    "CedarPolicySpec", "ControlConflict", "NativeCandidate", "NativeCandidateSubmit", "EffectiveSettings", "NativeApprovalRequest", "NativeCandidateCheck",
    "NativeCheckRequest", "NativeCheckRow", "EngineMode", "GatewayTargetSpec",
    "NativeApproval", "NativeGatewayTargetRead", "NativeLiveCheckKind", "NativeLiveCheckResult", "NativeLiveCheckRow",
    "NativeMetricsRead", "NativePolicyRead", "PolicyBlockKind", "PolicyBlockRow", "NativeRateLimitRead", "NativeRollbackRequest", "NativeSettingsRead",
    "ForbidAction", "NativeOnboardingPlan", "PauseForbidRequest", "PauseForbidState", "PauseForbidStatus", "PolicyEnforcementMode", "PolicyStatus", "RateLimitEntry", "RateLimitMetric",
    "RateLimitSpec", "SettingsChangeArtifact", "SettingsOutcome", "SettingsPublishStatus", "SettingsRunRequest", "SettingsSaveResult",
    "UseCaseStackArtifactRef", "CandidateModelRoute", "HubModelRoute", "ModelRouteChoice", "ModelRoutesRead",
    "NewModelRoute", "BuildCandidateSubmit", "CheckNote", "NativeBuildEvidence", "RecordDesignItem", "statement_of",
]
