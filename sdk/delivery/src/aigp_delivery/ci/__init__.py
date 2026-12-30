"""Reusable CI quality gates for agent systems.

``aigp_delivery.ci`` drives an evaluation *suite* as a CI gate: it takes completed
evaluation runs, turns them into CI-consumable reports and a process exit code,
and can normalize the passing suite into immutable evaluation evidence. It also
defines vendor-neutral check, artifact, policy, and release-candidate models. A
release candidate can be produced only when evaluation evidence and every
required workload check pass.

Suite aggregation and the regression gate live in
``aigp.governance.evaluation`` (``run_suite`` / ``SuiteResult``);
``aigp_delivery.ci`` adds CI-format reporting and release
eligibility. Managed evaluation job APIs remain owned by Evaluation rather
than being re-exported through Delivery. The provider-neutral core imports no
application code or cloud SDK. Optional provider adapters remain under
explicit ``integrations`` modules.
"""

from aigp_delivery.ci.contracts import CheckEvidence
from aigp_delivery.ci.contracts.certification import (
    CertificationSuitePolicy,
    evaluation_evidence_digest,
)
from aigp_delivery.ci.contracts.evidence import (
    ArtifactEvidence,
    CheckStatus,
    CICheck,
    EvaluationEvidence,
    EvidenceAttribute,
)
from aigp_delivery.ci.contracts.releases import ReleaseCandidate, ReleaseGatePolicy
from aigp_delivery.ci.evidence import render_suite_json
from aigp_delivery.ci.evidence.projections import (
    adoption_gate_evidence,
    publish_release_candidate_evidence,
    release_candidate_evidence,
)
from aigp_delivery.ci.evidence.reports import render_suite_junit, render_suite_markdown
from aigp_delivery.ci.evidence.workspace import ReleaseEvidenceWorkspace
from aigp_delivery.ci.execution.credentials import (
    CredentialEnvironmentPolicy,
    isolated_environment,
)
from aigp_delivery.ci.execution.models import CommandExecution
from aigp_delivery.ci.execution.runner import (
    profile_result_from_json,
    run_profile,
    write_profile_result,
)
from aigp_delivery.ci.gates import run_gate
from aigp_delivery.ci.gates.conformance import (
    AdoptionConformancePolicy,
    DependencyDirectionPolicy,
    DependencyEdge,
    DependencySnapshot,
    dependency_direction_gate,
    evidence_redaction_gate,
    evidence_schema_gate,
    full_adoption_gate,
)
from aigp_delivery.ci.gates.evaluation import gate_exit_code, write_reports
from aigp_delivery.ci.gates.vex import (
    VulnerabilityException,
    apply_vulnerability_exceptions,
)
from aigp_delivery.ci.gates.vulnerability import (
    VulnerabilityPolicy,
    enforce_vulnerability_policy,
)
from aigp_delivery.ci.profiles import CIProfile
from aigp_delivery.ci.profiles.models import (
    CIControl,
    CIProfileResult,
    CommandCheck,
    CredentialMode,
)
from aigp_delivery.ci.release import ReleaseStandard
from aigp_delivery.ci.release.candidates import (
    ReleaseCandidateBlocked,
    evaluation_evidence_from_suite,
    produce_release_candidate,
)
from aigp_delivery.ci.release.certification import (
    EVIDENCE_MISSING,
    CertificationRefused,
    GenericCertifier,
    certify_suite,
)

__all__ = [
    "AdoptionConformancePolicy",
    "ArtifactEvidence",
    "CICheck",
    "CIControl",
    "CIProfile",
    "CIProfileResult",
    "CertificationRefused",
    "CertificationSuitePolicy",
    "CheckEvidence",
    "CheckStatus",
    "CommandCheck",
    "CommandExecution",
    "CredentialEnvironmentPolicy",
    "CredentialMode",
    "DependencyDirectionPolicy",
    "DependencyEdge",
    "DependencySnapshot",
    "EVIDENCE_MISSING",
    "EvaluationEvidence",
    "EvidenceAttribute",
    "GenericCertifier",
    "ReleaseCandidate",
    "ReleaseCandidateBlocked",
    "ReleaseEvidenceWorkspace",
    "ReleaseGatePolicy",
    "ReleaseStandard",
    "VulnerabilityException",
    "VulnerabilityPolicy",
    "adoption_gate_evidence",
    "apply_vulnerability_exceptions",
    "certify_suite",
    "dependency_direction_gate",
    "enforce_vulnerability_policy",
    "evaluation_evidence_digest",
    "evaluation_evidence_from_suite",
    "evidence_redaction_gate",
    "evidence_schema_gate",
    "full_adoption_gate",
    "gate_exit_code",
    "isolated_environment",
    "produce_release_candidate",
    "profile_result_from_json",
    "publish_release_candidate_evidence",
    "release_candidate_evidence",
    "render_suite_json",
    "render_suite_junit",
    "render_suite_markdown",
    "run_gate",
    "run_profile",
    "write_profile_result",
    "write_reports",
]
