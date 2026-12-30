"""The automatic-pause trigger Lambda (roadmap 3.I, P6 T14): read violations and cost, write the Cedar forbid.

An EventBridge schedule invokes ``handler``. For every approved use case it reads the native policy denials of its
Gateway target in ``AWS/Bedrock-AgentCore`` (CloudWatch ``ListMetrics`` + ``GetMetricData``) and this month's and today's estimated cost from the cost rollup's v2 rows in the Console state
(``cost_rows.StateCostRows``), then ``AutomaticPauses.evaluate`` decides and pauses. It never resumes. A failed
read is UNKNOWN (None), never zero. The function is named ``<console stack>-automatic-pause`` and reads the Console
API's hosted settings (``<console stack>-api``); 3.M owns its CloudFormation resource and role.
"""

from __future__ import annotations

import json
import logging
import os
from datetime import UTC, datetime

from fastapi import HTTPException

from aigp_console_api.providers.aws.live_reads import _client
from aigp_console_api.providers.aws.native_agentcore import target_metric_sums

LOGGER = logging.getLogger(__name__)
# Native policy decisions (AWS/Bedrock-AgentCore, observability-policy-metrics.html): a use case's violations are the
# DenyDecisions and NoDeterminingPolicies of its Gateway target's tools (native_agentcore.target_metric_sums).
VIOLATION_METRICS = ("DenyDecisions", "NoDeterminingPolicies")
TRIGGER_SUFFIX = "-automatic-pause"


class CloudWatchViolations:
    """The policy denials of one use case's Gateway target in a window; None when CloudWatch does not answer fully.
    ``target_name(application_ref)`` names the target (None: unknown)."""

    def __init__(self, *, target_name, client=None, region=None):
        self._target, self._client, self._region = target_name, client, region

    def __call__(self, application_ref: str, start: datetime, end: datetime) -> int | None:
        try:
            target = self._target(application_ref)
            if not target:
                return None
            sums = target_metric_sums(_client("cloudwatch", self._client, self._region), VIOLATION_METRICS, target,
                                      start, end)
        except Exception as error:  # the AWS error verbatim; the count is unknown
            LOGGER.warning("policy denials read failed: %s", error)
            return None
        return sum(sums.values())


def run(pauses, state, *, violations, cost, day_cost=None) -> list:
    """Evaluate every approved use case once; a fault on one use case is reported and never stops the others."""
    from aigp_console_api.automatic_pause import Outcome

    outcomes = []
    for record in sorted(state.use_cases.values(), key=lambda item: item.use_case.use_case_ref):
        if record.status != "approved":
            continue
        ref = record.use_case.use_case_ref
        try:
            outcomes.append(pauses.evaluate(ref, record.use_case.application_ref, violations=violations, cost=cost,
                                            day_cost=day_cost))
        except HTTPException as error:
            outcomes.append(Outcome(ref, "failed", detail=json.dumps(error.detail, default=str)))
        except Exception as error:
            LOGGER.exception("automatic pause failed for %s", ref)
            outcomes.append(Outcome(ref, "failed", detail=f"{type(error).__name__}: {error}"))
    return outcomes


def handler(event, context):
    """EventBridge schedule entry point: the same state, overrides writer and pause forbids as the Console API."""
    from aigp_console_api.automatic_pause import AutomaticPauses
    from aigp_console_api.executor_routes import OverridesWriter, overrides_publisher
    from aigp_console_api.hosted_settings import API_SUFFIX, apply_hosted_settings
    from aigp_console_api.policy_routes import (
        pause_forbids_from_environment,
        policy_service_from_environment,
    )
    from aigp_console_api.services import ExecuteService
    from aigp_console_api.state import state_from_environment

    function = os.environ.get("AWS_LAMBDA_FUNCTION_NAME", "")
    if not function.endswith(TRIGGER_SUFFIX) or not os.environ.get("AIGP_CONSOLE_STATE_TABLE"):
        raise RuntimeError(f"The automatic-pause trigger runs as <console stack>{TRIGGER_SUFFIX} with the Console state")
    apply_hosted_settings(function_name=function.removesuffix(TRIGGER_SUFFIX) + API_SUFFIX)
    state = state_from_environment()
    overrides = OverridesWriter(state, ExecuteService(state), overrides_publisher())
    forbids = pause_forbids_from_environment(policy_service_from_environment(state))
    from aigp_console_api.native_wiring import native_execute_from_environment

    native = native_execute_from_environment(state, os.environ)
    if native is None:
        raise RuntimeError("The automatic-pause trigger needs AIGP_HUB_GATEWAY_ID and AIGP_POLICY_ENGINE")
    pauses = AutomaticPauses(state, overrides, forbids, native=native,
                             hub_scope_ref=os.environ.get("AIGP_GUARDRAILS", "").strip() or None)
    region = os.environ.get("AWS_REGION")
    violations = CloudWatchViolations(region=region, target_name=lambda ref: getattr(native.binding(ref), "target_name", None))
    from aigp_console_api.cost_rows import StateCostRows

    cost = StateCostRows(state)
    outcomes = run(pauses, state, violations=violations, cost=cost, day_cost=cost.today)
    report = {"observed_at": datetime.now(UTC).isoformat(), "outcomes": [item.as_json() for item in outcomes]}
    LOGGER.info("automatic pause run: %s", json.dumps(report))
    failed = [item.use_case_ref for item in outcomes if item.status == "failed"]
    if failed:  # the Lambda Errors metric shows the fault; the next run retries (the pause path is idempotent)
        raise RuntimeError(f"automatic pause failed for {failed}: {json.dumps(report)}")
    return report


__all__ = ["CloudWatchViolations", "handler", "run"]
