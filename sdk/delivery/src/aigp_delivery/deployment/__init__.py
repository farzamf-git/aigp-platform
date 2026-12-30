"""Ownership-based deployment lifecycle for reusable agentic platforms.

Applications own exact resources and topology. This package owns immutable
plans, dependency ordering, governed lifecycle engines, AWS cleanup and
provisioning adapters, and compatibility exports. Peer capabilities integrate
through structural ports, never reverse imports. AWS SDK access remains lazy.
"""

from aigp.shared.contracts.execution.models import (
    RuntimeComputeType,
    RuntimePlatformVersion,
)
from aigp_delivery.deployment.cleanup import CleanupContext
from aigp_delivery.deployment.cleanup.aws import build_aws_cleanup_registry
from aigp_delivery.deployment.cleanup.ownership import OwnershipGuard
from aigp_delivery.deployment.cleanup.protocols import (
    CallableCleaner,
    CleanerRegistry,
    CleanupResult,
)
from aigp_delivery.deployment.cloudformation import CloudFormationDeployer
from aigp_delivery.deployment.console import StepError
from aigp_delivery.deployment.contracts.evidence import LifecycleEvidence
from aigp_delivery.deployment.contracts.plans import (
    DeploymentPlan,
    LifecycleAction,
    TeardownMode,
    TeardownPlan,
)
from aigp_delivery.deployment.contracts.resources import (
    ResourceInventory,
    ResourceKind,
    ResourceRef,
)
from aigp_delivery.deployment.contracts.results import LifecycleStatus, PlanResult
from aigp_delivery.deployment.contracts.review import (
    DeploymentReviewIntent,
    DeploymentReviewReceipt,
    DeploymentTarget,
    ProviderPreview,
    ReadinessReport,
    ReadinessRequirement,
    ReviewReference,
)
from aigp_delivery.deployment.contracts.runtime import (
    RuntimeBlueGreenReplacement,
    RuntimeDeploymentProfile,
    RuntimeTrafficBoundary,
    RuntimeVersionUpdate,
)
from aigp_delivery.deployment.health_observability import (
    HealthObservabilityMaterializationContext,
    HealthObservabilityMaterializer,
)
from aigp_delivery.deployment.integrations.ports import (
    AuthorizationContext,
    ChangeApprovalEvidence,
    LifecycleBarrierEvidence,
    TrafficDrainPort,
)
from aigp_delivery.deployment.lifecycle.deployment import (
    DeploymentEngine,
    ReviewedDeploymentExecutor,
)
from aigp_delivery.deployment.lifecycle.resource import (
    ResourceLifecycleEngine,
    ResourceLifecyclePolicy,
    ResourceLifecycleState,
    ResourceObservation,
)
from aigp_delivery.deployment.lifecycle.teardown import TeardownEngine
from aigp_delivery.deployment.observability import (
    ApplicationSignalsDeploymentSpec,
    CloudTrailAthenaDeploymentSpec,
    CloudTrailHealthDetectionDeploymentSpec,
    DataProtectionSpec,
    DestinationOwnership,
    FieldIndexSpec,
    InstrumentationMode,
    LogGroupDeploymentSpec,
    LogStorageClass,
    OamDeploymentSpec,
    ObservabilityDeploymentSpec,
    RetentionSpec,
    ServiceLevelObjectiveDeploymentSpec,
    SyntheticCanaryDeploymentSpec,
    TelemetryDestinationSpec,
    TelemetrySignal,
    TransactionSearchDeploymentSpec,
    WorkloadEvidenceSpec,
)
from aigp_delivery.deployment.planning import (
    bind_review_intent,
    bind_review_receipt,
    validate_reviewed_plan,
)
from aigp_delivery.deployment.planning.digest import plan_digest
from aigp_delivery.deployment.planning.plans import (
    build_deployment_plan,
    build_teardown_plan,
)
from aigp_delivery.deployment.profiles.production import production_profile
from aigp_delivery.deployment.profiles.reviewed import reviewed_profile
from aigp_delivery.deployment.profiles.teardown import (
    hard_teardown_profile,
    soft_teardown_profile,
)
from aigp_delivery.deployment.rds_snapshots import (
    capture_stack_rds_snapshot_cleanup_plan,
    confirm_stack_deleted,
    delete_new_owned_stack_snapshots,
)
from aigp_delivery.deployment.teardown import ResourceSweeper

__all__ = [
    "ApplicationSignalsDeploymentSpec",
    "AuthorizationContext",
    "CallableCleaner",
    "ChangeApprovalEvidence",
    "CleanerRegistry",
    "CleanupContext",
    "CleanupResult",
    "CloudFormationDeployer",
    "CloudTrailAthenaDeploymentSpec",
    "CloudTrailHealthDetectionDeploymentSpec",
    "DataProtectionSpec",
    "DeploymentEngine",
    "DeploymentPlan",
    "DeploymentReviewIntent",
    "DeploymentReviewReceipt",
    "DeploymentTarget",
    "DestinationOwnership",
    "FieldIndexSpec",
    "HealthObservabilityMaterializationContext",
    "HealthObservabilityMaterializer",
    "InstrumentationMode",
    "LifecycleAction",
    "LifecycleBarrierEvidence",
    "LifecycleEvidence",
    "LifecycleStatus",
    "LogGroupDeploymentSpec",
    "LogStorageClass",
    "OamDeploymentSpec",
    "ObservabilityDeploymentSpec",
    "OwnershipGuard",
    "PlanResult",
    "ProviderPreview",
    "ReadinessReport",
    "ReadinessRequirement",
    "ResourceInventory",
    "ResourceKind",
    "ResourceLifecycleEngine",
    "ResourceLifecyclePolicy",
    "ResourceLifecycleState",
    "ResourceObservation",
    "ResourceRef",
    "ResourceSweeper",
    "RetentionSpec",
    "ReviewReference",
    "ReviewedDeploymentExecutor",
    "RuntimeBlueGreenReplacement",
    "RuntimeComputeType",
    "RuntimeDeploymentProfile",
    "RuntimePlatformVersion",
    "RuntimeTrafficBoundary",
    "RuntimeVersionUpdate",
    "ServiceLevelObjectiveDeploymentSpec",
    "StepError",
    "SyntheticCanaryDeploymentSpec",
    "TeardownEngine",
    "TeardownMode",
    "TeardownPlan",
    "TelemetryDestinationSpec",
    "TelemetrySignal",
    "TrafficDrainPort",
    "TransactionSearchDeploymentSpec",
    "WorkloadEvidenceSpec",
    "bind_review_intent",
    "bind_review_receipt",
    "build_aws_cleanup_registry",
    "build_deployment_plan",
    "build_teardown_plan",
    "capture_stack_rds_snapshot_cleanup_plan",
    "confirm_stack_deleted",
    "delete_new_owned_stack_snapshots",
    "hard_teardown_profile",
    "plan_digest",
    "production_profile",
    "reviewed_profile",
    "soft_teardown_profile",
    "validate_reviewed_plan",
]
