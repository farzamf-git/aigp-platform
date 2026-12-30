"""Compatibility facade for instrumentation models.

New code should import from :mod:`aigp.shared.observability.instrumentation.models`.
"""

from aigp.shared.observability.instrumentation.models import (
    AttributePolicy,
    ContentCaptureMode,
    ContentCapturePolicy,
    ContentKind,
    CorrelationContext,
    EventDefinition,
    EventSeverity,
    InstrumentationConfig,
    MetricDefinition,
    MetricKind,
    OperationDefinition,
    OperationKind,
    SpanRole,
    TelemetryRecord,
    TelemetryRecordKind,
    TelemetryValue,
    content_size,
)

__all__ = [
    "AttributePolicy",
    "ContentCaptureMode",
    "ContentCapturePolicy",
    "ContentKind",
    "CorrelationContext",
    "EventDefinition",
    "EventSeverity",
    "InstrumentationConfig",
    "MetricDefinition",
    "MetricKind",
    "OperationDefinition",
    "OperationKind",
    "SpanRole",
    "TelemetryRecord",
    "TelemetryRecordKind",
    "TelemetryValue",
    "content_size",
]
