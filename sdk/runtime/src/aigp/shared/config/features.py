"""Reusable feature configuration bases.

These models define portable configuration mechanisms and conservative library
defaults. Applications inherit them to choose an operating posture; reusable
packages must not decide that a particular application uses AgentCore, DynamoDB,
Temporal, an ALB, or enforced Gateway policy.

Each ``Base*Config`` has one definition. Sections owned by a runtime capability
(gateway, routing, observability, health, FinOps, durable, memory, cache,
evaluation, prompts) are imported from that owner and re-exported here under the
same public names. ``BaseCdConfig`` and ``BaseDeploymentSecurityConfig`` stay
here because their delivery owners may not be imported by the runtime package;
``tests/architecture/test_config_single_owner.py`` checks that they do not drift.
"""

from __future__ import annotations

import re

from pydantic import Field, field_validator, model_validator

from aigp.control_plane.gateway.config import (
    BaseGatewayConfig as BaseGatewayConfig,
)
from aigp.control_plane.routing.config import (
    BaseRoutingConfig as BaseRoutingConfig,
)
from aigp.control_plane.routing.config import (
    BaseRoutingTargetConfig as BaseRoutingTargetConfig,
)
from aigp.execution.cache.profiles.config import (
    BaseCachingConfig as BaseCachingConfig,
)
from aigp.execution.durable.config import (
    BaseTemporalConfig as BaseTemporalConfig,
)
from aigp.execution.memory.config import (
    BaseMemoryConfig as BaseMemoryConfig,
)
from aigp.governance.evaluation.config import (
    BaseEvaluationConfig as BaseEvaluationConfig,
)
from aigp.governance.finops.profiles.config import (
    BaseFinOpsConfig as BaseFinOpsConfig,
)
from aigp.governance.health.config import (
    BaseHealthConfig as BaseHealthConfig,
)
from aigp.shared.config.base import ConfigModel
from aigp.shared.identity.config import (
    BaseAuthConfig as BaseAuthConfig,
)
from aigp.shared.identity.config import (
    BaseCognitoAuthConfig as BaseCognitoAuthConfig,
)
from aigp.shared.identity.config import (
    BaseOidcAuthConfig as BaseOidcAuthConfig,
)
from aigp.shared.identity.config import (
    BaseWorkloadAuthConfig as BaseWorkloadAuthConfig,
)
from aigp.shared.observability.config import (
    BaseAuditObservabilityConfig as BaseAuditObservabilityConfig,
)
from aigp.shared.observability.config import (
    BaseAwsObservabilityConfig as BaseAwsObservabilityConfig,
)
from aigp.shared.observability.config import (
    BaseJourneyObservabilityConfig as BaseJourneyObservabilityConfig,
)
from aigp.shared.observability.config import (
    BaseLogObservabilityConfig as BaseLogObservabilityConfig,
)
from aigp.shared.observability.config import (
    BaseMetricObservabilityConfig as BaseMetricObservabilityConfig,
)
from aigp.shared.observability.config import (
    BaseObservabilityConfig as BaseObservabilityConfig,
)
from aigp.shared.observability.config import (
    BaseTracingObservabilityConfig as BaseTracingObservabilityConfig,
)
from aigp.shared.prompts.config import (
    BasePromptGovernanceConfig as BasePromptGovernanceConfig,
)


