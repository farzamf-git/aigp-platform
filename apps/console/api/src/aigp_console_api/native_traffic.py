"""A native use case's Runtime traffic as Console consumer evidence (Observability and Dashboard health). The
Dashboard's per-day invocations, errors, latency and requests come from the daily rollup (cost_rollup), not this read.

A native use case (``state.use_cases``) has no onboarding binding and no consumer observation adapter, so its traffic
is its AgentCore Runtime's own spans: one ``AgentCore.Runtime.Invoke`` span per invocation in ``aws/spans`` (the
Transaction Search log group Check it's live's telemetry-seen row reads). The newest approval names the stack; the
stack's ``AgentRuntimeId`` output names the Runtime.

Windows are whole UTC hours that hold at least one invocation span: an hour without one is left out (a gap, never a
measured 0). A read fault or a missing stack, approval or Runtime id is ``unavailable`` with the reason, never zero
traffic. Health is one observation of the last hour's invocations; no invocation in the last hour is no health.
"""
from __future__ import annotations

import logging
import math
from collections.abc import Callable
from dataclasses import dataclass, replace
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from typing import Protocol

from aigp_console_api.enterprise_insights_contracts import (
    ConsumerHealthObservation,
    ConsumerOperationalEvidence,
    ConsumerOperationalMetric,
)

logger = logging.getLogger(__name__)
WINDOW = timedelta(hours=1)
LOOKBACK = timedelta(hours=24)
VALID_FOR = timedelta(minutes=5)  # the next refresh rereads the spans; within the contract's 1 hour read bound
CACHE_FOR = timedelta(seconds=30)  # the Dashboard and Observability poll every 30 to 60 s
SOURCE = "aws-spans:agentcore-runtime-invoke"
MAX_TRACES = 20


class RuntimeSpanReads(Protocol):
    """The AgentCore reads this module needs (providers/aws/native_agentcore.AgentCoreReads)."""

    def stack(self, stack_name: str) -> dict: ...  # DescribeStacks entry: Outputs
    def runtime_invocations(self, runtime_id: str, start: datetime, end: datetime) -> tuple[list[dict], bool]: ...


@dataclass(frozen=True, slots=True)
class NativeTraffic:
    """One read of a native use case's Runtime: the consumer evidence, or the reason it is unavailable."""
    evidence: ConsumerOperationalEvidence | None
    trace_refs: tuple[str, ...]
    reason: str | None = None
    stack: dict | None = None  # the approved stack's DescribeStacks entry (Parameters, Outputs), when read
    approval: object | None = None  # the newest NativeApproval, when there is one


def _span_time(span: dict, field: str) -> datetime:
    return datetime.fromtimestamp(int(span[field]) / 1e9, UTC)


def _p95(values: list[Decimal]) -> Decimal:
    ordered = sorted(values)
    return ordered[max(0, math.ceil(0.95 * len(ordered)) - 1)]


def _hour(at: datetime) -> datetime:
    return at.replace(minute=0, second=0, microsecond=0)


