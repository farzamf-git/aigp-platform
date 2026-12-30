"""Shared configuration foundation for agentic platforms.

``aigp.shared.config`` sits just above ``aigp.shared.contracts`` and gives the platform
packages and applications a common way to define and load configuration:

- **models/base** — :class:`ConfigModel` (strict, mutable,
  validate-on-assignment base for config sections).
- **aws** — :class:`AwsEnvironment` plus region/client and ambient-credential
  helpers. Runtime credential values are excluded from serialization.
- **features** — compatibility exports for historical feature bases plus the
  canonical cross-cutting HITL settings contract.
- **loading/loader** — :func:`load_yaml` (optional fallback or required
  fail-closed mode) and
  :func:`build_section` (map a YAML section onto a config model).
- **credentials** — :func:`resolve_aws_environment` (probe the ambient AWS
  credential surface into an :class:`AwsEnvironment`).
- **env** — :func:`apply_env_overrides` (declarative in-place env overrides) and
  :func:`env_bool` (the shared truthy-string parser).
- **secrets** — :func:`resolve_secret` (Secrets Manager with env fallback).
- **paths** — :class:`ProjectPaths` and :func:`resolve_under` (project-root path
  resolution).
- **references** — strict generated infrastructure-reference manifests with
  source ownership, provenance/digest validation, and environment overlay.
- **cache** — :func:`cached_loader` (memoized singleton settings accessor).

Depends only on ``aigp.shared.contracts`` and the standard library; boto3 is imported
lazily, so importing this package never touches AWS, and it never imports
application code.
"""

from importlib import import_module

from aigp.shared.config.base import (
    AwsEnvironment,
    ConfigModel,
    as_region,
    client_kwargs,
)
from aigp.shared.config.cache import cached_loader
from aigp.shared.config.compiled import (
    CompiledBindingSubject,
    CompiledBundleExpectation,
    load_compiled_configuration_directory,
)
from aigp.shared.config.credentials import resolve_aws_environment
from aigp.shared.config.env import apply_env_overrides, env_bool
from aigp.shared.config.loader import build_section, load_yaml
from aigp.shared.config.paths import ProjectPaths, resolve_under
from aigp.shared.config.references import (
    RUNTIME_REFERENCE_BUNDLE_ENV,
    InfrastructureReferenceManifest,
    apply_infrastructure_reference_file,
    apply_reference_overlay,
    apply_runtime_reference_bundle,
    decode_runtime_reference_bundle,
    encode_runtime_reference_bundle,
    infrastructure_references_path,
    load_infrastructure_references,
    load_reference_overlay,
    persist_infrastructure_references,
)
from aigp.shared.config.secrets import resolve_secret

_IDENTITY_CONFIG_EXPORTS = frozenset(
    {
        "BaseAuthConfig",
        "BaseCognitoAuthConfig",
        "BaseOidcAuthConfig",
        "BaseWorkloadAuthConfig",
    }
)
_FEATURE_EXPORTS = frozenset(
    {
        "BaseAgentCorePolicyGuardrailConfig",
        "BaseAuditObservabilityConfig",
        "BaseAwsObservabilityConfig",
        "BaseCachingConfig",
        "BaseCdConfig",
        "BaseDeploymentSecurityConfig",
        "BaseEvaluationConfig",
        "BaseFinOpsConfig",
        "BaseGatewayConfig",
        "BaseHealthConfig",
        "BaseHitlConfig",
        "BaseJourneyObservabilityConfig",
        "BaseLogObservabilityConfig",
        "BaseMemoryConfig",
        "BaseMetricObservabilityConfig",
        "BaseModelGuardrailConfig",
        "BaseObservabilityConfig",
        "BasePromptGovernanceConfig",
        "BaseRoutingConfig",
        "BaseRoutingTargetConfig",
        "BaseStorageConfig",
        "BaseTemporalConfig",
        "BaseTracingObservabilityConfig",
        "PlatformFeatureSettings",
    }
)


def __getattr__(name: str):
    """Load feature models lazily so owner packages remain import-order safe."""

    if name in _IDENTITY_CONFIG_EXPORTS:
        module_name = "aigp.shared.identity.config"
    elif name in _FEATURE_EXPORTS:
        module_name = "aigp.shared.config.features"
    else:
        raise AttributeError(name)
    value = getattr(import_module(module_name), name)
    globals()[name] = value
    return value

__all__ = [
    "AwsEnvironment",
    "BaseAgentCorePolicyGuardrailConfig",
    "BaseHitlConfig",
    "BaseModelGuardrailConfig",
    "BaseStorageConfig",
    "CompiledBindingSubject",
    "CompiledBundleExpectation",
    "ConfigModel",
    "InfrastructureReferenceManifest",
    "PlatformFeatureSettings",
    "ProjectPaths",
    "RUNTIME_REFERENCE_BUNDLE_ENV",
    "apply_env_overrides",
    "apply_infrastructure_reference_file",
    "apply_reference_overlay",
    "apply_runtime_reference_bundle",
    "as_region",
    "build_section",
    "cached_loader",
    "client_kwargs",
    "decode_runtime_reference_bundle",
    "encode_runtime_reference_bundle",
    "env_bool",
    "infrastructure_references_path",
    "load_compiled_configuration_directory",
    "load_infrastructure_references",
    "load_reference_overlay",
    "load_yaml",
    "persist_infrastructure_references",
    "resolve_aws_environment",
    "resolve_secret",
    "resolve_under",
]
