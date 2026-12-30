"""Lightweight composition core for modular AIGP adoption."""

from aigp._version import __version__
from aigp.core.adoption import (
    AdoptionStage,
    AigpApplication,
    CapabilityAdoption,
)
from aigp.core.capabilities import CAPABILITIES, CAPABILITY_BY_NAME, AigpDomain
from aigp.core.composition import AigpComposition
from aigp.core.execution import AigpExecutionContext, current_execution_context
from aigp.core.integrations import IdentityObservabilityBridge, IntegrationDefinition
from aigp.core.profiles import CORE_PROFILE, FULL_PROFILE, build_profile

__all__ = [
    "AdoptionStage",
    "CAPABILITIES",
    "CAPABILITY_BY_NAME",
    "CORE_PROFILE",
    "CapabilityAdoption",
    "FULL_PROFILE",
    "AigpApplication",
    "AigpComposition",
    "AigpDomain",
    "AigpExecutionContext",
    "IdentityObservabilityBridge",
    "IntegrationDefinition",
    "__version__",
    "build_profile",
    "current_execution_context",
]
