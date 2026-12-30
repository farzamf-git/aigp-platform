"""Reusable, contract-backed AgentCore Gateway client and target definitions."""

from aigp.control_plane.gateway.client import AgenticGatewayClient
from aigp.control_plane.gateway.errors import (
    GatewayAuthorizationError,
    GatewayContractError,
    GatewayError,
    GatewayPolicySessionInvalidatedError,
    GatewayProtocolError,
    GatewayTargetError,
    GatewayThrottledError,
    InferenceError,
)
from aigp.control_plane.gateway.mcp import (
    call_tool_sigv4,
    list_tools_sigv4,
    resolve_advertised_tool_name,
)
from aigp.control_plane.gateway.targets import (
    ApiGatewayTargetDefinition,
    InferenceTargetDefinition,
    InvocationPolicy,
    McpTargetDefinition,
    OAuthFlow,
    RuntimeTargetDefinition,
    TargetAuthentication,
    TargetAuthorizationMode,
    TargetCredentialPolicy,
    TargetIdentityPolicy,
    TargetProtocol,
    ToolMetadata,
    ToolScopePolicy,
    ToolTagMatchMode,
)
from aigp.control_plane.gateway.targets.inference.client import converse_via_gateway
from aigp.control_plane.gateway.targets.mcp.scoping import (
    ToolScopeLimitError,
    ToolScopeWarning,
    select_task_scoped_tools,
)
from aigp.control_plane.gateway.targets.runtime.client import invoke_runtime_via_gateway
from aigp.control_plane.gateway.transport import HttpTransport

__all__ = [
    "AgenticGatewayClient",
    "ApiGatewayTargetDefinition",
    "GatewayAuthorizationError",
    "GatewayContractError",
    "GatewayError",
    "GatewayPolicySessionInvalidatedError",
    "GatewayProtocolError",
    "GatewayTargetError",
    "GatewayThrottledError",
    "HttpTransport",
    "InferenceError",
    "InferenceTargetDefinition",
    "InvocationPolicy",
    "McpTargetDefinition",
    "OAuthFlow",
    "RuntimeTargetDefinition",
    "TargetAuthentication",
    "TargetAuthorizationMode",
    "TargetCredentialPolicy",
    "TargetIdentityPolicy",
    "TargetProtocol",
    "ToolMetadata",
    "ToolScopeLimitError",
    "ToolScopePolicy",
    "ToolScopeWarning",
    "ToolTagMatchMode",
    "call_tool_sigv4",
    "converse_via_gateway",
    "invoke_runtime_via_gateway",
    "list_tools_sigv4",
    "resolve_advertised_tool_name",
    "select_task_scoped_tools",
]
