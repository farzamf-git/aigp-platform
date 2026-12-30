"""Stable public interface for the reusable Cache capability."""

from aigp.execution.cache.backends.dynamodb.backend import DynamoDBCacheBackend
from aigp.execution.cache.backends.local.exact import InMemoryCacheBackend
from aigp.execution.cache.backends.local.semantic import InMemorySemanticBackend
from aigp.execution.cache.backends.valkey.backend import (
    ValkeyConnectionSettings,
    ValkeySemanticCacheBackend,
)
from aigp.execution.cache.contracts.backends import (
    BackendRole,
    BackendRoleBinding,
    BackendRoleBindings,
)
from aigp.execution.cache.contracts.models import (
    CacheClass,
    CacheEntry,
    CacheEvidence,
    CacheOutcome,
    CachePolicy,
    CacheScope,
    CacheStatus,
)
from aigp.execution.cache.coordination.distributed import FillLease, FillLeaseStatus
from aigp.execution.cache.coordination.singleflight import (
    AsyncSingleFlight,
    SingleFlight,
)
from aigp.execution.cache.exact.async_adapter import AsyncExactCache
from aigp.execution.cache.exact.codecs import JsonCacheCodec
from aigp.execution.cache.exact.service import ExactCache
from aigp.execution.cache.integrations import scope_from_identity
from aigp.execution.cache.integrations.adapters import (
    AgenticObservabilityHook,
    ContractValidationHook,
    reference_digest,
    scope_from_identity_evidence,
    validation_chain,
)
from aigp.execution.cache.integrations.context import CacheIntegration
from aigp.execution.cache.keying.factory import (
    CacheKeyFactory,
    canonical_bytes,
    stable_content_digest,
)
from aigp.execution.cache.opensearch import OpenSearchServerlessSemanticBackend
from aigp.execution.cache.profiles.production import ProductionCacheProfile
from aigp.execution.cache.prompt.planning import (
    PromptCachePlanner,
    PromptCacheProvider,
    PromptCacheTTL,
    PromptSegment,
    PromptSegmentKind,
)
from aigp.execution.cache.semantic import SemanticCache
from aigp.execution.cache.semantic.async_adapter import AsyncSemanticCache
from aigp.execution.cache.semantic.embeddings import (
    BedrockTitanEmbeddingProvider,
    CachedEmbeddingProvider,
)
from aigp.execution.cache.semantic.service import (
    SemanticCacheMode,
    SemanticCandidate,
    SemanticQuery,
    decide_semantic_match,
)
from aigp.execution.cache.tools.decorator import (
    ToolCacheDecorator,
    ToolInvocation,
    ToolResult,
)

__all__ = [
    "AgenticObservabilityHook",
    "AsyncExactCache",
    "AsyncSemanticCache",
    "AsyncSingleFlight",
    "BackendRole",
    "BackendRoleBinding",
    "BackendRoleBindings",
    "BedrockTitanEmbeddingProvider",
    "CacheClass",
    "CacheEntry",
    "CacheEvidence",
    "CacheIntegration",
    "CacheKeyFactory",
    "CacheOutcome",
    "CachePolicy",
    "CacheScope",
    "CacheStatus",
    "CachedEmbeddingProvider",
    "ContractValidationHook",
    "DynamoDBCacheBackend",
    "ExactCache",
    "FillLease",
    "FillLeaseStatus",
    "InMemoryCacheBackend",
    "InMemorySemanticBackend",
    "JsonCacheCodec",
    "OpenSearchServerlessSemanticBackend",
    "ProductionCacheProfile",
    "PromptCachePlanner",
    "PromptCacheProvider",
    "PromptCacheTTL",
    "PromptSegment",
    "PromptSegmentKind",
    "SemanticCache",
    "SemanticCacheMode",
    "SemanticCandidate",
    "SemanticQuery",
    "SingleFlight",
    "ToolCacheDecorator",
    "ToolInvocation",
    "ToolResult",
    "ValkeyConnectionSettings",
    "ValkeySemanticCacheBackend",
    "canonical_bytes",
    "decide_semantic_match",
    "reference_digest",
    "scope_from_identity",
    "scope_from_identity_evidence",
    "stable_content_digest",
    "validation_chain",
]
