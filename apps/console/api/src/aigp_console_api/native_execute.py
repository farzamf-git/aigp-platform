"""Native Execute (lane P6): pause, drain, disable tool and resume as Cedar forbids; release rollback; Onboarding.

Every Execute action is one AgentCore Policy write on the environment's policy engine, never a Gateway document or an
interceptor. A forbid is created with ``validationMode IGNORE_ALL_FINDINGS`` (a lone forbid is "overly restrictive"
by design) and shows as PENDING until GetPolicy reads ACTIVE; resume deletes it. Each write and delete appends one
audit record. Personas: the Executor writes forbids (``execute:resilience``); only a Controller resumes
(``control:activate``), because IAM cannot scope policy writes by name.

Rollback runs the v<N-1> approved settings artifact through the settings runner (lane P5) and prints v<N-1>'s
CloudFormation command for the executor. Nothing here imports boto3: the AgentCore client and every store are ports.
Fail closed: an unread or unknown state is UNKNOWN with the AWS error verbatim, never RUNNING.
"""
from __future__ import annotations

import hashlib
import json
import logging
import re
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Protocol

from fastapi import HTTPException

from aigp_console_api.native_contracts import (
    AuditRecord,
    DeployStep,
    ForbidAction,
    NativeApproval,
    NativeOnboardingPlan,
    NativeRollbackRequest,
    PauseForbidRequest,
    PauseForbidState,
    PauseForbidStatus,
    PolicyStatus,
    SettingsChangeArtifact,
    SettingsSaveResult,
)
from aigp_console_api.onboarding.use_case_binding import USE_CASE_TAG as COST_TAG
from aigp_console_api.onboarding_contracts import DeployCommand

LOGGER = logging.getLogger(__name__)
FORBID_PREFIX = "aigp_forbid_"
DIGEST_TAG = "aigp:approved-digest"  # the stack tag the deploy command sets; Check it's live compares it
_ARN = re.compile(r"arn:aws[a-z-]*:bedrock-agentcore:[a-z0-9-]+:\d{12}:gateway/[A-Za-z0-9_-]+")


@dataclass(frozen=True, slots=True)
class UseCaseBinding:
    """What a forbid needs: the one Gateway and engine of the environment and the use case's approved clients."""
    gateway_arn: str
    policy_engine_id: str
    client_ids: tuple[str, ...]
    target_name: str  # the use case's Gateway target; a tool's Cedar action is <target>___<tool>


class PolicyClient(Protocol):
    """The ``bedrock-agentcore-control`` calls Execute makes (boto3 names; tests pass a fake)."""

    def create_policy(self, **kwargs) -> dict: ...
    def get_policy(self, **kwargs) -> dict: ...
    def delete_policy(self, **kwargs) -> dict: ...
    def list_policies(self, **kwargs) -> dict: ...


class AuditLog(Protocol):
    def append(self, *, action: str, subject_ref: str, actor_ref: str, payload: dict) -> AuditRecord: ...


SettingsRunner = Callable[[str, str, str], SettingsSaveResult]  # use_case_ref, settings digest, actor -> result
Approvals = Callable[[str], Sequence[tuple[NativeApproval, SettingsChangeArtifact]]]  # v1..vN, oldest first


class HashChainAudit:
    """SHA-256 hash-chain audit records in memory, for tests; the Console injects P5's chain (native_wiring.StateAudit)."""

    def __init__(self, clock: Callable[[], datetime] | None = None) -> None:
        self.records: list[AuditRecord] = []
        self._clock = clock or (lambda: datetime.now(UTC))

    def append(self, *, action, subject_ref, actor_ref, payload) -> AuditRecord:
        canonical = json.dumps(payload, sort_keys=True, separators=(",", ":"), default=str).encode()
        payload_digest = "sha256:" + hashlib.sha256(canonical).hexdigest()
        previous = self.records[-1].record_digest if self.records else None
        record_digest = "sha256:" + hashlib.sha256(f"{previous or ''}|{payload_digest}".encode()).hexdigest()
        record = AuditRecord(sequence=len(self.records), record_digest=record_digest, previous_digest=previous,
                             payload_digest=payload_digest, action=action, subject_ref=subject_ref,
                             actor_ref=actor_ref, recorded_at=self._clock())
        self.records.append(record)
        return record


