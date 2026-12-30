"""Gateway target definitions grouped by target kind.

Exports are resolved lazily so importing a low-level definition does not load
every target adapter or create cross-target initialization cycles.
"""

from __future__ import annotations

from importlib import import_module
from typing import Any

_EXPORTS = {
    "ApiGatewayTargetDefinition": "aigp.control_plane.gateway.targets.api.definition",
    "GatewayTargetDefinition": "aigp.control_plane.gateway.targets.common",
    "InferenceTargetDefinition": "aigp.control_plane.gateway.targets.inference.definition",
    "InvocationPolicy": "aigp.control_plane.gateway.targets.common",
    "McpTargetDefinition": "aigp.control_plane.gateway.targets.mcp.definition",
    "OAuthFlow": "aigp.control_plane.gateway.targets.credentials",
    "RuntimeTargetDefinition": "aigp.control_plane.gateway.targets.runtime.definition",
    "TargetAuthentication": "aigp.control_plane.gateway.targets.credentials",
    "TargetAuthorizationMode": "aigp.control_plane.gateway.integrations.agentcore_identity",
    "TargetCredentialPolicy": "aigp.control_plane.gateway.targets.credentials",
    "TargetIdentityPolicy": "aigp.control_plane.gateway.integrations.agentcore_identity",
    "TargetProtocol": "aigp.control_plane.gateway.targets.types",
    "ToolMetadata": "aigp.control_plane.gateway.targets.mcp.definition",
    "ToolScopePolicy": "aigp.control_plane.gateway.targets.mcp.definition",
    "ToolTagMatchMode": "aigp.control_plane.gateway.targets.mcp.definition",
    "invocation_envelope": "aigp.control_plane.gateway.targets.common",
}



def __getattr__(name: str) -> Any:
    """Resolve one public target symbol without eagerly loading all adapters."""

    try:
        module_name = _EXPORTS[name]
    except KeyError as exc:
        raise AttributeError(name) from exc
    value = getattr(import_module(module_name), name)
    globals()[name] = value
    return value
