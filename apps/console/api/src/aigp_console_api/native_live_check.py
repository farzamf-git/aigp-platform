"""Native Check it's live (lane P7): live AWS state against the two approved artifacts. Unknown counts as fail.

Rows (``NativeLiveCheckKind``): the stack's ``aigp:approved-digest`` tag equals the approved template digest; GetGateway
has an authorizer, the engine attached in ENFORCE and a REQUEST interceptor; every approved Cedar and guardrail policy is ACTIVE and
byte-equal (SHA-256 of the statement); every approved rate limit is live with equal entries; the use case's target is
READY; GetAgentRuntimeEndpoint serves the version the approved stack outputs; plus the hub Security, cost tag,
telemetry and registry rows that ``live_onboarding`` already reads; plus the use case's monthly budget and log
retention in effect from its control sets (``control_rows``). Every read is a port (``NativeReads``); any read
fault is UNKNOWN with the AWS error verbatim.
"""
from __future__ import annotations

import hashlib
import json
from collections.abc import Callable
from datetime import datetime
from decimal import Decimal
from typing import Protocol

from aigp_console_api import gateway_binding
from aigp_console_api.native_contracts import (
    NativeApproval,
    NativeLiveCheckKind,
    NativeLiveCheckResult,
    NativeLiveCheckRow,
    SettingsChangeArtifact,
)
from aigp_console_api.onboarding_contracts import LiveCheckKind, LiveCheckOutcome

PASS, FAIL, UNKNOWN = LiveCheckOutcome.PASS, LiveCheckOutcome.FAIL, LiveCheckOutcome.UNKNOWN
K = NativeLiveCheckKind
DIGEST_TAG = "aigp:approved-digest"


def statement_digest(statement: str) -> str:
    return "sha256:" + hashlib.sha256(statement.encode()).hexdigest()


class NativeReads(Protocol):
    """AgentCore and CloudFormation reads (providers/aws/native_agentcore.AgentCoreReads)."""

    def stack(self, stack_name: str) -> dict: ...  # DescribeStacks entry: Tags, Outputs
    def gateway(self) -> dict: ...  # GetGateway
    def policies(self) -> dict[str, dict]: ...  # name -> {status, enforcementMode, statement}
    def rate_limits(self) -> dict[str, dict]: ...  # name -> {dimension_keys: [...], entries: [RateLimitEntry dicts]}
    def targets(self) -> dict[str, dict]: ...  # name -> {status, statusReasons}
    def runtime_live_version(self, runtime_id: str) -> str: ...  # GetAgentRuntimeEndpoint DEFAULT liveVersion
    def telemetry(self, stack_name: str, runtime_id: str, since: datetime) -> tuple[int, int]: ...  # (logs, spans)
    def registry_record(self, stack_name: str) -> dict | None: ...  # the stack's AWS::AgentRegistry::RegistryRecord


def _row(kind, outcome, detail, now, expected=False) -> NativeLiveCheckRow:
    return NativeLiveCheckRow(kind=kind, outcome=outcome, detail=(detail or "no detail")[:4096], observed_at=now,
                              expected=expected)


def _guard(kind, now, read: Callable[[], tuple]) -> NativeLiveCheckRow:
    """``read`` gives (outcome, detail) or (outcome, detail, expected)."""
    try:
        outcome, detail, *expected = read()
        return _row(kind, outcome, detail, now, bool(expected and expected[0]))
    except Exception as error:  # evidence missing is never a pass
        return _row(kind, UNKNOWN, f"{type(error).__name__}: {error}", now)


