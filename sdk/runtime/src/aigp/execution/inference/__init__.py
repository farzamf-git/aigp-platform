"""Invoke one already-selected model endpoint/API/model target.

Inference owns provider capabilities, request normalization, provider adapters,
single-target dispatch, usage normalization, and invocation telemetry. It does
not select targets, retry across targets, authorize callers, or implement
Gateway transport. Those concerns remain in routing, identity/policies, and
gateway integrations respectively.
"""

from aigp.execution.inference.capabilities.normalization import normalize_request
from aigp.execution.inference.clients import bedrock_runtime_client
from aigp.execution.inference.config import BaseInferenceConfig
from aigp.execution.inference.converse import (
    GatewayInferenceError,
    GuardrailIntervention,
    cache_token_usage_of,
    route_converse,
    token_usage_of,
)
from aigp.execution.inference.evidence import InferenceEvidence
from aigp.execution.inference.invocation.dispatcher import InferenceDispatcher
from aigp.execution.inference.invocation.selected import invoke_selected_converse
from aigp.execution.inference.providers.bedrock_mantle.client import BedrockMantleInvoker
from aigp.execution.inference.providers.bedrock_runtime.invoke_model import (
    BedrockInvokeModelInvoker,
    BedrockInvokeModelStreamInvoker,
)
from aigp.shared.contracts import InferenceEndpoint, InferenceInvocation, InferenceTarget
from aigp.shared.contracts.inference.models import InferenceResponse

__all__ = [
    "BaseInferenceConfig",
    "BedrockInvokeModelInvoker",
    "BedrockInvokeModelStreamInvoker",
    "BedrockMantleInvoker",
    "GatewayInferenceError",
    "GuardrailIntervention",
    "InferenceDispatcher",
    "InferenceEndpoint",
    "InferenceEvidence",
    "InferenceInvocation",
    "InferenceResponse",
    "InferenceTarget",
    "bedrock_runtime_client",
    "cache_token_usage_of",
    "invoke_selected_converse",
    "normalize_request",
    "route_converse",
    "token_usage_of",
]