def traffic_evidence(spans: list[dict], truncated: bool, *, application_ref: str, environment: str, runtime_id: str,
                     now: datetime) -> NativeTraffic:
    """Hourly requests, errors (OTel status ERROR) and p95 latency, one health observation and the newest traces."""
    hours: dict[datetime, list[dict]] = {}
    for span in spans:
        start = _span_time(span, "startTimeUnixNano")
        hours.setdefault(_hour(start), []).append(span)
    coverage = "partial" if truncated else "complete"
    common = {"resource_ref": f"runtime:{runtime_id}", "application_ref": application_ref,
              "canonical_application_ref": application_ref, "environment": environment,
              "authority_scope_ref": application_ref, "observed_at": now, "expires_at": now + VALID_FOR,
              "source": SOURCE, "evidence_class": "provider-live", "billing_class": "application-usage",
              "status": "fresh"}
    metrics = []
    for hour, members in sorted(hours.items()):
        # The oldest hour starts before the read's lookback: only part of it was read.
        window = {"window_start": hour, "window_end": min(hour + WINDOW, now),
                  "coverage": "partial" if hour < now - LOOKBACK else coverage}
        if window["window_end"] <= hour:
            continue  # a span stamped after the read time: no closed window holds it
        errors = sum(1 for span in members if (span.get("status") or {}).get("code") == "ERROR")
        durations = [Decimal(int(span["durationNano"])) / Decimal(1_000_000) for span in members
                     if span.get("durationNano") is not None]
        stamp = hour.strftime("%Y%m%dT%H")
        metrics += [
            ConsumerOperationalMetric(measurement_ref=f"measurement:{runtime_id}:requests:{stamp}", metric="requests",
                                      value=Decimal(len(members)), unit="Count", statistic="Sum", **common, **window),
            ConsumerOperationalMetric(measurement_ref=f"measurement:{runtime_id}:errors:{stamp}", metric="errors",
                                      value=Decimal(errors), unit="Count", statistic="Sum", **common, **window)]
        if durations:
            metrics.append(ConsumerOperationalMetric(
                measurement_ref=f"measurement:{runtime_id}:duration:{stamp}", metric="duration",
                value=_p95(durations), unit="Milliseconds", statistic="p95", **common, **window))
    recent = [span for span in spans if _span_time(span, "startTimeUnixNano") >= now - WINDOW]
    health = ()
    if recent:
        failed = sum(1 for span in recent if (span.get("status") or {}).get("code") == "ERROR")
        state = "healthy" if not failed else "unhealthy" if failed == len(recent) else "degraded"
        health = (ConsumerHealthObservation(
            observation_ref=f"observation:{runtime_id}:{now.strftime('%Y%m%dT%H%M%S')}", reason_code=(
                f"agentcore.runtime.invoke.{failed}-of-{len(recent)}-failed-last-hour"),
            health=state, **common),)
    newest = sorted(spans, key=lambda span: int(span["startTimeUnixNano"]), reverse=True)
    traces = tuple(dict.fromkeys(f"trace:{span['traceId']}" for span in newest if span.get("traceId")))[:MAX_TRACES]
    return NativeTraffic(evidence=ConsumerOperationalEvidence(
        application_ref=application_ref, environment=environment, metrics=tuple(metrics), health=health,
        source=SOURCE, truncated=truncated), trace_refs=traces)


class NativeTrafficReader:
    """Reads a native use case's Runtime traffic for its application scope; None for a scope that is not native."""

    def __init__(self, state, reads: RuntimeSpanReads | None, clock: Callable[[], datetime] | None = None) -> None:
        self.state, self.reads = state, reads
        self._clock = clock or (lambda: datetime.now(UTC))
        self._cache: dict[tuple[str, str], tuple[datetime, NativeTraffic]] = {}

    def record(self, application_ref: str | None):
        """The native use case record whose application scope (or environment child scope) this is."""
        for item in self.state.use_cases.values():
            use_case = item.use_case
            if application_ref == use_case.application_ref or application_ref in {
                    use_case.environment_scope_ref(name) for name in item.environments}:
                return item
        return None

    def environment_ref(self, item, environment: str | None) -> str | None:
        """The requested environment scope if it is one of the record's, or the record's one environment scope."""
        scopes = {item.use_case.environment_scope_ref(name) for name in item.environments}
        if environment is not None:
            return environment if environment in scopes else None
        return item.use_case.environment_scope_ref(item.environments[0]) if len(item.environments) == 1 else None

    def read(self, application_ref: str, environment: str | None) -> NativeTraffic | None:
        """The traffic of the native use case owning ``application_ref``; None when the scope is not native."""
        item = self.record(application_ref)
        if item is None:
            return None
        environment = self.environment_ref(item, environment)
        if environment is None:
            return NativeTraffic(None, (), "Select one of this use case's environments to read its Runtime traffic.")
        now = self._clock()
        key = (item.use_case.application_ref, environment)
        cached = self._cache.get(key)
        if cached is not None and now - cached[0] < CACHE_FOR:
            return cached[1]
        result = self._read(item, environment, now)
        self._cache[key] = (now, result)
        return result

    def _read(self, item, environment: str, now: datetime) -> NativeTraffic:
        if self.reads is None:
            return NativeTraffic(None, (), "AgentCore reads are not configured for this Console.")
        ref = item.use_case.use_case_ref
        approvals = sorted((value for value in self.state.native_approvals.values() if value.use_case_ref == ref),
                           key=lambda value: value.version)
        if not approvals:
            return NativeTraffic(None, (), f"{ref} has no approved stack, so no Runtime is known.")
        approval, stack = approvals[-1], None
        stack_name = approval.stack_artifact.stack_name
        try:
            stack = self.reads.stack(stack_name)
            outputs = {value["OutputKey"]: value["OutputValue"] for value in stack.get("Outputs") or ()}
            runtime_id = outputs.get("AgentRuntimeId")
            if not runtime_id:
                return NativeTraffic(None, (), f"{stack_name} outputs no AgentRuntimeId.", stack, approval)
            spans, truncated = self.reads.runtime_invocations(runtime_id, now - LOOKBACK, now)
            return replace(traffic_evidence(spans, truncated, application_ref=item.use_case.application_ref,
                                            environment=environment, runtime_id=runtime_id, now=now),
                           stack=stack, approval=approval)
        except Exception as error:  # the AWS error verbatim; unknown traffic, never zero
            logger.warning("native traffic read failed for %s: %s", ref, error)
            return NativeTraffic(None, (), f"{type(error).__name__}: {error}"[:1024], stack, approval)