def native_rows(approval: NativeApproval, settings: SettingsChangeArtifact, reads: NativeReads,
                now: datetime) -> list[NativeLiveCheckRow]:
    """The eight native rows (registry from the stack's own record, telemetry from the Runtime's logs and spans);
    hub Security and cost come from ``reused_rows``."""
    stack_name = approval.stack_artifact.stack_name
    from aigp_console_api.settings_extension import bound_artifact

    # The policies as the applier wrote them: names on the read engine, resource the active Gateway (a swap).
    settings = bound_artifact(settings, engine_id=getattr(reads, "policy_engine_id", "") or "",
                              gateway_arn=gateway_binding.value(None, "AIGP_GATEWAY_ARN"))

    def digest():
        tags = {item["Key"]: item["Value"] for item in reads.stack(stack_name).get("Tags") or ()}
        live = tags.get(DIGEST_TAG)
        if live is None:
            return UNKNOWN, f"{stack_name} has no {DIGEST_TAG} tag"
        wanted = approval.stack_artifact.template_digest
        return (PASS, f"{stack_name} carries {wanted}") if live == wanted else (
            FAIL, f"{stack_name} carries {live}, approved {wanted}")

    def gateway():
        live = reads.gateway()
        engine = live.get("policyEngineConfiguration") or {}
        # The size interceptor enforces the size caps and the model request limits Cedar cannot measure.
        request = any("REQUEST" in (item.get("interceptionPoints") or ())
                      and ((item.get("interceptor") or {}).get("lambda") or {}).get("arn")
                      for item in live.get("interceptorConfigurations") or ())
        problems = [text for ok, text in ((live.get("authorizerType") == "CUSTOM_JWT", "no CUSTOM_JWT authorizer"),
                                          (bool(engine.get("arn")), "no policy engine attached"),
                                          (engine.get("mode") == "ENFORCE", f"engine mode is {engine.get('mode')}"),
                                          (bool(request), "no REQUEST interceptor attached"))
                    if not ok]
        return (FAIL, "; ".join(problems)) if problems else (
            PASS, "CUSTOM_JWT authorizer, engine in ENFORCE, REQUEST interceptor attached")

    def policies():
        live, problems = reads.policies(), []
        for spec in (*settings.cedar_policies, *settings.guardrail_rules):
            found = live.get(spec.name)
            if found is None:
                problems.append(f"{spec.name} is not on the engine")
            elif found.get("status") != "ACTIVE":
                problems.append(f"{spec.name} is {found.get('status')}")
            elif statement_digest(found.get("statement") or "") != statement_digest(spec.definition):
                problems.append(f"{spec.name} differs from the approved text")
            elif found.get("enforcementMode", "ACTIVE") != spec.enforcement_mode.value:
                problems.append(f"{spec.name} enforcementMode is {found.get('enforcementMode')}")
        count = len(settings.cedar_policies) + len(settings.guardrail_rules)
        return (FAIL, "; ".join(problems)) if problems else (PASS, f"{count} policies ACTIVE and byte-equal")

    def rate_limits():
        live, problems = reads.rate_limits(), []
        for spec in settings.rate_limits:
            # The settings run merges a use case's entries into the Gateway limit with the same dimension keys
            # (one limit per key set), so the approved entries must be live in that limit, beside other clients'.
            found = live.get(spec.name) or next((item for item in live.values()
                                                 if list(item["dimension_keys"]) == list(spec.dimension_keys)), None)
            wanted = [item.model_dump(mode="json") for item in spec.entries]
            if found is None:
                problems.append(f"rate limit {spec.name} is not on the Gateway")
            elif any(entry not in found["entries"] for entry in wanted):
                problems.append(f"rate limit {spec.name}: the approved entries are not all live")
        return (FAIL, "; ".join(problems)) if problems else (PASS, f"{len(settings.rate_limits)} rate limits equal")

    def target():
        name = settings.gateway_target.name
        found = reads.targets().get(name)
        if found is None:
            return FAIL, f"target {name} is not on the Gateway"
        status = found.get("status")
        return (PASS, f"target {name} READY") if status == "READY" else (
            FAIL, f"target {name} is {status}: {'; '.join(found.get('statusReasons') or ())}")

    def runtime():
        outputs = {item["OutputKey"]: item["OutputValue"] for item in reads.stack(stack_name).get("Outputs") or ()}
        runtime_id, version = outputs.get("AgentRuntimeId"), outputs.get("AgentRuntimeVersion")
        if not runtime_id or not version:
            return UNKNOWN, f"{stack_name} outputs no AgentRuntimeId and AgentRuntimeVersion"
        live = reads.runtime_live_version(runtime_id)
        return (PASS, f"{runtime_id} DEFAULT serves v{version}") if str(live) == str(version) else (
            FAIL, f"{runtime_id} DEFAULT serves v{live}, approved v{version}")

    def telemetry():
        # The Runtime's own evidence since the approval: its delivered application logs (the stack's log groups) and
        # its spans (Transaction Search, aws/spans). Neither yet is UNKNOWN, never a pass.
        outputs = {item["OutputKey"]: item["OutputValue"] for item in reads.stack(stack_name).get("Outputs") or ()}
        runtime_id = outputs.get("AgentRuntimeId")
        if not runtime_id:
            return UNKNOWN, f"{stack_name} outputs no AgentRuntimeId"
        logs, spans = reads.telemetry(stack_name, runtime_id, approval.approved_at)
        if logs and spans:
            return PASS, f"{runtime_id}: application logs and spans arrive since the approval"
        missing = [name for name, count in (("application logs", logs), ("spans", spans)) if not count]
        return UNKNOWN, f"{runtime_id}: no {' or '.join(missing)} since the approval (make one call first)", True

    def registry():
        # The stack owns its Agent Registry record (owner 23 Dec 15:09): the Controller's approval of the template is
        # its approval, so a present, healthy record passes; a failed, rejected, deprecated or quarantined one fails.
        record = reads.registry_record(stack_name)
        if record is None:
            return FAIL, f"{stack_name} creates no AWS::AgentRegistry::RegistryRecord"
        status, name = record.get("status"), record.get("name")
        if record.get("quarantineStatus") or status in REGISTRY_FAILED:
            return FAIL, f"registry record {name} is {status}{' and quarantined' if record.get('quarantineStatus') else ''}"
        if status in REGISTRY_PRESENT:
            return PASS, f"registry record {name} is {status} in {record.get('registryArn')}"
        return UNKNOWN, f"registry record {name} is {status}"

    return [_guard(kind, now, read) for kind, read in (
        (K.REGISTRY_RECORD, registry),
        (K.TELEMETRY_SEEN, telemetry),
        (K.STACK_DIGEST_MATCH, digest), (K.GATEWAY_ENFORCED, gateway), (K.POLICIES_ACTIVE_AND_EQUAL, policies),
        (K.RATE_LIMITS_EQUAL, rate_limits), (K.TARGET_READY, target), (K.RUNTIME_ON_APPROVED_VERSION, runtime))]


