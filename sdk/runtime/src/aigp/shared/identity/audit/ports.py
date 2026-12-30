"""Ports for durable Identity audit and bounded operational metrics."""

from typing import Protocol, runtime_checkable

from aigp.shared.identity.audit.models import AuditEvent


@runtime_checkable
class AuditSink(Protocol):
    def write(self, event: AuditEvent) -> None:
        """Durably write one unsampled audit event or raise."""


@runtime_checkable
class MetricSink(Protocol):
    def emit(
        self,
        name: str,
        value: int | float = 1,
        *,
        dimensions: dict[str, str] | None = None,
    ) -> None:
        """Emit a bounded-cardinality operational metric."""


