"""Reusable Agent Registry registration, governance, and discovery.

The package is organized by ownership: immutable core records, typed
registration/admission, discovery, governance, provider ports, GA AWS and
in-memory providers, and host-injected integrations. Compatibility facades keep
the established public imports stable without coupling the implementation to a
consumer application.
"""

from aigp.control_plane.registry.core.records import (
    RegistryAuditRequirements,
    RegistryContractRequirements,
    RegistryIdentityRequirements,
    RegistryRecord,
    RegistryRecordKind,
    RegistryTelemetryRequirements,
)
from aigp.control_plane.registry.discovery.resolver import RuntimeResolver
from aigp.control_plane.registry.integrations.observability import RegistryTargetEvidence
from aigp.control_plane.registry.providers.aws.control import AgentRegistryControlPlane
from aigp.control_plane.registry.providers.aws.discovery import AgentCoreRegistryAdapter
from aigp.control_plane.registry.providers.memory.catalog import Registry
from aigp.control_plane.registry.registration import (
    AgentManifest,
    McpServerManifest,
    ModelTargetManifest,
    RegistrationRequirements,
    RegistryAdmission,
    RegistryPublicationService,
)
from aigp.control_plane.registry.registration.admission import RegistryAdmissionError
from aigp.control_plane.registry.registration.manifests import AgentSkill, CustomManifest
from aigp.control_plane.registry.registration.profiles import (
    AigpProductionProfile,
    RegistrationProfile,
)

__all__ = [
    "AgentCoreRegistryAdapter",
    "AgentManifest",
    "AgentRegistryControlPlane",
    "AgentSkill",
    "CustomManifest",
    "AigpProductionProfile",
    "McpServerManifest",
    "ModelTargetManifest",
    "RegistrationProfile",
    "RegistrationRequirements",
    "Registry",
    "RegistryAdmission",
    "RegistryAdmissionError",
    "RegistryAuditRequirements",
    "RegistryContractRequirements",
    "RegistryIdentityRequirements",
    "RegistryPublicationService",
    "RegistryRecord",
    "RegistryRecordKind",
    "RegistryTargetEvidence",
    "RegistryTelemetryRequirements",
    "RuntimeResolver",
]
