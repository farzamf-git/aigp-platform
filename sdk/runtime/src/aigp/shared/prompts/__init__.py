"""Ownership-first Prompt capability for reusable agentic applications.

The package keeps a concise compatibility API while canonical implementations
live under explicit ownership folders: artifacts, composition, resolution,
governance, lifecycle, stores, evidence, and integrations.
"""

from aigp.shared.prompts.artifacts import PromptArtifact, PromptSection
from aigp.shared.prompts.composition.composer import compose
from aigp.shared.prompts.composition.runtime import compile_runtime_prompt
from aigp.shared.prompts.config import BasePromptGovernanceConfig, PromptConfig
from aigp.shared.prompts.evidence.telemetry import PromptLifecycleEvidence
from aigp.shared.prompts.governance import PromptPolicy
from aigp.shared.prompts.governance.analyzer import analyze_prompt, estimate_tokens
from aigp.shared.prompts.governance.enforcement import PromptPolicyViolation
from aigp.shared.prompts.integrations.agentcore.config_bundles import (
    AgentCoreConfigBundleProvider,
)
from aigp.shared.prompts.integrations.aws import S3PromptStore
from aigp.shared.prompts.integrations.caching import MemoryPromptArtifactCache
from aigp.shared.prompts.integrations.evaluation import PromptEvaluationGate
from aigp.shared.prompts.lifecycle.activation import PromptActivationStore
from aigp.shared.prompts.lifecycle.publication import PromptPublisher
from aigp.shared.prompts.lifecycle.versions import (
    PromptVersionRecord,
    PromptVersionState,
)
from aigp.shared.prompts.references import PromptReferenceCatalog, PromptReferenceSpec
from aigp.shared.prompts.resolution import PromptResolver
from aigp.shared.prompts.stores.filesystem import LocalPromptStore
from aigp.shared.prompts.stores.memory import MemoryPromptStore
from aigp.shared.prompts.stores.protocol import PromptStoreError

__all__ = [
    "AgentCoreConfigBundleProvider",
    "BasePromptGovernanceConfig",
    "LocalPromptStore",
    "MemoryPromptArtifactCache",
    "MemoryPromptStore",
    "PromptActivationStore",
    "PromptArtifact",
    "PromptConfig",
    "PromptEvaluationGate",
    "PromptLifecycleEvidence",
    "PromptPolicy",
    "PromptPolicyViolation",
    "PromptPublisher",
    "PromptReferenceCatalog",
    "PromptReferenceSpec",
    "PromptResolver",
    "PromptSection",
    "PromptStoreError",
    "PromptVersionRecord",
    "PromptVersionState",
    "S3PromptStore",
    "analyze_prompt",
    "compile_runtime_prompt",
    "compose",
    "estimate_tokens",
]
