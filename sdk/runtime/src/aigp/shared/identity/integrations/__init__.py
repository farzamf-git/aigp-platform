"""Lazy compatibility exports for optional framework/provider integrations."""

from typing import Any


def __getattr__(name: str) -> Any:
    """Load optional adapters only when their historical export is requested."""
    if name in {"identity_from_agentcore_context", "outbound_agentcore_headers"}:
        from aigp.shared.identity.integrations import agentcore

        return getattr(agentcore, name)
    if name in {"identity_from_temporal_payload", "temporal_identity_payload"}:
        from aigp.shared.identity.integrations import temporal

        return getattr(temporal, name)
    if name in {"IdentityContextSourceAuthorizer", "IdentityContextScopeResolver"}:
        from aigp.shared.identity.integrations import context_sources

        return getattr(context_sources, name)
    raise AttributeError(name)
