"""Content-free durable evidence envelopes."""

from __future__ import annotations

from typing import Any

from aigp.execution.durable.contracts.execution import DurableExecutionCommand
from aigp.execution.durable.integrations.protocols import DurableEvidenceSink
from aigp.shared.observability import CanonicalEvidence, JourneyContext


def emit_durable_event(
    sink: DurableEvidenceSink | None,
    event: str,
    command: DurableExecutionCommand,
    **attributes: Any,
) -> None:
    """Emit only opaque references, lifecycle facts, and numeric counters."""

    if sink is None:
        return
    try:
        sink(
            CanonicalEvidence(
                event=event,
                journey=JourneyContext(journey_id=command.journey_ref),
                attributes={
                    "durable.execution_ref": command.execution_id,
                    "durable.application_ref": command.application_ref,
                    "durable.tenant_ref": command.tenant_ref,
                    "durable.plan_version": command.plan_version,
                    **attributes,
                },
            )
        )
    except Exception:  # noqa: BLE001 - evidence must never alter lifecycle state
        return


