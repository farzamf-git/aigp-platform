"""Provider-neutral contracts for component, interface, agent, and context boundaries.

``aigp.shared.contracts`` is the foundation the rest of the platform inherits from:

- **Base schema types** (:mod:`aigp.shared.contracts.schema`): a frozen immutable
  model base, generic field/confidence wrappers, common enums, and a
  ``MockConfig`` for simulated services. Application and library models subclass
  these instead of re-declaring conventions.
- **Component contracts** (:mod:`aigp.shared.contracts.components`): boundary
  definitions and payload-neutral envelopes.
- **Interfaces** (:mod:`aigp.shared.contracts.interfaces`): canonical API, MCP,
  tool, and structured-output definitions, bindings, projections, catalogs,
  and compatibility analysis.
- **Agent handoffs** (:mod:`aigp.shared.contracts.agents`): strict invocation
  envelopes, bounded context metadata, safe identity references, and a
  discriminated outcome taxonomy.
- **Agent contract bindings** (:mod:`aigp.shared.contracts.agents.bindings`):
  reusable validation/catalog machinery bound to application-owned Pydantic
  input and output models.
- **Evidence contracts** (:mod:`aigp.shared.contracts.evidence`): immutable,
  provider-neutral evidence envelopes, opaque safe references, integration
  status, and sink/factory protocols.
- **Execution contracts** (:mod:`aigp.shared.contracts.execution`): immutable
  invocation, session, response, trace, request-context, and host/client ports.
- **Guardrail contract** (:mod:`aigp.shared.contracts.guardrails`): the ``Guardrail``
  protocol every guardrail engine implements — its plane, stage, and optional
  binding to a prompt reference.
- **Context firewall** (:mod:`aigp.shared.contracts.context`): a generic,
  domain-agnostic scoped-context validator (least-privilege context passing)
  that host apps parameterize with their own per-component contracts.

The package depends only on ``pydantic`` and the standard library. It never
imports application, agent, deployment, or other AIGP capability code.
"""

from aigp.shared.contracts.agents import AgentInvocation, BoundAgentContract
from aigp.shared.contracts.agents.catalog import AgentContractCatalog
from aigp.shared.contracts.agents.messages import (
    AgentAcceptedAsync,
    AgentContextMetadata,
    AgentError,
    AgentInputRequirement,
    AgentNeedsInput,
    AgentSuccess,
    validate_agent_outcome,
)
from aigp.shared.contracts.artifacts.images import DeployableImageRequirement
from aigp.shared.contracts.components import ComponentContract, ContractEnvelope
from aigp.shared.contracts.components.definitions import ContractKind
from aigp.shared.contracts.context import ContextContract, ContextFirewall
from aigp.shared.contracts.context.findings import ContextFindingCode
from aigp.shared.contracts.context.firewall import ContextLeakageError
from aigp.shared.contracts.evidence import EvidenceEnvelope, SafeReference
from aigp.shared.contracts.evidence.models import EvidenceAttribute, IntegrationStatus
from aigp.shared.contracts.evidence.ports import (
    AuditSink,
    ReferenceFactory,
    TelemetrySink,
)
from aigp.shared.contracts.evidence.versioning import (
    EVIDENCE_SCHEMA_VERSION,
    SchemaVersion,
    require_compatible_version,
)
from aigp.shared.contracts.execution import (
    RuntimeHostKind,
    RuntimeHostTarget,
    RuntimeInvocation,
)
from aigp.shared.contracts.execution.models import RuntimeResponse
from aigp.shared.contracts.guardrails import Guardrail
from aigp.shared.contracts.guardrails.contracts import GuardrailPlane, PromptBinding
from aigp.shared.contracts.inference import (
    InferenceApi,
    InferenceEndpoint,
    InferenceInvocation,
    InferenceTarget,
)
from aigp.shared.contracts.interfaces import (
    BoundInterfaceContract,
    ContractCatalog,
    ErrorContract,
    IdempotencySemantics,
    InterfaceContract,
    InterfaceKind,
    compare_contracts,
)
from aigp.shared.contracts.schema import ImmutableSchema

__all__ = [
    "AgentAcceptedAsync",
    "AgentContextMetadata",
    "AgentContractCatalog",
    "AgentError",
    "AgentInputRequirement",
    "AgentInvocation",
    "AgentNeedsInput",
    "AgentSuccess",
    "AuditSink",
    "BoundAgentContract",
    "BoundInterfaceContract",
    "ComponentContract",
    "ContextContract",
    "ContextFindingCode",
    "ContextFirewall",
    "ContextLeakageError",
    "ContractCatalog",
    "ContractEnvelope",
    "ContractKind",
    "DeployableImageRequirement",
    "EVIDENCE_SCHEMA_VERSION",
    "ErrorContract",
    "EvidenceAttribute",
    "EvidenceEnvelope",
    "Guardrail",
    "GuardrailPlane",
    "IdempotencySemantics",
    "ImmutableSchema",
    "InferenceApi",
    "InferenceEndpoint",
    "InferenceInvocation",
    "InferenceTarget",
    "IntegrationStatus",
    "InterfaceContract",
    "InterfaceKind",
    "PromptBinding",
    "ReferenceFactory",
    "RuntimeHostKind",
    "RuntimeHostTarget",
    "RuntimeInvocation",
    "RuntimeResponse",
    "SafeReference",
    "SchemaVersion",
    "TelemetrySink",
    "compare_contracts",
    "require_compatible_version",
    "validate_agent_outcome",
]
