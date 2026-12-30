"""Typed registration manifests, profiles, admission, and publication."""

from aigp.control_plane.registry.registration.admission import RegistryAdmission
from aigp.control_plane.registry.registration.compat import (
    AgentCapability,
    RegistryRecordSpec,
)
from aigp.control_plane.registry.registration.manifests import (
    AgentManifest,
    ApiManifest,
    GatewayManifest,
    McpServerManifest,
    ModelTargetManifest,
    RegistrationRequirements,
)
from aigp.control_plane.registry.registration.profiles import ProtocolMinimumProfile
from aigp.control_plane.registry.registration.publication import (
    RegistryPublicationService,
)

__all__ = [
    "AgentCapability",
    "AgentManifest",
    "ApiManifest",
    "GatewayManifest",
    "McpServerManifest",
    "ModelTargetManifest",
    "ProtocolMinimumProfile",
    "RegistrationRequirements",
    "RegistryAdmission",
    "RegistryPublicationService",
    "RegistryRecordSpec",
]
