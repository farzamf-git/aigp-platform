"""AgentCore Gateway transport and target definitions for context sources."""

from __future__ import annotations

from collections.abc import Callable

from aigp.control_plane.gateway.integrations.agentcore_identity import (
    TargetAuthorizationMode,
    TargetIdentityPolicy,
)
from aigp.control_plane.gateway.targets.common import InvocationPolicy
from aigp.control_plane.gateway.targets.mcp.definition import (
    McpTargetDefinition,
    ToolMetadata,
    ToolScopePolicy,
)
from aigp.shared.context.sources.contracts import ContextSourceDefinition
from aigp.shared.identity import TOOL_INVOKE_ACTION, IdentityContext

type IdentityProvider = Callable[[], IdentityContext | None]
type CorrelationProvider = Callable[[], tuple[str | None, str | None]]


def context_source_target_definition(
    definition: ContextSourceDefinition,
    *,
    target_name: str,
    task_tags: tuple[str, ...] = ("context-acquisition",),
    capability_tags: tuple[str, ...] = ("read-only-reference",),
) -> McpTargetDefinition:
    """Build an exact, read-only target definition from one source contract."""

    if definition.tool_name is None:
        raise ValueError("Gateway MCP context sources require an exact tool_name")
    if definition.operational_access:
        capability_tags = tuple(dict.fromkeys((*capability_tags, "aws-operational-read")))
    return McpTargetDefinition(
        name=target_name,
        tool_names=(definition.tool_name,),
        tool_metadata=(
            ToolMetadata(
                name=definition.tool_name,
                task_tags=task_tags,
                capability_tags=capability_tags,
            ),
        ),
        tool_scope=ToolScopePolicy(warning_limit=5, hard_limit=10),
        identity=TargetIdentityPolicy(
            authorization_mode=(
                TargetAuthorizationMode.APPLICATION_PREFLIGHT_AND_AGENTCORE
            ),
            action=TOOL_INVOKE_ACTION,
            resource_type="ContextSource",
            require_identity=True,
            require_job_authority=True,
        ),
        invocation=InvocationPolicy(
            side_effecting=False,
            idempotent=True,
        ),
    )
