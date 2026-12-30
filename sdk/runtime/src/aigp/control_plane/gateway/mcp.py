"""Compatibility imports for the MCP target module."""

from aigp.control_plane.gateway.targets.mcp.client import (
    _BAGGAGE_HEADER,
    _MCP_PROTOCOL_VERSION,
    _SESSION_HEADER,
    MCP_PROTOCOL_VERSION,
    MCP_SESSION_HEADER,
    TRACE_BAGGAGE_HEADER,
    _correlation_headers,
    _parse_mcp_response,
    _unwrap_result,
    call_tool_sigv4,
    list_tools_sigv4,
    mcp_correlation_headers,
    mcp_endpoint_url,
    parse_mcp_response,
    resolve_advertised_tool_name,
    unwrap_mcp_result,
)
from aigp.control_plane.gateway.transport.wire import correlation_headers

__all__ = [
    "call_tool_sigv4",
    "correlation_headers",
    "list_tools_sigv4",
    "MCP_PROTOCOL_VERSION",
    "MCP_SESSION_HEADER",
    "mcp_correlation_headers",
    "mcp_endpoint_url",
    "parse_mcp_response",
    "resolve_advertised_tool_name",
    "TRACE_BAGGAGE_HEADER",
    "unwrap_mcp_result",
    "_parse_mcp_response",
    "_unwrap_result",
    "_correlation_headers",
    "_MCP_PROTOCOL_VERSION",
    "_SESSION_HEADER",
    "_BAGGAGE_HEADER",
]
