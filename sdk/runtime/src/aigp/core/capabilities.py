"""Canonical AIGP capability vocabulary and ordered catalog."""

from __future__ import annotations

from enum import StrEnum

from pydantic import Field

from aigp.shared.contracts import ImmutableSchema


class AigpDomain(StrEnum):
    """Stable repository and adoption domains exposed to consumers."""

    SHARED = "shared"
    GOVERNANCE = "governance"
    EXECUTION = "execution"
    CONTROL_PLANE = "control_plane"
    DELIVERY = "delivery"


class AigpCapability(ImmutableSchema):
    """One independently installable AIGP capability."""

    name: str = Field(min_length=1)
    distribution: str = Field(min_length=1)
    import_name: str = Field(min_length=1)
    folder: str = Field(min_length=1)
    domain: AigpDomain
    package_requires: tuple[str, ...] = ()
    profile_requires: tuple[str, ...] = ()
    integrates_with: tuple[str, ...] = ()
    required: bool = False

    @property
    def dependencies(self) -> tuple[str, ...]:
        return tuple(dict.fromkeys((*self.package_requires, *self.profile_requires)))

    @property
    def plane(self) -> AigpDomain:
        return self.domain


def _capability(
    name: str,
    folder: str,
    domain: AigpDomain,
    *,
    package_requires: tuple[str, ...] = (),
    profile_requires: tuple[str, ...] = (),
    integrates_with: tuple[str, ...] = (),
    required: bool = False,
    distribution: str | None = None,
    import_name: str | None = None,
) -> AigpCapability:
    if domain is AigpDomain.DELIVERY:
        default_distribution = "aigp-delivery"
        default_import_name = f"aigp_delivery.{name}"
    else:
        default_distribution = "aigp-runtime"
        domain_package = {
            AigpDomain.SHARED: "shared",
            AigpDomain.GOVERNANCE: "governance",
            AigpDomain.EXECUTION: "execution",
            AigpDomain.CONTROL_PLANE: "control_plane",
        }[domain]
        default_import_name = f"aigp.{domain_package}.{name}"
    return AigpCapability(
        name=name,
        distribution=distribution or default_distribution,
        import_name=import_name or default_import_name,
        folder=folder,
        domain=domain,
        package_requires=package_requires,
        profile_requires=profile_requires,
        integrates_with=integrates_with,
        required=required,
    )


