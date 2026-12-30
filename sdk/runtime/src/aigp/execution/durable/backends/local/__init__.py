"""Dependency-free local Durable backend."""

from aigp.execution.durable.persistence.local import InMemoryDurableStore

LocalDurableBackend = InMemoryDurableStore