def forbid_name(use_case_ref: str, action: ForbidAction, tool_name: str | None = None) -> str:
    """One stable name per (use case, action, tool) within the 48-character cap; pause and drain are separate."""
    key = f"{use_case_ref}|{action.value}|{tool_name or '*'}"
    return f"{FORBID_PREFIX}{action.value.replace('-', '_')[:12]}_{hashlib.sha256(key.encode()).hexdigest()[:20]}"


_FORBID_LABELS = {ForbidAction.PAUSE: "Paused (every tool)", ForbidAction.DRAIN: "Drained (every tool)",
                  ForbidAction.AUTOMATIC_PAUSE: "Automatic pause (every tool)"}


def forbid_labels(use_case_ref: str, settings: SettingsChangeArtifact) -> dict[str, str]:
    """Every forbid name Execute can write for the use case -> its friendly label: pause, drain and automatic pause,
    and disable-tool for each tool the approved Cedar names (``<target>___<tool>``), so a forbid's hashed name maps
    back to its use case and tool."""
    labels = {forbid_name(use_case_ref, action): label for action, label in _FORBID_LABELS.items()}
    target = settings.gateway_target.name if settings.gateway_target else None
    for policy in (*settings.cedar_policies, *settings.guardrail_rules):
        for action in re.findall(r'AgentCore::Action::"([^"]+)"', policy.definition):
            if target and action.startswith(f"{target}___"):
                tool = action.removeprefix(f"{target}___")
                labels[forbid_name(use_case_ref, ForbidAction.DISABLE_TOOL, tool)] = f"Tool disabled: {tool}"
    return labels


def forbid_statement(binding: UseCaseBinding, action: ForbidAction, tool_name: str | None = None) -> str:
    """The Cedar forbid: the use case's clients by their ``client_id`` tag on the one Gateway (forbid wins)."""
    if not _ARN.fullmatch(binding.gateway_arn):
        raise ValueError("the binding's gateway_arn is not a Gateway ARN")
    if not binding.client_ids:
        raise ValueError("the use case has no approved Gateway client")
    if action == ForbidAction.DISABLE_TOOL:
        if not tool_name:
            raise ValueError("disable-tool names a tool")
        scope = f'action == AgentCore::Action::{json.dumps(f"{binding.target_name}___{tool_name}")}'
    else:
        scope = "action"
    matched = " || ".join(f'principal.getTag("client_id") == {json.dumps(item)}' for item in sorted(binding.client_ids))
    return (f"forbid (\n    principal is AgentCore::OAuthUser,\n    {scope},\n"
            f'    resource == AgentCore::Gateway::"{binding.gateway_arn}"\n)\n'
            f'when {{\n    principal.hasTag("client_id") &&\n    ({matched})\n}};')