CAPABILITIES: tuple[AigpCapability, ...] = (
    _capability("contracts", "shared/contracts", AigpDomain.SHARED, required=True),
    _capability(
        "config",
        "shared/config",
        AigpDomain.SHARED,
        package_requires=("contracts",),
        required=True,
    ),
    _capability(
        "aws",
        "shared/aws",
        AigpDomain.SHARED,
        package_requires=("config",),
    ),
    _capability(
        "identity",
        "shared/identity",
        AigpDomain.SHARED,
        package_requires=("contracts", "config"),
        profile_requires=("config",),
        integrates_with=("policies", "gateway", "hitl"),
        required=True,
    ),
    _capability(
        "observability",
        "shared/observability",
        AigpDomain.SHARED,
        package_requires=("contracts", "config"),
        required=True,
    ),
    _capability(
        "context",
        "shared/context",
        AigpDomain.SHARED,
        package_requires=("contracts", "config", "identity", "observability"),
        integrates_with=(
            "cache",
            "durable",
            "evaluation",
            "hitl",
            "inference",
            "memory",
            "orchestration",
            "prompts",
            "registry",
        ),
        required=True,
    ),
    _capability(
        "prompts",
        "shared/prompts",
        AigpDomain.SHARED,
        package_requires=("contracts", "config", "context"),
        integrates_with=("evaluation", "inference", "registry"),
        required=True,
    ),
    _capability(
        "policies",
        "governance/policies",
        AigpDomain.GOVERNANCE,
        package_requires=("contracts",),
        profile_requires=("identity",),
        integrates_with=("gateway", "routing"),
    ),
    _capability(
        "guardrails",
        "governance/guardrails",
        AigpDomain.GOVERNANCE,
        package_requires=("contracts", "config"),
        profile_requires=("observability",),
        integrates_with=("inference", "routing", "deployment"),
    ),
    _capability(
        "hitl",
        "governance/hitl",
        AigpDomain.GOVERNANCE,
        package_requires=("config", "context"),
        profile_requires=("identity", "observability", "policies"),
        integrates_with=("durable",),
    ),
    _capability(
        "evaluation",
        "governance/evaluation",
        AigpDomain.GOVERNANCE,
        package_requires=("contracts", "config"),
        profile_requires=("observability", "prompts"),
        integrates_with=("ci", "cd", "routing"),
    ),
    _capability(
        "health",
        "governance/health",
        AigpDomain.GOVERNANCE,
        package_requires=("contracts", "config", "observability"),
        profile_requires=("config", "identity", "registry"),
        integrates_with=("agentcore_runtime", "routing", "cd"),
    ),
    _capability(
        "finops",
        "governance/finops",
        AigpDomain.GOVERNANCE,
        package_requires=("config",),
        profile_requires=("contracts", "identity", "observability"),
        integrates_with=(
            "cache",
            "deployment",
            "evaluation",
            "inference",
            "routing",
        ),
    ),
    _capability(
        "agentcore_runtime",
        "execution/agentcore_runtime",
        AigpDomain.EXECUTION,
        package_requires=("contracts", "config", "observability"),
        profile_requires=("health", "identity", "memory", "observability", "orchestration"),
        integrates_with=("gateway", "durable"),
        distribution="aigp-runtime",
        import_name="aigp.execution.runtime.agentcore",
    ),
    _capability(
        "inference",
        "execution/inference",
        AigpDomain.EXECUTION,
        package_requires=("aws", "config", "contracts", "guardrails", "observability"),
        profile_requires=("gateway", "routing"),
        integrates_with=("cache", "finops", "identity", "prompts"),
    ),
    _capability(
        "orchestration",
        "execution/orchestration",
        AigpDomain.EXECUTION,
        package_requires=("contracts", "config"),
        profile_requires=("observability",),
        integrates_with=("durable", "hitl", "evaluation"),
    ),
    _capability(
        "durable",
        "execution/durable",
        AigpDomain.EXECUTION,
        package_requires=("config", "context", "observability"),
        profile_requires=("identity", "orchestration"),
        integrates_with=(
            "agentcore_runtime",
            "aws",
            "cache",
            "evaluation",
            "finops",
            "guardrails",
            "health",
            "hitl",
            "memory",
            "policies",
            "prompts",
            "registry",
            "routing",
        ),
    ),
    _capability(
        "memory",
        "execution/memory",
        AigpDomain.EXECUTION,
        package_requires=("aws", "contracts", "config", "context"),
        profile_requires=("identity", "observability"),
        integrates_with=("cache",),
    ),
    _capability(
        "cache",
        "execution/cache",
        AigpDomain.EXECUTION,
        package_requires=("config",),
        profile_requires=(
            "contracts",
            "config",
            "identity",
            "observability",
            "policies",
            "prompts",
        ),
        integrates_with=(
            "durable",
            "evaluation",
            "finops",
            "gateway",
            "guardrails",
            "health",
            "inference",
            "memory",
            "routing",
        ),
    ),
    _capability(
        "gateway",
        "control_plane/gateway",
        AigpDomain.CONTROL_PLANE,
        package_requires=("config", "contracts", "identity", "observability", "policies"),
        profile_requires=("registry",),
        integrates_with=("routing", "cache", "inference"),
    ),
    _capability(
        "registry",
        "control_plane/registry",
        AigpDomain.CONTROL_PLANE,
        package_requires=("config", "context", "contracts", "identity", "prompts"),
        profile_requires=("observability",),
        integrates_with=("gateway", "routing", "health", "evaluation", "policies"),
    ),
    _capability(
        "routing",
        "control_plane/routing",
        AigpDomain.CONTROL_PLANE,
        package_requires=(
            "config",
            "contracts",
            "observability",
        ),
        profile_requires=(
            "gateway",
            "registry",
            "policies",
            "health",
            "cache",
            "finops",
            "guardrails",
            "identity",
        ),
        integrates_with=("inference", "prompts", "evaluation"),
    ),
    _capability(
        "deployment",
        "delivery/deployment",
        AigpDomain.DELIVERY,
        package_requires=("config",),
        profile_requires=("observability",),
    ),
    _capability(
        "iam",
        "delivery/iam",
        AigpDomain.DELIVERY,
        package_requires=("aws", "deployment"),
        profile_requires=("config", "identity", "observability", "policies"),
        integrates_with=("cd", "ci", "gateway", "agentcore_runtime"),
    ),
    _capability(
        "ci",
        "delivery/ci",
        AigpDomain.DELIVERY,
        package_requires=("config", "contracts", "evaluation"),
        profile_requires=("observability",),
    ),
    _capability(
        "cd",
        "delivery/cd",
        AigpDomain.DELIVERY,
        package_requires=("config", "contracts"),
        profile_requires=(
            "ci",
            "deployment",
            "evaluation",
            "health",
            "identity",
            "observability",
            "policies",
        ),
        integrates_with=(
            "agentcore_runtime",
            "cache",
            "durable",
            "finops",
            "gateway",
            "guardrails",
            "iam",
            "inference",
            "memory",
            "orchestration",
            "prompts",
            "registry",
            "routing",
        ),
    ),
)

CAPABILITY_BY_NAME = {capability.name: capability for capability in CAPABILITIES}
