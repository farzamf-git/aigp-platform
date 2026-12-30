"""Optional adapters connecting cache mechanics to other AIGP capabilities."""

from aigp.execution.cache.integrations.adapters import scope_from_identity

__all__ = [
    "scope_from_identity",
]