# The rows live_onboarding already reads, by its LiveCheckKind.
REUSED = {K.HUB_SECURITY: LiveCheckKind.HUB_SECURITY, K.COST_MEASURED: LiveCheckKind.COST_MEASURED}
REGISTRY_PRESENT = frozenset({"DRAFT", "PENDING_APPROVAL", "APPROVED"})
REGISTRY_FAILED = frozenset({"CREATE_FAILED", "UPDATE_FAILED", "REJECTED", "DEPRECATED"})


def reused_rows(legacy, approval: NativeApproval, now: datetime, reads=None) -> list[NativeLiveCheckRow]:
    """Hub Security and the measured cost through ``LiveOnboarding``'s readers, keyed on the approval."""
    if legacy is None:
        return [_row(kind, UNKNOWN, "the live reads are not configured for this Console", now, kind == K.COST_MEASURED)
                for kind in REUSED]
    ref = approval.use_case_ref

    def stacks():
        # The approved stack by name (DescribeStacks on its ARN); a list of every stack needs ListStacks on "*".
        if reads is not None:
            listed = [reads.stack(approval.stack_artifact.stack_name)]
        else:
            listed = legacy.reader.stacks(approval.stack_artifact.stack_name, legacy.tag_key, ref)
        return listed, [item for stack in listed for item in legacy.reader.resources(stack["StackName"])]

    def security():
        try:
            listed, resources = stacks()
        except Exception as error:
            return legacy._security([], [], str(error), now)
        return legacy._security(resources, listed, None, now)

    checks = {K.HUB_SECURITY: security, K.COST_MEASURED: lambda: legacy._cost(ref, now),
}
    rows = []
    for kind, read in checks.items():
        try:
            check = read()
            # Cost UNKNOWN is expected (no priced row yet): a warning, never a blocker.
            rows.append(_row(kind, check.outcome, check.detail, now,
                             expected=kind == K.COST_MEASURED and check.outcome == UNKNOWN))
        except Exception as error:
            rows.append(_row(kind, UNKNOWN, f"{type(error).__name__}: {error}", now))
    return rows


def cap_row(settings: SettingsChangeArtifact, probe: Callable[[int], dict] | None, now: datetime):
    """Model route cap: one call with max_tokens one above the use case's cap must be refused by the Gateway (the
    max_tokens forbid on the route target). None when the artifact names no route."""
    if settings.model_route is None:
        return None
    from aigp_console_api.native_settings import needs_of

    cap = needs_of(settings).max_tokens

    def read():
        if probe is None:
            return UNKNOWN, "Deploy approved stack is not configured, so no call can be sent through the Gateway"
        answer = probe(cap + 1)
        call = f"max_tokens {cap + 1} on {settings.model_route.route_ref}"
        # A Cedar deny is 403: from the Gateway on the agent call ({"outcome": "error"}), or from the route on the
        # agent's own model call, which the agent reports in a 200 body ({"error": "model_call_refused"}).
        if answer.get("status") == 403 and (answer.get("outcome") == "error"
                                            or answer.get("error") == "model_call_refused"):
            return PASS, f"{call} refused: 403 {str(answer.get('detail'))[:300]}"
        # The agent's own reply to a Gateway 403 on its model call (simple-rag kit #12): blocked by a named policy or
        # by default deny is the Cedar deny; guard_error and refused prove neither way (UNKNOWN below).
        if answer.get("outcome") in ("blocked", "default_deny"):
            return PASS, f"{call} refused: {answer['outcome']} {answer.get('policy') or ''}".rstrip()
        if answer.get("outcome") in ("guard_error", "refused"):
            return UNKNOWN, f"{call}: the agent reports {answer['outcome']}: {json.dumps(answer, default=str)[:400]}"
        if "answer" in answer or answer.get("outcome") not in (None, "error"):  # the model call went through
            return FAIL, f"{call} was answered (cap {cap}): the forbid is not enforced (an engine in LOG_ONLY " \
                         "only logs it)"
        # Anything else (a bad request, a runtime error, a throttle) proves neither way: the reply, verbatim.
        return UNKNOWN, f"{call}: no answer and no Cedar deny: {json.dumps(answer, default=str)[:400]}"
    return _guard(K.ROUTE_CAP_ENFORCED, now, read)