def native_operations(item, traffic: NativeTraffic, environment: str):
    """The approved stack as one fleet deployment, its Runtime and its model as dashboard instances.

    The deployment is registered by its approval; "running" needs a current health observation of the Runtime's own
    Invoke spans (traffic_evidence), else the runtime status stays unknown. The model is the stack's ``ModelId``
    parameter. Returns (None, ()) when no approval or stack was read."""
    from aigp_console_api.enterprise_contracts import FleetDeployment
    from aigp_console_api.operations_contracts import ResourceInstance

    approval, stack = traffic.approval, traffic.stack
    if approval is None or stack is None:
        return None, ()
    outputs = {value["OutputKey"]: value["OutputValue"] for value in stack.get("Outputs") or ()}
    parameters = {value["ParameterKey"]: value.get("ParameterValue") for value in stack.get("Parameters") or ()}
    use_case = item.use_case
    stack_name = approval.stack_artifact.stack_name
    runtime_id, runtime_arn = outputs.get("AgentRuntimeId"), outputs.get("RuntimeArn")
    health = traffic.evidence.health[0] if traffic.evidence is not None and traffic.evidence.health else None
    deployment_ref, release = f"stack:{stack_name}", f"v{approval.version}"
    runtime_refs = (f"runtime:{runtime_id}",) if runtime_id else ()
    deployment = FleetDeployment(
        deployment_ref=deployment_ref, review_ref=approval.audit_ref, candidate_ref=approval.settings_artifact_digest,
        release_id=release, system_ref=use_case.use_case_ref, application_ref=use_case.application_ref,
        environment=environment, target_ref=runtime_arn or deployment_ref, provider="aws", agent_refs=runtime_refs,
        source_revision=approval.stack_artifact.template_digest, system_digest=approval.settings_artifact_digest,
        control_profile_ref=approval.audit_ref, control_profile_digest=approval.settings_artifact_digest,
        deployed_by_ref=approval.approved_by_ref, verified_at=approval.approved_at, evidence_refs=(approval.audit_ref,),
        runtime_status="running" if health is not None else "unknown",
        telemetry_status="fresh" if health is not None else "unknown",
        lineage_refs=(approval.audit_ref, deployment_ref, *runtime_refs),
        health_status=health.health if health is not None else "unknown",
        health_observed_at=health.observed_at if health is not None else None,
        runtime_observed_at=health.observed_at if health is not None else None,
        runtime_expires_at=health.expires_at if health is not None else None,
        runtime_observation_ref=health.observation_ref if health is not None else None,
        runtime_source=SOURCE if health is not None else None, runtime_agent_refs=runtime_refs,
        runtime_location_ref=runtime_arn)
    instances = []
    model = parameters.get("ModelId")
    if model:
        instances.append(ResourceInstance(
            resource_ref=f"model:{model}", capability="inference", group_id="execution", label=model,
            application_ref=use_case.application_ref, environment=environment, instance_kind="configured-binding",
            status="configured", status_source="approved-stack-parameter:ModelId", version=release, provider="aws",
            deployment_ref=deployment_ref, system_ref=use_case.use_case_ref, model_refs=(f"model:{model}",),
            runtime_refs=runtime_refs, lineage_refs=(approval.audit_ref, deployment_ref)))
    return deployment, tuple(instances)


def native_asset_status(state, item, traffic: NativeTraffic | None) -> dict:
    """The native application asset's admission, deployment and infrastructure columns.

    Admission is "active" when the use case has a native approval. Deployment is the approved stack's
    CloudFormation StackStatus, and infrastructure is "ready" when that stack completed and outputs its
    AgentRuntimeId, else "not-ready". A column with no read evidence (no approval, stack not read) stays
    "unavailable"."""
    ref = item.use_case.use_case_ref
    approved = any(value.use_case_ref == ref for value in state.native_approvals.values())
    stack = traffic.stack if traffic is not None else None
    status = (stack or {}).get("StackStatus")
    outputs = {value["OutputKey"] for value in (stack or {}).get("Outputs") or ()}
    ready = bool(status) and status.endswith("_COMPLETE") and "ROLLBACK" not in status \
        and not status.startswith("DELETE") and "AgentRuntimeId" in outputs
    return {"admission_status": "active" if approved else "unavailable",
            "deployment_status": status.lower() if approved and status else "unavailable",
            "infrastructure_status": ("ready" if ready else "not-ready") if approved and stack is not None
            else "unavailable"}