class BaseModelGuardrailConfig(ConfigModel):
    """Portable model-guardrail switch and resource reference."""

    enabled: bool = False
    id: str | None = None
    version: str = "1"
    trace: bool = False
    output_scope: str = Field(default="FULL", pattern="^(INTERVENTIONS|FULL)$")
    require_immutable_version: bool = True
    enforcement_scope: str = Field(
        default="application",
        pattern="^(application|account)$",
        description=(
            "Implemented deployment scope. Organization-wide enforcement is an "
            "AWS Organizations control and requires a separate injected "
            "organization-policy lifecycle adapter."
        ),
    )
    content_filter_tier: str = Field(
        default="CLASSIC",
        pattern="^(CLASSIC|STANDARD)$",
    )
    denied_topics_tier: str = Field(
        default="CLASSIC",
        pattern="^(CLASSIC|STANDARD)$",
    )
    content_input_modalities: list[str] = Field(
        default_factory=lambda: ["TEXT"],
    )
    content_output_modalities: list[str] = Field(
        default_factory=lambda: ["TEXT"],
    )
    content_input_action: str = Field(default="BLOCK", pattern="^(BLOCK|NONE)$")
    content_output_action: str = Field(default="BLOCK", pattern="^(BLOCK|NONE)$")
    content_input_enabled: bool = True
    content_output_enabled: bool = True
    cross_region_profile: str | None = None
    automated_reasoning_policy_arns: list[str] = Field(default_factory=list)
    account_enforcement_model_ids: list[str] = Field(default_factory=list)
    account_enforcement_config_id: str | None = None

    @model_validator(mode="after")
    def validate_current_bedrock_capabilities(self) -> BaseModelGuardrailConfig:
        modalities = {"TEXT", "IMAGE"}
        if not self.content_input_modalities or not self.content_output_modalities:
            raise ValueError("content filter modalities must not be empty")
        unknown = (
            set(self.content_input_modalities) | set(self.content_output_modalities)
        ) - modalities
        if unknown:
            raise ValueError("content filter modalities must be TEXT or IMAGE")
        if (
            "STANDARD" in {self.content_filter_tier, self.denied_topics_tier}
            and not self.cross_region_profile
        ):
            raise ValueError("STANDARD Bedrock Guardrail tiers require a cross_region_profile")
        if (
            self.enabled
            and self.enforcement_scope == "account"
            and not self.account_enforcement_model_ids
        ):
            raise ValueError("account enforcement requires explicit compatible model ids")
        return self


class BaseAgentCorePolicyGuardrailConfig(ConfigModel):
    """Portable managed guardrail-check controls for Gateway inference.

    This is deliberately independent from a deployed Bedrock Guardrail
    resource. ``native_policy`` lets AgentCore Policy call
    ``InvokeGuardrailChecks`` through its service integration when the target
    schema is translatable. ``inline_checks`` applies the same managed API at
    the authorized application inference boundary when Policy Authoring reports
    the connector schema as non-translatable. Exactly one backend owns the check.
    """

    enabled: bool = False
    backend: str = Field(
        default="native_policy",
        pattern=r"^(native_policy|inline_checks)$",
    )
    enforcement_mode: str = Field(
        default="LOG_ONLY",
        pattern=r"^(LOG_ONLY|ACTIVE)$",
    )
    require_discriminatory_probe: bool = True
    prompt_attack_threshold: float = Field(default=0.8, ge=0, le=1)
    content_threshold: float = Field(default=0.7, ge=0, le=1)
    sensitive_information_threshold: float = Field(default=0.2, ge=0, le=1)
    output_sensitive_information_enabled: bool = Field(
        default=True,
        description=(
            "Check model output for sensitive-information egress. Consumers whose "
            "authorized internal structured contracts intentionally carry regulated "
            "fields may disable this while retaining output content checks."
        ),
    )
    prompt_attack_categories: list[str] = Field(
        default_factory=lambda: [
            "JAILBREAK",
            "PROMPT_INJECTION",
            "PROMPT_LEAKAGE",
        ]
    )
    content_categories: list[str] = Field(
        default_factory=lambda: ["HATE", "INSULTS", "SEXUAL", "VIOLENCE", "MISCONDUCT"]
    )
    sensitive_information_entities: list[str] = Field(
        default_factory=lambda: [
            "EMAIL",
            "PHONE",
            "NAME",
            "ADDRESS",
            "US_SOCIAL_SECURITY_NUMBER",
        ]
    )

class BaseStorageConfig(ConfigModel):
    """Portable state/document storage selectors."""

    backend: str = "memory"
    dynamodb_table: str | None = None
    run_metrics_table: str | None = None
    document_backend: str = "local"
    document_bucket: str | None = None
    document_prefix: str = "incoming"
    document_kms_key_id: str | None = None


class BaseCdConfig(ConfigModel):
    """Portable governed-promotion controls above deployment mechanics."""

    enabled: bool = True
    environment: str = Field(default="dev", pattern="^(dev|test|staging|prod)$")
    source_environment: str = "ci"
    target_template: str = "infra/cloudformation/delivery/workload-release.yaml"
    require_manual_approval: bool = True
    require_signed_release: bool = True
    observation_seconds: int = Field(default=300, ge=0, le=86400)
    minimum_health_samples: int = Field(default=1, ge=1, le=100000)
    maximum_failed_health_samples: int = Field(default=0, ge=0, le=100000)


