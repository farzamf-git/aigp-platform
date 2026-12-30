"""Ownership-based, offline-first evaluation capability for agent systems.

Applications own datasets, business thresholds, privacy projections, and judge
prompts. This package owns portable contracts, deterministic execution,
provider adapters, campaigns, optimization mechanics, evidence, and integration
ports. AWS clients and cross-capability implementations are always injected.
"""

from aigp.governance.evaluation.campaigns import CampaignHandle, CampaignMode
from aigp.governance.evaluation.contracts.models import (
    ArchitectureEfficiencyEvidence,
    DatasetManifest,
    EvaluationCase,
    EvaluationResult,
    EvaluationRun,
    EvaluationScore,
    EvaluationSubjectKind,
    EvaluationSubjectRef,
    IdentityControlDecision,
    IdentityControlEvidence,
    MatchMode,
    RegressionBudget,
    RunSummary,
    SpanEvidence,
    SpanStatus,
    ToolCallEvidence,
    TrajectoryEvidence,
)
from aigp.governance.evaluation.datasets import EvaluationBundle
from aigp.governance.evaluation.datasets.memory import InMemoryDataset
from aigp.governance.evaluation.evaluators.deterministic import (
    ArchitectureEfficiencyEvaluator,
    ExactMatchEvaluator,
    IdentityControlEvaluator,
    LatencyBudgetEvaluator,
    OutcomeEvaluator,
    RoutingBehaviorEvaluator,
    StructuredMatchEvaluator,
    TokenBudgetEvaluator,
    ToolCallBudgetEvaluator,
)
from aigp.governance.evaluation.evaluators.judgment import (
    CalibrationEvaluator,
    JudgeVerdict,
    LlmJudgeEvaluator,
)
from aigp.governance.evaluation.evidence.lifecycle import EvaluationEvidence
from aigp.governance.evaluation.execution.managed_jobs import (
    JobFailed,
    JobTimeout,
    run_job_to_completion,
)
from aigp.governance.evaluation.execution.reports import (
    render_json,
    render_junit,
    render_markdown,
)
from aigp.governance.evaluation.execution.runner import (
    EvaluationRunner,
    RegressionBudgetExceeded,
)
from aigp.governance.evaluation.execution.suite import (
    SuiteExceeded,
    SuiteResult,
    SuiteSummary,
    run_suite,
    summarize_suite,
)
from aigp.governance.evaluation.lifecycle import (
    EvaluationResourceKind,
    EvaluationResourceRef,
    EvaluationTeardownPlan,
)
from aigp.governance.evaluation.lifecycle.ownership import (
    OwnershipRecordingAgentCoreAdapter,
    OwnershipRecordingBedrockAdapter,
)
from aigp.governance.evaluation.optimization import (
    ConfigurationBundleRef,
    OptimizationApproval,
    OptimizationProposal,
)
from aigp.governance.evaluation.optimization.models import (
    proposal_from_recommendation,
    select_ab_test_winner,
)
from aigp.governance.evaluation.providers import run_provider_chain
from aigp.governance.evaluation.providers.agentcore.client import (
    AgentCoreEvaluationAdapter,
    BedrockEvaluationAdapter,
)
from aigp.governance.evaluation.providers.chain import ProviderAttempt, ProviderOutcome
from aigp.governance.evaluation.providers.local import InMemoryResultSink
from aigp.governance.evaluation.providers.normalization import (
    evaluation_run_from_agentcore,
    evaluation_run_from_bedrock_job,
    evaluation_run_from_metrics,
)
from aigp.governance.evaluation.trajectories.memory import InMemoryTrajectories

__all__ = [
    "AgentCoreEvaluationAdapter",
    "ArchitectureEfficiencyEvaluator",
    "ArchitectureEfficiencyEvidence",
    "BedrockEvaluationAdapter",
    "CalibrationEvaluator",
    "CampaignHandle",
    "CampaignMode",
    "ConfigurationBundleRef",
    "DatasetManifest",
    "EvaluationBundle",
    "EvaluationCase",
    "EvaluationEvidence",
    "EvaluationResourceKind",
    "EvaluationResourceRef",
    "EvaluationResult",
    "EvaluationRun",
    "EvaluationRunner",
    "EvaluationScore",
    "EvaluationSubjectKind",
    "EvaluationSubjectRef",
    "EvaluationTeardownPlan",
    "ExactMatchEvaluator",
    "IdentityControlDecision",
    "IdentityControlEvaluator",
    "IdentityControlEvidence",
    "InMemoryDataset",
    "InMemoryResultSink",
    "InMemoryTrajectories",
    "JobFailed",
    "JobTimeout",
    "JudgeVerdict",
    "LatencyBudgetEvaluator",
    "LlmJudgeEvaluator",
    "MatchMode",
    "OptimizationApproval",
    "OptimizationProposal",
    "OutcomeEvaluator",
    "OwnershipRecordingAgentCoreAdapter",
    "OwnershipRecordingBedrockAdapter",
    "ProviderAttempt",
    "ProviderOutcome",
    "RegressionBudget",
    "RegressionBudgetExceeded",
    "RoutingBehaviorEvaluator",
    "RunSummary",
    "SpanEvidence",
    "SpanStatus",
    "StructuredMatchEvaluator",
    "SuiteExceeded",
    "SuiteResult",
    "SuiteSummary",
    "TokenBudgetEvaluator",
    "ToolCallBudgetEvaluator",
    "ToolCallEvidence",
    "TrajectoryEvidence",
    "evaluation_run_from_agentcore",
    "evaluation_run_from_bedrock_job",
    "evaluation_run_from_metrics",
    "proposal_from_recommendation",
    "render_json",
    "render_junit",
    "render_markdown",
    "run_job_to_completion",
    "run_provider_chain",
    "run_suite",
    "select_ab_test_winner",
    "summarize_suite",
]
