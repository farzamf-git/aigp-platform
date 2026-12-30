"""Public contracts and entry points for AIGP certification.

Engine components remain grouped by ownership under ``catalog``, ``planning``,
``evidence``, ``retry``, ``execution``, and ``lifecycle``.
"""

from aigp_testing._version import __version__
from aigp_testing.adoption.context_boundaries import (
    ContextBoundaryCallError,
    ContextBoundaryCallRule,
    ContextBoundaryCallViolation,
    validate_context_boundary_calls,
)
from aigp_testing.adoption.imports import (
    ConsumerImportBoundaryError,
    ConsumerImportViolation,
    load_public_api_snapshot,
    public_sdk_module_allowlist,
    validate_consumer_sdk_imports,
)
from aigp_testing.adoption.validation import validate_application_adoption
from aigp_testing.artifacts.contracts import (
    ArtifactFinding,
    ArtifactInventory,
    ArtifactKind,
    ArtifactParityError,
    ArtifactRecord,
    BuildspecPhase,
    GeneratedCopySource,
)
from aigp_testing.artifacts.scanner import ArtifactParityScanner
from aigp_testing.contracts import *  # noqa: F403
from aigp_testing.contracts import __all__ as _contract_exports
from aigp_testing.deployment_contracts import (
    InfrastructureReferenceGraph,
    ReferenceConsumer,
    ReferenceProducer,
    validate_reference_graph,
)
from aigp_testing.deployment_contracts.models import (
    IAMActionSet,
    IAMCoverageReport,
    OperationInventory,
    OperationRequirement,
    ReferenceGraphReport,
    ValidationIssue,
)
from aigp_testing.deployment_contracts.validation import (
    action_is_covered,
    validate_iam_coverage,
)
from aigp_testing.evidence import (
    ContextCompilationEvidenceProfile,
    evaluate_context_compilation_evidence,
)
from aigp_testing.evidence.context_compilation import (
    ContextCompilationEvidenceEvaluation,
)
from aigp_testing.evidence.workspace import EvidenceWorkspace
from aigp_testing.integrations import load_aigp_catalog
from aigp_testing.integrations.aigp import (
    aigp_catalog_fingerprint,
    canonical_capability_dependencies,
    load_packaged_aigp_catalog,
    packaged_aigp_catalog_fingerprint,
)
from aigp_testing.integrations.aws.transaction_search import (
    AwsSpanNormalizationResult,
    normalize_transaction_search_span_rows,
)
from aigp_testing.planning import fingerprint_files, stable_fingerprint
from aigp_testing.planning.impact import (
    CapabilityChangeImpactPlanner,
    CapabilityImpactPlanner,
    ChangeImpactReport,
    plan_change_impact,
)
from aigp_testing.replay.engine import FakeClock, LifecycleReplayEngine
from aigp_testing.replay.fixtures import load_fixture
from aigp_testing.replay.models import (
    LifecycleObservation,
    LifecycleOperation,
    LifecycleReplayFixture,
    LifecycleReplayReport,
    ObservationDisposition,
    OutcomeClassification,
    ReplayedObservation,
    ReplayTermination,
)
from aigp_testing.schema import (
    render_schemas,
    schema_manifest,
    stale_schemas,
    write_schemas,
)
from aigp_testing.source import SourceIdentity, resolve_source_identity
from aigp_testing.work_items import (
    WorkItem,
    WorkItemStatus,
    WorkPlan,
    build_work_plan,
    render_work_plan_json,
    write_work_plan,
)

__all__ = [
    *_contract_exports,
    "__version__",
    "ConsumerImportBoundaryError",
    "ConsumerImportViolation",
    "ContextBoundaryCallError",
    "ContextBoundaryCallRule",
    "ContextBoundaryCallViolation",
    "ArtifactFinding",
    "ArtifactInventory",
    "ArtifactKind",
    "ArtifactParityError",
    "ArtifactParityScanner",
    "ArtifactRecord",
    "BuildspecPhase",
    "GeneratedCopySource",
    "CapabilityChangeImpactPlanner",
    "CapabilityImpactPlanner",
    "ChangeImpactReport",
    "ContextCompilationEvidenceEvaluation",
    "ContextCompilationEvidenceProfile",
    "FakeClock",
    "AwsSpanNormalizationResult",
    "IAMActionSet",
    "IAMCoverageReport",
    "InfrastructureReferenceGraph",
    "LifecycleObservation",
    "LifecycleOperation",
    "LifecycleReplayEngine",
    "LifecycleReplayFixture",
    "LifecycleReplayReport",
    "ObservationDisposition",
    "OperationInventory",
    "OperationRequirement",
    "OutcomeClassification",
    "ReferenceConsumer",
    "ReferenceGraphReport",
    "ReferenceProducer",
    "ReplayedObservation",
    "ReplayTermination",
    "ValidationIssue",
    "action_is_covered",
    "canonical_capability_dependencies",
    "evaluate_context_compilation_evidence",
    "aigp_catalog_fingerprint",
    "load_aigp_catalog",
    "load_public_api_snapshot",
    "load_packaged_aigp_catalog",
    "normalize_transaction_search_span_rows",
    "packaged_aigp_catalog_fingerprint",
    "public_sdk_module_allowlist",
    "EvidenceWorkspace",
    "WorkItem",
    "WorkItemStatus",
    "WorkPlan",
    "build_work_plan",
    "resolve_source_identity",
    "fingerprint_files",
    "load_fixture",
    "plan_change_impact",
    "render_schemas",
    "render_work_plan_json",
    "schema_manifest",
    "stable_fingerprint",
    "stale_schemas",
    "SourceIdentity",
    "write_schemas",
    "write_work_plan",
    "validate_application_adoption",
    "validate_context_boundary_calls",
    "validate_consumer_sdk_imports",
    "validate_iam_coverage",
    "validate_reference_graph",
]
