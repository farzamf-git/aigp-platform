"""Explicit compatibility adapters for the pre-refactor public API."""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass

from aigp.execution.durable.contracts.outcomes import ReuseKind


@dataclass(frozen=True, slots=True)
class SequenceTransitionProvider:
    """Legacy adapter only; new consumers inject Orchestration transitions."""

    steps: tuple[str, ...]

    def __init__(self, steps: Sequence[str]) -> None:
        object.__setattr__(self, "steps", tuple(steps))

    def next_step(
        self,
        execution_id: str,
        completed_steps: frozenset[str],
    ) -> str | None:
        del execution_id
        return next(
            (step for step in self.steps if step not in completed_steps),
            None,
        )


class PermitAllAuthorityGate:
    """Standalone/local authority adapter; production profiles reject it."""

    def before_start(self, execution_id: str) -> None:
        del execution_id

    def before_step(self, execution_id: str, step_id: str, attempt: int) -> None:
        del execution_id, step_id, attempt

    def before_reuse(
        self,
        execution_id: str,
        step_id: str,
        reuse_kind: ReuseKind,
    ) -> None:
        del execution_id, step_id, reuse_kind

    def before_completion(self, execution_id: str) -> None:
        del execution_id
