"""Tactic protocol and immutable transformation result."""

from __future__ import annotations

from typing import Protocol, runtime_checkable

from aigp.shared.context.contracts.models import (
    ContextDestination,
    ContextFragment,
    ContextTacticSpec,
)
from aigp.shared.contracts import ImmutableSchema


class ContextTacticResult(ImmutableSchema):
    """Fragments plus content-free transformation counts."""

    fragments: tuple[ContextFragment, ...]
    dropped: int = 0
    transformed: int = 0


@runtime_checkable
class ContextTactic(Protocol):
    """Transform already-authorized fragments."""

    name: str
    deterministic: bool
    lossy: bool

    def apply(
        self,
        fragments: tuple[ContextFragment, ...],
        destination: ContextDestination,
        spec: ContextTacticSpec,
    ) -> ContextTacticResult:
        """Return transformed fragments and bounded counts."""

        ...


