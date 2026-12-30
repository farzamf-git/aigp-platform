"""Stable SDK for reusable, deterministic agentic FinOps."""

from typing import TYPE_CHECKING

from aigp.governance.finops.allocation.shared import allocate_shared_cost
from aigp.governance.finops.contracts.models import (
    AgentCoreAttribution,
    AllocationContext,
    AwsBudgetDefinition,
    BudgetAction,
    BudgetDecision,
    BudgetLimit,
    BudgetPolicy,
    BudgetScope,
    BudgetWindow,
    CostEstimate,
    CostGroupBy,
    CostGroupType,
    CostQuery,
    CurReconciliationQuery,
    CurReconciliationRow,
    EnforcementMode,
    InvocationUsageRecord,
    PricingStatus,
    RateCardLine,
    RateCardSnapshot,
    SharedAllocationRule,
    SignedRateCardArtifact,
    UsageEvent,
    UsageKind,
)
from aigp.governance.finops.integrations.adapters import (
    AgenticObservabilityHook,
    allocation_from_identity,
    allocation_from_identity_evidence,
    bedrock_request_metadata,
    cost_allocation_tags,
)
from aigp.governance.finops.metering.events import (
    agentcore_runtime_metric_dimensions,
    agentcore_runtime_reservation_quantities,
    agentcore_runtime_usage_event,
    converse_quantities,
    usage_event,
)
from aigp.governance.finops.metering.runtime_logs import (
    parse_agentcore_runtime_usage_logs,
)
from aigp.governance.finops.metering.tokens import conservative_token_upper_bound
from aigp.governance.finops.pricing.service import (
    CostEstimator,
    KmsSignedRateCardProvider,
    StaticRateCardProvider,
    canonical_rate_card_payload,
)
from aigp.governance.finops.profiles.composition import (
    PRODUCTION_FINOPS_PROFILE,
    STANDALONE_FINOPS_PROFILE,
)
from aigp.governance.finops.providers.aws.athena import (
    AthenaCur2Adapter,
    cur2_application_reconciliation_sql,
)
from aigp.governance.finops.providers.aws.budgets import AwsBudgetsAdapter
from aigp.governance.finops.providers.aws.cost_explorer import CostExplorerAdapter
from aigp.governance.finops.providers.aws.errors import AWSFinOpsAdapterError
from aigp.governance.finops.providers.aws.firehose import FirehoseUsageSink
from aigp.governance.finops.providers.local.sinks import InMemoryUsageSink
from aigp.governance.finops.reconciliation.service import (
    reconcile_billed_cost,
    reconcile_usage_sources,
)
from aigp.shared.contracts.execution.models import (
    RuntimeComputeType as AgentCoreComputeType,
)
from aigp.shared.contracts.execution.models import (
    RuntimePlatformVersion as AgentCorePlatformVersion,
)

if TYPE_CHECKING:
    from aigp.governance.finops.evidence.service import FinOpsEvidence

__all__ = [
    "AWSFinOpsAdapterError",
    "AgentCoreAttribution",
    "AgentCoreComputeType",
    "AgentCorePlatformVersion",
    "AgenticObservabilityHook",
    "AllocationContext",
    "AthenaCur2Adapter",
    "AwsBudgetDefinition",
    "AwsBudgetsAdapter",
    "BudgetAction",
    "BudgetDecision",
    "BudgetLimit",
    "BudgetPolicy",
    "BudgetScope",
    "BudgetWindow",
    "CostEstimate",
    "CostEstimator",
    "CostExplorerAdapter",
    "CostGroupBy",
    "CostGroupType",
    "CostQuery",
    "CurReconciliationQuery",
    "CurReconciliationRow",
    "EnforcementMode",
    "FinOpsEvidence",
    "FirehoseUsageSink",
    "InMemoryUsageSink",
    "InvocationUsageRecord",
    "KmsSignedRateCardProvider",
    "PRODUCTION_FINOPS_PROFILE",
    "PricingStatus",
    "RateCardLine",
    "RateCardSnapshot",
    "STANDALONE_FINOPS_PROFILE",
    "SharedAllocationRule",
    "SignedRateCardArtifact",
    "StaticRateCardProvider",
    "UsageEvent",
    "UsageKind",
    "agentcore_runtime_metric_dimensions",
    "agentcore_runtime_reservation_quantities",
    "agentcore_runtime_usage_event",
    "allocate_shared_cost",
    "allocation_from_identity",
    "allocation_from_identity_evidence",
    "bedrock_request_metadata",
    "canonical_rate_card_payload",
    "conservative_token_upper_bound",
    "converse_quantities",
    "cost_allocation_tags",
    "cur2_application_reconciliation_sql",
    "parse_agentcore_runtime_usage_logs",
    "reconcile_billed_cost",
    "reconcile_usage_sources",
    "usage_event",
]


def __getattr__(name: str):
    """Load the optional Contracts evidence adapter only when requested."""

    if name == "FinOpsEvidence":
        from aigp.governance.finops.evidence.service import FinOpsEvidence

        return FinOpsEvidence
    raise AttributeError(name)
