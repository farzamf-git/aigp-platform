"""Ownership, compatibility, and configuration tests for Observability."""

from __future__ import annotations

from pathlib import Path

import pytest
from pydantic import ValidationError

from aigp.shared.observability import config
from aigp.shared.observability.aws import (
    AwsObservabilityTopologySpec as LegacyAwsTopology,
)
from aigp.shared.observability.config import (
    BaseAuditObservabilityConfig as LegacyAuditConfig,
)
from aigp.shared.observability.config import (
    BaseAwsObservabilityConfig as LegacyAwsConfig,
)
from aigp.shared.observability.config import (
    BaseJourneyObservabilityConfig as LegacyJourneyConfig,
)
from aigp.shared.observability.config import (
    BaseLogObservabilityConfig as LegacyLogConfig,
)
from aigp.shared.observability.config import (
    BaseMetricObservabilityConfig as LegacyMetricConfig,
)
from aigp.shared.observability.config import BaseObservabilityConfig as LegacyConfig
from aigp.shared.observability.config import (
    BaseTracingObservabilityConfig as LegacyTracingConfig,
)
from aigp.shared.observability.evidence.catalog import CanonicalEventName
from aigp.shared.observability.evidence.catalog import (
    CanonicalEventName as LegacyCanonicalEventName,
)
from aigp.shared.observability.instrumentation.models import OperationDefinition
from aigp.shared.observability.integrations.aws import (
    AwsObservabilityTopologySpec,
    lambda_adot_environment,
)
from aigp.shared.observability.integrations.opentelemetry.lifecycle import (
    TelemetryFlushError,
    flush_traces,
)
from aigp.shared.observability.models import (
    OperationDefinition as LegacyOperationDefinition,
)
from tests.import_scan import import_roots

SOURCE = (
    Path(__file__).resolve().parents[3]
    / "blueprints"
    / "shared"
    / "observability"
    / "src"
    / "aigp.shared.observability"
)

CONFIG_EXPORTS = {
    "BaseAuditObservabilityConfig",
    "BaseAwsObservabilityConfig",
    "BaseJourneyObservabilityConfig",
    "BaseLogObservabilityConfig",
    "BaseMetricObservabilityConfig",
    "BaseObservabilityConfig",
    "BaseTracingObservabilityConfig",
}


def test_owner_local_config_exports_are_exact_and_public() -> None:
    assert set(config.__all__) == CONFIG_EXPORTS


@pytest.mark.parametrize(
    ("owner", "legacy"),
    [
        (config.BaseJourneyObservabilityConfig, LegacyJourneyConfig),
        (config.BaseTracingObservabilityConfig, LegacyTracingConfig),
        (config.BaseLogObservabilityConfig, LegacyLogConfig),
        (config.BaseMetricObservabilityConfig, LegacyMetricConfig),
        (config.BaseAuditObservabilityConfig, LegacyAuditConfig),
        (config.BaseAwsObservabilityConfig, LegacyAwsConfig),
        (config.BaseObservabilityConfig, LegacyConfig),
    ],
)
def test_owner_local_config_preserves_legacy_defaults(owner: type, legacy: type) -> None:
    assert owner().model_dump() == legacy().model_dump()


def test_owner_local_config_preserves_validation() -> None:
    with pytest.raises(ValidationError, match="complete observability"):
        config.BaseObservabilityConfig(
            profile="complete",
            tracing={"head_sample_ratio": 0.5},
        )
    with pytest.raises(ValidationError, match="monitoring_account_id"):
        config.BaseAwsObservabilityConfig(oam_enabled=True)


def test_old_flat_modules_are_identity_preserving_facades() -> None:
    assert LegacyOperationDefinition is OperationDefinition
    assert LegacyCanonicalEventName is CanonicalEventName
    assert LegacyAwsTopology is AwsObservabilityTopologySpec


def test_aws_integration_is_declarative() -> None:
    forbidden = {"boto3", "botocore"}
    imports: set[str] = set()
    for path in (SOURCE / "integrations" / "aws").rglob("*.py"):
        imports |= import_roots(path)
    assert imports.isdisjoint(forbidden)


def test_lambda_adot_environment_is_trace_only_and_xray_compatible() -> None:
    environment = lambda_adot_environment("review-api")

    assert environment == {
        "AGENT_OBSERVABILITY_ENABLED": "true",
        "AGENTIC_TELEMETRY_FLUSH_REQUIRED": "true",
        "AGENTIC_TELEMETRY_FLUSH_TIMEOUT_MILLIS": "45000",
        "OTEL_EXPORTER_OTLP_ENDPOINT": "http://localhost:4318",
        "OTEL_EXPORTER_OTLP_PROTOCOL": "http/protobuf",
        "OTEL_EXPORTER_OTLP_TRACES_TIMEOUT": "45",
        "OTEL_LOGS_EXPORTER": "none",
        "OTEL_METRICS_EXPORTER": "none",
        "OTEL_PROPAGATORS": "xray,tracecontext,baggage",
        "OTEL_SERVICE_NAME": "review-api",
        "OTEL_TRACES_EXPORTER": "otlp",
    }


def test_lambda_adot_environment_validates_flush_timeout() -> None:
    with pytest.raises(ValueError, match="flush_timeout_seconds"):
        lambda_adot_environment("review-api", flush_timeout_seconds=0)


def test_explicit_trace_flush_uses_installed_provider(monkeypatch) -> None:
    calls: list[int] = []

    class Provider:
        def force_flush(self, *, timeout_millis: int) -> bool:
            calls.append(timeout_millis)
            return True

    monkeypatch.setattr("opentelemetry.trace.get_tracer_provider", lambda: Provider())

    assert flush_traces(timeout_millis=12_345, required=True)
    assert calls == [12_345]


def test_required_trace_flush_rejects_timeout(monkeypatch) -> None:
    class Provider:
        def force_flush(self, *, timeout_millis: int) -> bool:
            assert timeout_millis == 1
            return False

    monkeypatch.setattr("opentelemetry.trace.get_tracer_provider", lambda: Provider())

    with pytest.raises(TelemetryFlushError, match="delivery deadline"):
        flush_traces(timeout_millis=1, required=True)