class BaseHitlConfig(ConfigModel):
    """Portable human-review controls; product adapters own resource names."""

    enabled: bool = True
    review_table: str | None = None
    lease_seconds: int = Field(default=900, ge=30, le=86400)
    sla_seconds: int = Field(default=86400, ge=60, le=2_592_000)
    minimum_auth_strength: str | None = "mfa"
    max_auth_age_seconds: int = Field(default=900, ge=60, le=86400)
    require_separation_of_duties: bool = True
    required_approvals: int = Field(default=1, ge=1, le=10)
    queue_page_size: int = Field(default=50, ge=1, le=100)
    stream_event_batch_size: int = Field(default=100, ge=1, le=1000)
    stream_heartbeat_seconds: int = Field(default=5, ge=1, le=20)
    stream_connection_seconds: int = Field(default=20, ge=5, le=86400)
    stream_transport_timeout_seconds: int = Field(default=60, ge=6, le=86400)
    stream_reconnect_milliseconds: int = Field(default=1000, ge=100, le=10000)

    @model_validator(mode="after")
    def validate_stream_bounds(self) -> BaseHitlConfig:
        """Keep each application segment inside transport and authorization bounds."""

        if self.stream_connection_seconds <= self.stream_heartbeat_seconds:
            raise ValueError("stream_connection_seconds must exceed stream_heartbeat_seconds")
        if self.stream_connection_seconds >= self.stream_transport_timeout_seconds:
            raise ValueError(
                "stream_connection_seconds must be less than stream_transport_timeout_seconds"
            )
        if self.stream_connection_seconds >= self.max_auth_age_seconds:
            raise ValueError("stream_connection_seconds must be less than max_auth_age_seconds")
        return self


class BaseDeploymentSecurityConfig(ConfigModel):
    """Portable deployment-security feature switches."""

    api_host_enable_alb: bool = False
    api_host_enable_tls: bool = False
    api_host_enable_private_subnets: bool = False
    api_host_alb_deletion_protection: bool = False
    api_host_alb_prod_hardening: bool = False
    agentcore_runtime_vpc_enabled: bool = False
    application_signals_collector_image: str = Field(
        default="public.ecr.aws/cloudwatch-agent/cloudwatch-agent:1.300072.0b1766",
        min_length=1,
        max_length=512,
    )

    @field_validator("application_signals_collector_image")
    @classmethod
    def _collector_image_is_immutable(cls, value: str) -> str:
        image = value.strip()
        leaf = image.rsplit("/", 1)[-1]
        if "@sha256:" in leaf:
            _, digest = leaf.rsplit("@sha256:", 1)
            pinned = bool(re.fullmatch(r"[0-9a-f]{64}", digest))
        else:
            _, separator, tag = leaf.rpartition(":")
            pinned = bool(separator and re.fullmatch(r"[0-9]+(?:\.[0-9]+){2,}(?:b[0-9]+)?", tag))
        if not pinned:
            raise ValueError(
                "application_signals_collector_image must use a numeric version tag "
                "or complete sha256 digest"
            )
        return image


class PlatformFeatureSettings(ConfigModel):
    """Reusable root containing only portable feature sections."""

    auth: BaseAuthConfig = Field(default_factory=BaseAuthConfig)
    storage: BaseStorageConfig = Field(default_factory=BaseStorageConfig)
    temporal: BaseTemporalConfig = Field(default_factory=BaseTemporalConfig)
    observability: BaseObservabilityConfig = Field(default_factory=BaseObservabilityConfig)
    health: BaseHealthConfig = Field(default_factory=BaseHealthConfig)
    memory: BaseMemoryConfig = Field(default_factory=BaseMemoryConfig)
    gateway: BaseGatewayConfig = Field(default_factory=BaseGatewayConfig)
    routing: BaseRoutingConfig = Field(default_factory=BaseRoutingConfig)
    hitl: BaseHitlConfig = Field(default_factory=BaseHitlConfig)
    bedrock_guardrail: BaseModelGuardrailConfig = Field(default_factory=BaseModelGuardrailConfig)
    quality: BaseEvaluationConfig = Field(default_factory=BaseEvaluationConfig)
    cd: BaseCdConfig = Field(default_factory=BaseCdConfig)
    finops: BaseFinOpsConfig = Field(default_factory=BaseFinOpsConfig)
    deploy: BaseDeploymentSecurityConfig = Field(default_factory=BaseDeploymentSecurityConfig)
