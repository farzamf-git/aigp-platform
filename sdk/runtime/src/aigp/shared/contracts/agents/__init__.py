"""Typed A2A messages, application bindings, and catalogs."""

from aigp.shared.contracts.agents.bindings import BoundAgentContract
from aigp.shared.contracts.agents.messages import AgentInvocation

__all__ = [
    "AgentInvocation",
    "BoundAgentContract",
]