def native_asset_rows(state, item, traffic: NativeTraffic | None, rows) -> tuple:
    """The catalogue rows with the native status filled in: the application row gets all three columns; the
    approved stack's deployment and model rows (``instance.deployment_ref`` is the stack) get its admission and
    infrastructure, and the model row, a binding of the approved stack, is "deployed" once admitted."""
    status = native_asset_status(state, item, traffic)
    approval = traffic.approval if traffic is not None else None
    stack_ref = f"stack:{approval.stack_artifact.stack_name}" if approval is not None else None
    columns = {"admission_status": status["admission_status"], "infrastructure_status": status["infrastructure_status"]}

    def filled(row):
        if row.asset_type == "application" and row.binding_ref == item.use_case.application_ref:
            return row.model_copy(update=status)
        if stack_ref is None or row.instance is None or row.instance.deployment_ref != stack_ref:
            return row
        deployed = {"deployment_status": "deployed"} \
            if row.asset_type == "model" and status["admission_status"] == "active" else {}
        return row.model_copy(update={**columns, **deployed})
    return tuple(filled(row) for row in rows)


def native_runtime_infrastructure(state, item, traffic: NativeTraffic | None, environment: str | None,
                                  now: datetime) -> tuple:
    """The approved stack's Runtime as one infrastructure observation, from the DescribeStacks entry already read
    (no extra AWS call). Empty when no approval, stack or environment is known."""
    from aigp_console_api.onboarding.observation_contracts import (
        MeasuredRuntimeMetric,
        RuntimeInfrastructureEvidence,
    )
    from aigp_console_api.onboarding_contracts import content_digest

    if traffic is None or traffic.stack is None or traffic.approval is None or environment is None:
        return ()
    approval, stack, application_ref = traffic.approval, traffic.stack, item.use_case.application_ref
    outputs = {value["OutputKey"]: value["OutputValue"] for value in stack.get("Outputs") or ()}
    runtime_id = outputs.get("AgentRuntimeId")
    binding_ref = f"runtime:{runtime_id}" if runtime_id else f"stack:{approval.stack_artifact.stack_name}"
    stack_status = str(stack.get("StackStatus") or "unknown").lower()
    infrastructure = native_asset_status(state, item, traffic)["infrastructure_status"]
    digest = content_digest({"binding_ref": binding_ref, "environment": environment, "stack_status": stack_status,
                             "settings_artifact_digest": approval.settings_artifact_digest, "observed_at": now})
    # The hourly span metrics this read already holds (traffic_evidence); an hour without a span is a gap: partial.
    names = {"requests": "invocations", "errors": "errors", "duration": "duration"}
    rows, start = traffic.evidence.metrics if traffic.evidence is not None else (), _hour(now) - LOOKBACK
    metrics = tuple(MeasuredRuntimeMetric(
        metric=names[kind], statistic="p95" if kind == "duration" else "Sum",
        unit="Milliseconds" if kind == "duration" else "Count", window_start=start, window_end=now, observed_at=now,
        values=tuple(float(row.value) for row in found), timestamps=tuple(row.window_start for row in found),
        period_seconds=3600, expected_periods=(now - start) // WINDOW, coverage="partial-provider-window",
        source=SOURCE) for kind in names if (found := [row for row in rows if row.metric == kind]))
    return (RuntimeInfrastructureEvidence(
        binding_ref=binding_ref, application_ref=application_ref, environment=environment, scope_ref=application_ref,
        provider="aws", observed_at=now, expires_at=now + VALID_FOR, infrastructure_status=infrastructure,
        configured_version=f"v{approval.version}", expected_configuration_digest=approval.settings_artifact_digest,
        observation_digest=digest, source="aws-cloudformation:describe-stacks", metrics=metrics,
        metric_status="partial" if metrics else "unavailable",
        reason_code=f"cloudformation.stack.{stack_status}"),)


__all__ = ["NativeTraffic", "NativeTrafficReader", "RuntimeSpanReads", "native_asset_rows", "native_asset_status",
           "native_operations", "native_runtime_infrastructure", "traffic_evidence"]
