"""Dependency-light local adoption profile."""

from __future__ import annotations

from dataclasses import dataclass

from aigp.execution.durable.integrations.protocols import (
    AuthorityGate,
    TransitionProvider,
)
from aigp.execution.durable.replay.compatibility import PermitAllAuthorityGate


@dataclass(frozen=True, slots=True)
class StandaloneProfile:
    """Local profile that still requires Orchestration to select transitions."""

    transitions: TransitionProvider
    authority: AuthorityGate = PermitAllAuthorityGate()


