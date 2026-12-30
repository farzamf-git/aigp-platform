"""Ownership layout and compatibility facade checks."""

from __future__ import annotations

from aigp_delivery.cd.contracts import ArtifactBindingMode as OwnedArtifactBindingMode
from aigp_delivery.cd.contracts import DeployableArtifact as LegacyDeployableArtifact
from aigp_delivery.cd.contracts.models import (
    ArtifactBindingMode,
    CertificationSuiteBinding,
    DeployableArtifact,
)
from aigp_delivery.cd.evidence import EnvelopePromotionRecorder
from aigp_delivery.cd.integrations.ports import PromotionRecorder
from aigp_delivery.cd.orchestration import (
    PromotionCoordinator as LegacyPromotionCoordinator,
)
from aigp_delivery.cd.orchestration.coordinator import PromotionCoordinator
from aigp_delivery.cd.policy.certification_binding import (
    require_release_certification_binding,
)
from aigp_delivery.cd.profiles import BaseCdConfig


def test_public_and_legacy_imports_resolve_to_owned_implementations() -> None:
    assert ArtifactBindingMode is OwnedArtifactBindingMode
    assert DeployableArtifact is LegacyDeployableArtifact
    assert PromotionCoordinator is LegacyPromotionCoordinator
    assert (
        PromotionCoordinator.__module__ == "aigp_delivery.cd.orchestration.coordinator"
    )
    assert DeployableArtifact.__module__ == "aigp_delivery.cd.contracts.models"
    assert EnvelopePromotionRecorder.__module__ == "aigp_delivery.cd.evidence.events"
    assert PromotionRecorder.__module__ == "aigp_delivery.cd.integrations.ports"
    assert CertificationSuiteBinding.__module__ == "aigp_delivery.cd.contracts.models"
    assert (
        require_release_certification_binding.__module__
        == "aigp_delivery.cd.policy.certification_binding"
    )


def test_production_oriented_cd_defaults_require_exact_certification() -> None:
    config = BaseCdConfig()

    assert config.require_signed_release is True
    assert config.require_exact_artifact_binding is True
    assert config.require_certification_suite_binding is True
