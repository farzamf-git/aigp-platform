"""Provider routing, failover, and resilience for agentic LLM traffic.

Sits between a caller and the model providers, deciding *where* a request goes
and keeping it flowing when a provider degrades — composing AWS-native resilience
(cross-Region inference profiles, boto3 adaptive retry, CloudWatch) rather than
reinventing it, and adding the cross-provider policy layer AWS doesn't provide.

The routing planes are owned here (deliberately NOT Bedrock's native prompt
router):

- **Deterministic** (:class:`DeterministicRouter`): a first-match rule table over
  a request's structured attributes. Fast, predictable, offline. Its
  ``route_explained`` returns the operational selection separately from bounded
  content-free decision evidence; predicate failures fail closed.
- **Semantic** (:class:`SemanticRouter`): route by meaning via nearest-exemplar
  similarity over embeddings (host wires Bedrock Titan embeddings through an
  injected ``embed``). Tunable exemplars + threshold.
  :class:`PersistentSemanticRouter` is the governed variant backed by an injected
  vector store and a versioned :class:`ExemplarSet`, with off/shadow/serve modes.
- **Complexity** (:class:`ComplexityRouter`): route by difficulty. The primary
  :class:`ContentWeightedComplexityCalculator` blends an injected content
  analyzer's judgment of the prompt (weighted highest) with a deterministic
  feature score that acts as a non-lowerable safety floor; it degrades to
  feature-only when the analyzer is unavailable.

Two combinators compose the strategies: :class:`CompositeRouter` (first
non-``None`` wins) and :class:`IntersectingRouter` (planes must agree, else
abstain).

Resilience layer: :class:`RetryPolicy` (backoff + jitter over the Bedrock
retryable-error classification, above boto3's adaptive retry), per-target
:class:`CircuitBreaker`, :class:`DegradationPolicy` (typed fallback), and the
:class:`RoutingEngine` that composes routing + failover + retry + circuit-break +
degrade and captures **prompt-cache-hit telemetry** (``cacheReadInputTokens`` /
``cacheWriteInputTokens``) to CloudWatch via ``aigp.shared.observability``.

Hooks up to ``aigp.shared.contracts`` (types + ``PromptBinding``), ``aigp.shared.config``
(config/region/secrets), ``aigp.shared.observability`` (spans/events/metrics +
cache-hit), and ``aigp.shared.prompts`` (per-target prompt resolution). The actual
model invocation and embeddings are injected seams, so the engine is
transport-agnostic and never imports application code.
"""

from importlib import import_module

from aigp.control_plane.routing.errors import (
    NoRouteError,
    RoutePlanValidationError,
    SemanticRoutingUnavailable,
)
from aigp.control_plane.routing.execution.engine import (
    RoutingEngine,
    extract_cache_usage,
)
from aigp.control_plane.routing.governance.ports import RoutingGovernance
from aigp.control_plane.routing.integrations.observability import RoutingObservability
from aigp.control_plane.routing.plans.models import (
    CacheUsage,
    ComplexityAssessment,
    ComplexityContentSignal,
    ComplexityFeatureVector,
    ComplexityInput,
    ComplexityRouteDecision,
    ComplexitySource,
    ComplexityTier,
    DeterministicRouteDecision,
    ExemplarSet,
    RouteChain,
    RouteExemplarDefinition,
    RouteInvocationMode,
    RouteOutcome,
    RouteProvider,
    RouteRequest,
    RouteTarget,
    SemanticRouteDecision,
    SemanticRouteMatch,
    SemanticRoutingMode,
)
from aigp.control_plane.routing.resilience.circuit_breaker import (
    BreakerState,
    CircuitBreaker,
)
from aigp.control_plane.routing.resilience.degradation import DegradationPolicy
from aigp.control_plane.routing.resilience.fleet import (
    AvailabilityAction,
    BreakerSnapshot,
    TargetAvailabilityOverride,
)
from aigp.control_plane.routing.resilience.retry import RetryPolicy, is_retryable
from aigp.control_plane.routing.selection.complexity import (
    ComplexityPolicy,
    ContentWeightedComplexityCalculator,
    DeterministicComplexityCalculator,
    HybridComplexityCalculator,
    complexity_input_from_request,
)
from aigp.control_plane.routing.selection.routers import (
    ComplexityRouter,
    CompositeRouter,
    DeterministicRouter,
    DeterministicRouteSelection,
    IntersectingRouter,
    PersistentSemanticRouter,
    RouteExemplar,
    Rule,
    SemanticRouter,
)

_OPTIONAL_EXPORTS = {
    "gateway_inference_definition": "aigp.control_plane.routing.integrations.gateway.definitions",
    "model_target_manifest": "aigp.control_plane.routing.integrations.registry",
    "registry_records_for_target": "aigp.control_plane.routing.integrations.registry",
    "route_targets_from_config": "aigp.control_plane.routing.integrations.gateway.definitions",
    "split_versioned_ref": "aigp.control_plane.routing.integrations.gateway.definitions",
}


def __getattr__(name: str):
    """Load optional Gateway/Registry adapters only when requested."""

    module_name = _OPTIONAL_EXPORTS.get(name)
    if module_name is None:
        raise AttributeError(name)
    value = getattr(import_module(module_name), name)
    globals()[name] = value
    return value


__all__ = [
    "AvailabilityAction",
    "BreakerSnapshot",
    "BreakerState",
    "CacheUsage",
    "CircuitBreaker",
    "ComplexityAssessment",
    "ComplexityContentSignal",
    "ComplexityFeatureVector",
    "ComplexityInput",
    "ComplexityPolicy",
    "ComplexityRouteDecision",
    "ComplexityRouter",
    "ComplexitySource",
    "ComplexityTier",
    "CompositeRouter",
    "ContentWeightedComplexityCalculator",
    "DegradationPolicy",
    "DeterministicComplexityCalculator",
    "DeterministicRouteDecision",
    "DeterministicRouteSelection",
    "DeterministicRouter",
    "ExemplarSet",
    "HybridComplexityCalculator",
    "IntersectingRouter",
    "NoRouteError",
    "PersistentSemanticRouter",
    "RetryPolicy",
    "RouteChain",
    "RouteExemplar",
    "RouteExemplarDefinition",
    "RouteInvocationMode",
    "RouteOutcome",
    "RoutePlanValidationError",
    "RouteProvider",
    "RouteRequest",
    "RouteTarget",
    "RoutingEngine",
    "RoutingGovernance",
    "RoutingObservability",
    "Rule",
    "SemanticRouteDecision",
    "SemanticRouteMatch",
    "SemanticRouter",
    "SemanticRoutingMode",
    "SemanticRoutingUnavailable",
    "TargetAvailabilityOverride",
    "complexity_input_from_request",
    "extract_cache_usage",
    "gateway_inference_definition",
    "is_retryable",
    "model_target_manifest",
    "route_targets_from_config",
]
