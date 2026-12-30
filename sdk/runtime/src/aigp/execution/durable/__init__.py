"""Reusable durable lifecycle, coordination, replay, and backend mechanisms.

Orchestration owns business graph/order. Durable consumes a ``TransitionProvider``
and owns stable execution identity, attempts, claims/leases/fencing, checkpoints,
wait/resume/cancel/compensation, replay compatibility, and backend adapters.

``DurableEngine`` and ``aigp.execution.durable.temporal`` remain compatibility surfaces.
New consumers should compose ``DurableCoordinator`` with a backend, authority
gate, Orchestration transition provider, and evidence sink.
"""

from aigp.execution.durable.config import BaseDurableConfig, BaseTemporalConfig
from aigp.execution.durable.contracts.callback import (
    CancelCommand,
    CompensationCommand,
    SuspendCommand,
)
from aigp.execution.durable.contracts.checkpoint import StepCheckpoint
from aigp.execution.durable.contracts.continuation import ExternalWait, ResumeCommand
from aigp.execution.durable.contracts.execution import DurableExecutionCommand
from aigp.execution.durable.contracts.outcomes import ReuseKind, StepOutcome
from aigp.execution.durable.engine import DurableEngine
from aigp.execution.durable.errors import (
    ClaimConflictError,
    DeadLetteredError,
    IdempotencyConflictError,
    InvalidLifecycleTransitionError,
    ProductionProfileError,
    StaleFencingTokenError,
)
from aigp.execution.durable.integrations.image import TEMPORAL_WORKER_IMAGE
from aigp.execution.durable.integrations.protocols import (
    CheckpointStore,
    ReuseDecision,
    StepRunner,
)
from aigp.execution.durable.integrations.review import ReviewResumeAdapter
from aigp.execution.durable.lifecycle.coordinator import DurableCoordinator
from aigp.execution.durable.persistence.local import InMemoryDurableStore
from aigp.execution.durable.profiles.production import validate_production_config

__all__ = [
    "BaseDurableConfig",
    "BaseTemporalConfig",
    "CancelCommand",
    "CheckpointStore",
    "ClaimConflictError",
    "CompensationCommand",
    "DeadLetteredError",
    "DurableCoordinator",
    "DurableEngine",
    "DurableExecutionCommand",
    "ExternalWait",
    "IdempotencyConflictError",
    "InMemoryDurableStore",
    "InvalidLifecycleTransitionError",
    "ProductionProfileError",
    "ResumeCommand",
    "ReuseDecision",
    "ReuseKind",
    "ReviewResumeAdapter",
    "StaleFencingTokenError",
    "StepCheckpoint",
    "StepOutcome",
    "StepRunner",
    "SuspendCommand",
    "TEMPORAL_WORKER_IMAGE",
    "validate_production_config",
]
