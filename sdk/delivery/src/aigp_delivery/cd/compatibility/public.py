"""Stable package-level API assembled from ownership modules."""

from aigp_delivery.cd.contracts import (
    ArtifactBindingMode,
    DeployableArtifact,
    SignedReleaseReference,
)
from aigp_delivery.cd.contracts.models import (
    CandidateDeployment,
    CertificationSuiteBinding,
    EnvironmentPolicy,
    EvidenceKind,
    EvidenceOutcome,
    GateEvidence,
    GatePhase,
    GateRequirement,
    ObservationEvidence,
    ObservationPolicy,
    PromotionContext,
    PromotionEvidence,
    PromotionFailure,
    PromotionRequest,
    PromotionResult,
    PromotionState,
    RollbackPoint,
    StateTransition,
    VerificationContract,
    VerificationScope,
)
from aigp_delivery.cd.evidence import EnvelopePromotionRecorder
from aigp_delivery.cd.evidence.events import (
    DeliveryAdoptionStatus,
    DeliveryEvidenceContext,
    delivery_adoption_evidence,
    promotion_control_evidence,
    promotion_result_evidence,
    promotion_transition_evidence,
)
from aigp_delivery.cd.integrations.ports import (
    CandidateDeploymentPort,
    CandidateObserver,
    Clock,
    IdGenerator,
    PromotionAuthorizer,
    PromotionGateEvaluator,
    PromotionRecorder,
    ReleaseVerifier,
)
from aigp_delivery.cd.orchestration import PromotionCoordinator
from aigp_delivery.cd.orchestration.coordinator import SystemClock, UuidGenerator
from aigp_delivery.cd.policy import require_candidate_artifact_binding
from aigp_delivery.cd.policy.certification_binding import (
    require_release_certification_binding,
)
from aigp_delivery.cd.policy.errors import (
    AgenticCdError,
    InvalidStateTransition,
    PromotionPolicyError,
    UncertainDeploymentEffect,
)
from aigp_delivery.cd.policy.state_machine import (
    ALLOWED_TRANSITIONS,
    is_terminal,
    require_transition,
)

__all__ = [
    "ALLOWED_TRANSITIONS",
    "AgenticCdError",
    "ArtifactBindingMode",
    "CandidateDeployment",
    "CandidateDeploymentPort",
    "CandidateObserver",
    "CertificationSuiteBinding",
    "Clock",
    "DeliveryAdoptionStatus",
    "DeliveryEvidenceContext",
    "DeployableArtifact",
    "EnvironmentPolicy",
    "EnvelopePromotionRecorder",
    "EvidenceKind",
    "EvidenceOutcome",
    "GateEvidence",
    "GatePhase",
    "GateRequirement",
    "IdGenerator",
    "InvalidStateTransition",
    "ObservationEvidence",
    "ObservationPolicy",
    "PromotionAuthorizer",
    "PromotionContext",
    "PromotionCoordinator",
    "PromotionEvidence",
    "PromotionFailure",
    "PromotionGateEvaluator",
    "PromotionPolicyError",
    "UncertainDeploymentEffect",
    "PromotionRecorder",
    "PromotionRequest",
    "PromotionResult",
    "PromotionState",
    "ReleaseVerifier",
    "RollbackPoint",
    "SignedReleaseReference",
    "StateTransition",
    "VerificationContract",
    "VerificationScope",
    "SystemClock",
    "UuidGenerator",
    "delivery_adoption_evidence",
    "is_terminal",
    "promotion_control_evidence",
    "promotion_result_evidence",
    "promotion_transition_evidence",
    "require_candidate_artifact_binding",
    "require_release_certification_binding",
    "require_transition",
]
