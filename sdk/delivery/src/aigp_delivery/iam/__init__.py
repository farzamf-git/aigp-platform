"""Stable public API for the reusable IAM capability.

The package separates portable contracts, pure planning and validation,
provider adapters, lifecycle orchestration, content-free evidence, profiles,
and optional integrations. Applications retain concrete role names, resource
bindings, and business topology.
"""

from aigp_delivery.iam.contracts.models import (
    AssumeRoleSessionRequest,
    AwsPolicyType,
    AwsPolicyValidationFinding,
    IamChangeKind,
    IamFindingSeverity,
    IamPlan,
    PolicySimulationDecision,
    PolicySimulationEvidence,
    PolicySimulationRequest,
    RoleSnapshot,
    RoleSpec,
    TrustAction,
    TrustCondition,
    TrustPrincipalType,
)
from aigp_delivery.iam.documents.builders import (
    actions_of,
    inline_policy,
    inline_policy_name,
    trust_policy,
)
from aigp_delivery.iam.errors import IamProviderError, IamValidationError
from aigp_delivery.iam.evidence.models import IamOperationStatus
from aigp_delivery.iam.integrations.agentcore_harness import (
    AGENTCORE_HARNESS_CLOUDTRAIL_RESOURCE_TYPE,
    agentcore_harness_caller_requirements,
    agentcore_harness_execution_role,
    agentcore_runtime_network_guardrails,
)
from aigp_delivery.iam.integrations.deployment import DeploymentConsoleReporter
from aigp_delivery.iam.integrations.identity import assume_role_request_from_identity
from aigp_delivery.iam.integrations.observability import (
    ObservabilityAccessPlan,
    ObservabilityRolePurpose,
    ObservabilityRoleRequirement,
    PolicyStatementRequirement,
    WorkloadEvidenceRequirement,
    audit_role_requirement,
    emit_role_requirement,
    monitoring_materializer_role_requirement,
    query_role_requirement,
    unmask_role_requirement,
)
from aigp_delivery.iam.integrations.policies import agentcore_policy_management_role
from aigp_delivery.iam.lifecycle.service import IamLifecycleService
from aigp_delivery.iam.manifest import load_packaged_iam_manifest
from aigp_delivery.iam.manifest.compiler import (
    audit_role_catalog,
    compiled_manifest_document,
)
from aigp_delivery.iam.manifest.loader import load_iam_manifest
from aigp_delivery.iam.manifest.models import (
    IamManifest,
    IamRoleInventoryEntry,
    IamRoleSource,
)
from aigp_delivery.iam.planning.diff import plan_role
from aigp_delivery.iam.planning.simulation import simulation_plan_for_role
from aigp_delivery.iam.profiles.config import IamProfile
from aigp_delivery.iam.providers.aws import AwsIamProvider
from aigp_delivery.iam.validation.policies import validate_catalog, validate_role

__all__ = [
    "AGENTCORE_HARNESS_CLOUDTRAIL_RESOURCE_TYPE",
    "AssumeRoleSessionRequest",
    "AwsIamProvider",
    "AwsPolicyType",
    "AwsPolicyValidationFinding",
    "DeploymentConsoleReporter",
    "IamChangeKind",
    "IamFindingSeverity",
    "IamLifecycleService",
    "IamManifest",
    "IamOperationStatus",
    "IamPlan",
    "IamProfile",
    "IamProviderError",
    "IamRoleInventoryEntry",
    "IamRoleSource",
    "IamValidationError",
    "ObservabilityAccessPlan",
    "ObservabilityRolePurpose",
    "ObservabilityRoleRequirement",
    "PolicySimulationDecision",
    "PolicySimulationEvidence",
    "PolicySimulationRequest",
    "PolicyStatementRequirement",
    "RoleSnapshot",
    "RoleSpec",
    "TrustAction",
    "TrustCondition",
    "TrustPrincipalType",
    "WorkloadEvidenceRequirement",
    "actions_of",
    "agentcore_harness_caller_requirements",
    "agentcore_harness_execution_role",
    "agentcore_policy_management_role",
    "agentcore_runtime_network_guardrails",
    "assume_role_request_from_identity",
    "audit_role_catalog",
    "audit_role_requirement",
    "compiled_manifest_document",
    "emit_role_requirement",
    "inline_policy",
    "inline_policy_name",
    "load_iam_manifest",
    "load_packaged_iam_manifest",
    "monitoring_materializer_role_requirement",
    "plan_role",
    "query_role_requirement",
    "simulation_plan_for_role",
    "trust_policy",
    "unmask_role_requirement",
    "validate_catalog",
    "validate_role",
]