def control_rows(approval: NativeApproval, controls: dict | None, reads: NativeReads | None,
                 now: datetime, state=None) -> list[NativeLiveCheckRow]:
    """The use case's control-set values in effect (hub, spoke, use case): its monthly budget, and its stack's log
    retention against the retention minimum."""
    from aigp_console_api.automatic_pause import BUDGET_FIELD
    from aigp_console_api.spokes import RETENTION_DAYS

    stack_name = approval.stack_artifact.stack_name

    def budget():
        if controls is None:
            return UNKNOWN, "the control sets in effect are not readable on this Console"
        value = controls.get(BUDGET_FIELD)
        if value is None:
            return UNKNOWN, f"no level sets {BUDGET_FIELD}: the automatic pause never pauses this use case"
        if isinstance(value, bool) or not isinstance(value, int | float | Decimal) or value <= 0:
            return FAIL, f"{BUDGET_FIELD} {value!r} is not a positive amount: the automatic pause cannot hold it"
        from aigp_console_api.cost_rows import rows, total

        today = now.date()
        spent = None if state is None else total(rows(state, approval.use_case_ref), today.replace(day=1), today)
        mtd = "Unknown" if spent is None else f"{spent} USD (estimate, list price)"
        return PASS, (f"{BUDGET_FIELD} {value} USD in effect, month to date {mtd}; the automatic pause holds the use "
                      "case to it")

    def retention():
        if controls is None:
            return UNKNOWN, "the control sets in effect are not readable on this Console"
        wanted = controls.get(RETENTION_DAYS)
        if wanted is None:
            return PASS, f"no level sets {RETENTION_DAYS}: the stack keeps its edition's retention"
        if reads is None:
            return UNKNOWN, "AgentCore reads are not configured for this Console"
        parameters = {item["ParameterKey"]: item.get("ParameterValue")
                      for item in reads.stack(stack_name).get("Parameters") or ()}
        live = parameters.get("LogRetentionDays")
        if live is None or not str(live).isdigit():
            return UNKNOWN, f"{stack_name} has no LogRetentionDays parameter"
        return (PASS, f"{stack_name} keeps logs {live} days; {RETENTION_DAYS} in effect is {wanted}") if int(
            live) >= int(wanted) else (FAIL, f"{stack_name} keeps logs {live} days, below the {wanted} in effect: "
                                            "deploy the approved stack again")

    return [_guard(K.BUDGET_IN_EFFECT, now, budget), _guard(K.RETENTION_IN_EFFECT, now, retention)]


def check_live(approval: NativeApproval, settings: SettingsChangeArtifact, reads: NativeReads | None, legacy,
               actor: str, now: datetime, cap_probe: Callable[[int], dict] | None = None,
               controls: dict | None = None) -> NativeLiveCheckResult:
    """Every row once; live only when all pass (the contract enforces it). ``controls``: the values in effect."""
    extra = (K.ROUTE_CAP_ENFORCED, K.BUDGET_IN_EFFECT, K.RETENTION_IN_EFFECT)
    native = (native_rows(approval, settings, reads, now) if reads is not None else
              [_row(kind, UNKNOWN, "AgentCore reads are not configured for this Console", now)
               for kind in K if kind not in REUSED and kind not in extra])
    cap = cap_row(settings, cap_probe, now)
    rows = (*native, *((cap,) if cap else ()), *control_rows(approval, controls, reads, now, getattr(legacy, "state", None)),
            *reused_rows(legacy, approval, now, reads))
    cost = next(row for row in rows if row.kind == K.COST_MEASURED)
    # The first priced row comes after the first traffic: cost UNKNOWN is a warning, never a blocker (owner 24 Dec).
    pending = cost.outcome == UNKNOWN
    live = all(row.outcome == PASS or (row is cost and pending) for row in rows)
    return NativeLiveCheckResult(use_case_ref=approval.use_case_ref, approval=approval, rows=rows, live=live,
                                 cost_pending=pending, checked_by_ref=actor, checked_at=now)


__all__ = ["NativeReads", "check_live", "control_rows", "native_rows", "statement_digest"]