class NativeExecute:
    """Forbids, resume, rollback and the Onboarding plan. ``binding(use_case_ref)`` returns the UseCaseBinding or
    None; ``approvals(use_case_ref)`` the approved (approval, settings artifact) pairs v1..vN."""

    def __init__(self, client: PolicyClient, *, binding: Callable[[str], UseCaseBinding | None],
                 audit: AuditLog, approvals: Approvals, runner: SettingsRunner | None = None,
                 environ: dict | None = None, clock: Callable[[], datetime] | None = None,
                 deploy_steps: Callable[[str], Sequence[DeployStep]] = lambda _digest: (),
                 placeholders: Callable[[str], dict[str, str]] = lambda _ref: {}) -> None:
        self.client, self.binding, self.audit, self.approvals, self.runner = client, binding, audit, approvals, runner
        self.deploy_steps = deploy_steps  # settings artifact digest -> the candidate's deploy steps
        self.placeholders = placeholders  # use_case_ref -> {{environment}}, {{gateway_id}}, {{region}}
        self.environ = environ or {}
        self.clock = clock or (lambda: datetime.now(UTC))

    def _binding(self, use_case_ref: str) -> UseCaseBinding:
        found = self.binding(use_case_ref)
        if found is None:
            raise HTTPException(409, f"{use_case_ref} has no approved Gateway binding: nothing was changed.")
        return found

    def _find(self, engine: str, name: str) -> dict | None:
        token = None
        while True:
            page = self.client.list_policies(policyEngineId=engine, **({"nextToken": token} if token else {}))
            for item in page.get("policies") or ():
                if item.get("name") == name:
                    return item
            token = page.get("nextToken")
            if not token:
                return None

    def state(self, use_case_ref: str, action: ForbidAction = ForbidAction.PAUSE, tool_name: str | None = None,
              audit_digest: str | None = None) -> PauseForbidState:
        """PAUSED only when the forbid reads ACTIVE; CREATING/UPDATING is PENDING; any read fault is UNKNOWN."""
        base = {"use_case_ref": use_case_ref, "action": action, "tool_name": tool_name,
                "audit_digest": audit_digest, "observed_at": self.clock()}
        name = forbid_name(use_case_ref, action, tool_name)
        try:
            engine = self._binding(use_case_ref).policy_engine_id
            listed = self._find(engine, name)
            policy = listed and self.client.get_policy(policyEngineId=engine, policyId=listed["policyId"])
        except HTTPException as error:
            return PauseForbidState(state=PauseForbidStatus.UNKNOWN, reason=str(error.detail), **base)
        except Exception as error:  # the AWS error verbatim
            return PauseForbidState(state=PauseForbidStatus.UNKNOWN, reason=f"{type(error).__name__}: {error}", **base)
        if not policy:
            return PauseForbidState(state=PauseForbidStatus.RUNNING, **base)
        status, reasons = policy.get("status"), tuple(policy.get("statusReasons") or ())
        known = status in PolicyStatus.__members__
        fields = {"forbid_policy_name": name, "policy_status": status if known else None, "status_reasons": reasons}
        if status == "ACTIVE":
            return PauseForbidState(state=PauseForbidStatus.PAUSED, **fields, **base)
        if status in {"CREATING", "UPDATING", "DELETING"}:
            return PauseForbidState(state=PauseForbidStatus.PENDING, **fields, **base)
        return PauseForbidState(state=PauseForbidStatus.UNKNOWN, reason=f"forbid {name} is {status}: "
                                + "; ".join(reasons), **fields, **base)

    def forbid(self, request: PauseForbidRequest, actor: str, *, automatic: bool = False) -> PauseForbidState:
        """Create the forbid (idempotent on its name) and record it; the answer is PENDING until ACTIVE."""
        if request.action == ForbidAction.AUTOMATIC_PAUSE and not automatic:
            raise HTTPException(403, "Only the automatic-pause trigger writes an automatic-pause forbid.")
        binding = self._binding(request.use_case_ref)
        name = forbid_name(request.use_case_ref, request.action, request.tool_name)
        try:
            statement = forbid_statement(binding, request.action, request.tool_name)
        except ValueError as error:
            raise HTTPException(422, str(error)) from None
        if self._find(binding.policy_engine_id, name) is None:
            self.client.create_policy(policyEngineId=binding.policy_engine_id, name=name,
                                      definition={"cedar": {"statement": statement}},
                                      validationMode="IGNORE_ALL_FINDINGS", description=request.reason[:200])
        record = self.audit.append(action=f"forbid.{request.action.value}", subject_ref=request.use_case_ref,
                                   actor_ref=actor, payload={"name": name, "statement": statement,
                                                             "reason": request.reason, "tool": request.tool_name})
        LOGGER.info("execute.forbid", extra={"use_case": request.use_case_ref, "action": request.action.value})
        return self.state(request.use_case_ref, request.action, request.tool_name, record.record_digest)

    def resume(self, request: PauseForbidRequest, actor: str) -> PauseForbidState:
        """Delete the forbid and record it (Controller only, checked by the route); nothing to delete is a no-op."""
        binding = self._binding(request.use_case_ref)
        name = forbid_name(request.use_case_ref, request.action, request.tool_name)
        listed = self._find(binding.policy_engine_id, name)
        if listed is not None:
            self.client.delete_policy(policyEngineId=binding.policy_engine_id, policyId=listed["policyId"])
        record = self.audit.append(action=f"resume.{request.action.value}", subject_ref=request.use_case_ref,
                                   actor_ref=actor, payload={"name": name, "reason": request.reason,
                                                             "deleted": listed is not None})
        return self.state(request.use_case_ref, request.action, request.tool_name, record.record_digest)

    # --- Onboarding and rollback ---------------------------------------------------------------------------------
    def _version(self, use_case_ref: str, version: int | None = None) -> tuple[NativeApproval, SettingsChangeArtifact]:
        approved = list(self.approvals(use_case_ref))
        if not approved:
            raise HTTPException(404, "No approved artifacts for this use case: nothing is allowed to deploy.")
        if version is None:
            return approved[-1]
        match = [item for item in approved if item[0].version == version]
        if not match:
            raise HTTPException(409, f"v{version} of {use_case_ref} is not approved.")
        return match[0]

    def plan(self, use_case_ref: str, version: int | None = None) -> NativeOnboardingPlan:
        """Both approved artifacts and the exact commands: the candidate's own deploy steps (the kit's
        ``aigp.deploy-steps.v1`` file, placeholders filled from the approval), then the settings run and Check it's
        live. No traffic flows before the settings run (default deny)."""
        approval, _settings = self._version(use_case_ref, version)
        stack = approval.stack_artifact
        values = {"{{stack_name}}": stack.stack_name, "{{template_digest}}": stack.template_digest,
                  "{{use_case_ref}}": use_case_ref,
                  "{{approved_tags}}": f"{COST_TAG}={use_case_ref} {DIGEST_TAG}={stack.template_digest}",
                  **self.placeholders(use_case_ref)}

        def filled(command: str) -> str:
            for placeholder, value in values.items():
                command = command.replace(placeholder, value)
            if "{{" in command:  # a placeholder this Console cannot fill: refuse rather than print a broken command
                raise HTTPException(409, f"A deploy step names a value this Console does not know: {command[:200]}")
            return command

        kit = tuple(self.deploy_steps(approval.settings_artifact_digest))
        steps = tuple((f"Executor: {item.description}", filled(item.command)) for item in kit if item.phase == "deploy")
        verify = tuple((f"Executor: {item.description}", filled(item.command)) for item in kit if item.phase == "verify")
        if not steps:  # the Console deploys the approved template itself, as the executor
            steps = (("Executor: choose Deploy approved stack below. The Console creates the change set from the "
                      "approved template (its SHA-256 must be the approved digest) as the executor; review it, "
                      "then Execute.", f"POST /v1/execute/native/deploys/{use_case_ref}/change-set"),)
            verify = verify or (("Executor: ask one question through the Gateway (Ask the agent below).",
                                 f"POST /v1/execute/native/ask/{use_case_ref}"),)
        if (route := _settings.model_route) is not None:  # before the settings run: its permit names the route
            steps = ((f"Create model route {route.route_ref}",
                      f"Executor: the Console adds {route.target_name} ({route.model_id}, max {route.max_tokens} "
                      "tokens) to the routes stack when it is not there yet, with Deploy approved stack: "
                      f"POST /v1/execute/native/deploys/{use_case_ref}/change-set"), *steps)
        steps += (
            ("Executor: run the approved settings artifact (rate limits, Cedar policies): click Run settings "
             "artifact below. Traffic starts only after this step.",
             f"POST /v1/execute/native/settings-runs {{\"use_case_ref\": \"{use_case_ref}\", "
             f"\"settings_artifact_digest\": \"{approval.settings_artifact_digest}\"}}"),
            *verify,
            ("Executor: click Check it's live.", f"POST /v1/execute/native/check-live/{use_case_ref}"),
        )
        return NativeOnboardingPlan(approval=approval, commands=tuple(
            DeployCommand(step=index, description=text, command=command)
            for index, (text, command) in enumerate(steps, start=1)))

    def rollback(self, request: NativeRollbackRequest, actor: str) -> SettingsSaveResult:
        """Re-run v<N-1>'s approved settings artifact; the executor redeploys v<N-1>'s stack from ``plan``."""
        approved = list(self.approvals(request.use_case_ref))
        if len(approved) != request.from_version:
            raise HTTPException(409, f"The newest approved version is v{len(approved)}, not v{request.from_version}.")
        approval, _settings = self._version(request.use_case_ref, request.to_version)
        if self.runner is None:
            raise HTTPException(503, "The settings runner is not configured: nothing was rolled back.")
        self.audit.append(action="rollback", subject_ref=request.use_case_ref, actor_ref=actor, payload={
            "from": request.from_version, "to": request.to_version, "reason": request.reason,
            "settings": approval.settings_artifact_digest, "stack": approval.stack_artifact.template_digest})
        return self.runner(request.use_case_ref, approval.settings_artifact_digest, actor)


__all__ = ["DIGEST_TAG", "FORBID_PREFIX", "HashChainAudit", "NativeExecute", "UseCaseBinding", "forbid_labels",
           "forbid_name",
           "forbid_statement"]
