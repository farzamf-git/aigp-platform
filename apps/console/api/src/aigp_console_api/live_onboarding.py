"""Execute > Onboarding after the Controller approves a candidate (roadmap 3.L, owner option B).

The Console never deploys. An approved release shows as Allowed to deploy with its approved digest, deploy notes and
the numbered commands the executor runs by hand from the candidate's signed kit (its bundled CloudFormation). Check it's
live then reads what the executor deployed and reports seven checks (the six of 3.L plus 3.J's health gate), each PASS,
FAIL or UNKNOWN; an AWS error is UNKNOWN with the error as AWS gave it, and the use case is Onboarded only when all
pass (the contract enforces it).

Versions: the use case's approved releases (``approved_by_ref`` set) in candidate creation order are v1..vN. Roll back
pauses the use case through the executor's Pause (executor_routes) and adds "Roll back to v<N-1>" as Allowed to deploy
with v<N-1>'s approved digest, stored as a ``RollbackRecord`` under ``ROLLBACK_KIND`` (GET /v1/execute/rollbacks).

Resource scoping: only stacks named ``aigp-<environment>-uc-<id>-*`` (use_case_binding.stack_name, ``AIGP_CONSOLE_ENVIRONMENT``) that also carry the
use-case cost allocation tag count. Settings it reads (all optional; unset reads as UNKNOWN, never as a pass):
``AIGP_COST_ALLOCATION_TAG`` (default ``aigp:use-case-ref``), ``AIGP_HUB_GATEWAY_ID``, ``AIGP_BUILD_SOURCE_BUCKET``,
``AIGP_GUARDRAILS`` (the hub scope, for the hub's denied IAM actions) and ``AIGP_AGENT_REGISTRY_ARNS``.
"""
from __future__ import annotations

import fnmatch
import logging
import os
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException
from pydantic import Field

from aigp.shared.contracts import ImmutableSchema
from aigp_console_api import gateway_binding
from aigp_console_api.auth import ConsolePrincipal, resolve_principal
from aigp_console_api.contracts import PipelineStage, Reference
from aigp_console_api.health_gate import flags_rollback, health_gate_check
from aigp_console_api.live_read_routes import DEFAULT_COST_TAG, ROLLBACK_KIND  # 2.G owns both
from aigp_console_api.onboarding.use_case_binding import stack_name
from aigp_console_api.onboarding_contracts import (
    AllowedToDeploy,
    DeployCommand,
    LiveCheck,
    LiveCheckKind,
    LiveCheckOutcome,
    LiveCheckResult,
    OnboardingEntry,
    UseCaseRollbackRequest,
    onboarded_by,
)
from aigp_console_api.operations_contracts import RollbackRecord
from aigp_console_api.providers.aws.live_check import ENCRYPTED_TYPES
from aigp_console_api.providers.aws.live_reads import LiveReadUnavailable

LOGGER = logging.getLogger(__name__)
Principal = Annotated[ConsolePrincipal, Depends(resolve_principal)]
LIVE_CHECK_KIND = "live-check"
DIGEST_TAG = "aigp:approved-digest"  # the stack tag the deploy command sets; Check it's live compares it
COST_WINDOW = timedelta(days=14)
PASS, FAIL, UNKNOWN = LiveCheckOutcome.PASS, LiveCheckOutcome.FAIL, LiveCheckOutcome.UNKNOWN


class LiveCheckRecord(ImmutableSchema):
    """The last Check it's live of one use case, stored in the onboarding repository (it keys on scope and revision)."""
    ref: Reference
    scope_ref: Reference
    revision: int = Field(ge=1)
    result: LiveCheckResult
    rollback_candidate: bool = False  # health_gate.flags_rollback at this check (3.J)


def use_case_id(use_case_ref: str) -> str:
    """``use-case:aigp-assistant`` -> ``aigp-assistant`` (the slug the kit and the stacks use)."""
    return use_case_ref.split(":", 1)[-1]


def stack_prefix(use_case_ref: str, environ) -> str:
    """The use case's binding stack name and a dash; unset AIGP_CONSOLE_ENVIRONMENT names no stack (reads UNKNOWN)."""
    environment = environ.get("AIGP_CONSOLE_ENVIRONMENT", "").strip() or "${AIGP_CONSOLE_ENVIRONMENT}"
    return stack_name(use_case_id(use_case_ref), environment) + "-"


def versions(state, use_case_ref: str) -> list:
    """The use case's approved releases, v1 first (candidate creation order)."""
    def created(record):
        candidate = state.candidates.get(record.candidate_ref)
        return (candidate.created_at.isoformat() if candidate else "", record.release_ref)
    return sorted((record for record in state.release_records.values()
                   if record.application_ref == use_case_ref and record.approved_by_ref), key=created)


def approved_digests(state, use_case_ref: str) -> tuple[str, ...]:
    """The kit digests the Controller approved for a use case (registry search shows their records as signed)."""
    return tuple(record.kit_digest for record in versions(state, use_case_ref))


def deploy_commands(use_case_ref: str, digest: str, environ) -> tuple[DeployCommand, ...]:
    """The numbered commands the executor runs by hand; the kit lives under hookup-kits/<digest>/ (build_package)."""
    folder, prefix = f"./kit-{digest.removeprefix('sha256:')[:12]}", stack_prefix(use_case_ref, environ)
    bucket = environ.get("AIGP_BUILD_SOURCE_BUCKET", "").strip() or "${AIGP_BUILD_SOURCE_BUCKET}"
    gateway = gateway_binding.value(environ, "AIGP_HUB_GATEWAY_ID") or "${AIGP_HUB_GATEWAY_ID}"
    tag = environ.get("AIGP_COST_ALLOCATION_TAG", "").strip() or DEFAULT_COST_TAG
    stage = PipelineStage.PROD.value
    steps = (
        ("Download the approved, signed kit (its bundled CloudFormation and parameters).",
         f"aws s3 cp --recursive s3://{bucket}/hookup-kits/{digest.removeprefix('sha256:')}/ {folder}/"),
        (f"Deploy the kit's stack to Prod, tagged with the use case and the approved digest (only stacks named "
         f"{prefix}* with {tag}={use_case_ref} are checked).",
         f"aws cloudformation deploy --stack-name {prefix}{stage} --template-file {folder}/template.json "
         f"--parameter-overrides file://{folder}/parameters/{stage}.json --capabilities CAPABILITY_NAMED_IAM "
         f"--tags {tag}={use_case_ref} {DIGEST_TAG}={digest}"),
        (f"Confirm the use case's Gateway target on the hub Gateway is READY (its name starts with "
         f"{use_case_id(use_case_ref)}-, or the stack created it); then click Check it's live.",
         f"aws bedrock-agentcore-control list-gateway-targets --gateway-identifier {gateway}"),
    )
    return tuple(DeployCommand(step=index, description=text, command=command)
                 for index, (text, command) in enumerate(steps, start=1))


def _check(kind, outcome, detail, now, *evidence) -> LiveCheck:
    return LiveCheck(kind=kind, outcome=outcome, detail=detail[:2048], observed_at=now,
                     evidence_refs=tuple(item[:512] for item in evidence if item))


def _worst(found: list[tuple[LiveCheckOutcome, str]]) -> tuple[LiveCheckOutcome, str]:
    for outcome in (FAIL, UNKNOWN):
        details = [detail for result, detail in found if result is outcome]
        if details:
            return outcome, "; ".join(details)
    return PASS, "; ".join(detail for _, detail in found)


def _grants(pattern: str, denied: str) -> bool:
    """True when an allowed action pattern covers a denied action (IAM actions are case-insensitive)."""
    pattern, denied = pattern.lower(), denied.lower()
    return fnmatch.fnmatchcase(denied, pattern) or fnmatch.fnmatchcase(pattern, denied)


def denied_in(statements: list[dict], denied: tuple[str, ...]) -> tuple[list[str], list[str]]:
    """(denied actions a statement allows, statements that cannot be checked). An Allow with NotAction may grant
    anything, so it cannot be told."""
    hits, unknown = set(), []
    for statement in statements:
        if statement.get("Effect") != "Allow":
            continue
        if "NotAction" in statement:
            unknown.append(f"an Allow with NotAction {statement['NotAction']}")
            continue
        actions = statement.get("Action") or []
        for action in [actions] if isinstance(actions, str) else actions:
            hits.update(item for item in denied if _grants(action, item))
    return sorted(hits), unknown


class LiveOnboarding:
    """Onboarding entries, Check it's live and roll back. ``reader`` is the AWS describes (providers/aws/live_check);
    ``hub`` returns the verified hub control bundle or None; ``registry`` is the qualification registry or None;
    ``feed`` is the consumer projection reader or None. Tests pass fakes for each."""

    def __init__(self, state, repository, *, reader, hub, registry=None, feed=None, environ=None, clock=None):
        self.state, self.repository, self.reader, self.hub = state, repository, reader, hub
        self.registry, self.feed = registry, feed
        self.environ = os.environ if environ is None else environ
        self.clock = clock or (lambda: datetime.now(UTC))

    @property
    def tag_key(self) -> str:
        return self.environ.get("AIGP_COST_ALLOCATION_TAG", "").strip() or DEFAULT_COST_TAG

    # --- entries ---------------------------------------------------------------------------------------------
    def _allowed(self, record, version: int, rollback_from: int | None = None) -> AllowedToDeploy:
        notes = (f"Roll back to v{version}: the use case is paused; redeploy v{version} by hand, then Check it's live."
                 if rollback_from else f"Deploy v{version} by hand from its signed kit, then Check it's live.")
        return AllowedToDeploy(
            use_case_ref=record.application_ref, candidate_ref=record.candidate_ref, version=version,
            approved_digest=record.kit_digest, approved_by_ref=record.approved_by_ref, approved_at=record.updated_at,
            deploy_notes=f"{notes} Approved digest {record.kit_digest} (the kit digest the Controller approved).",
            commands=deploy_commands(record.application_ref, record.kit_digest, self.environ),
            rollback_from_version=rollback_from)

    def _rollbacks(self, use_case_ref: str) -> list[RollbackRecord]:
        return sorted(self.repository.list(use_case_ref, ROLLBACK_KIND, RollbackRecord),
                      key=lambda item: item.requested_at)

    def target(self, use_case_ref: str) -> tuple[AllowedToDeploy, RollbackRecord | None] | None:
        """What the executor deploys now: a pending roll back from the newest version, else the newest version."""
        approved = versions(self.state, use_case_ref)
        if not approved:
            return None
        rollbacks = [item for item in self._rollbacks(use_case_ref) if item.from_version == len(approved)]
        if rollbacks:
            rollback = rollbacks[-1]
            return self._allowed(approved[rollback.to_version - 1], rollback.to_version, rollback.from_version), rollback
        return self._allowed(approved[-1], len(approved)), None

    def _last(self, use_case_ref: str) -> LiveCheckRecord | None:
        return self.repository.get(use_case_ref, LIVE_CHECK_KIND, "last", LiveCheckRecord)

    def entry(self, use_case_ref: str) -> OnboardingEntry | None:
        found = self.target(use_case_ref)
        if found is None:
            return None
        allowed, _ = found
        stored = self._last(use_case_ref)
        last = stored.result if stored and (stored.result.approved_digest, stored.result.candidate_ref) == (
            allowed.approved_digest, allowed.candidate_ref) else None
        state = "allowed-to-deploy" if last is None else "onboarded" if last.onboarded else "check-failed"
        return OnboardingEntry(use_case_ref=use_case_ref, state=state, allowed=allowed, last_check=last,
                               rollback_candidate=bool(last and stored.rollback_candidate))

    def use_cases(self) -> list[str]:
        return sorted({record.application_ref for record in self.state.release_records.values()
                       if record.approved_by_ref})

    # --- Check it's live ---------------------------------------------------------------------------------------
    def check(self, use_case_ref: str, actor: str) -> LiveCheckResult:
        found = self.target(use_case_ref)
        if found is None:
            raise HTTPException(404, "No approved candidate for this use case: nothing is allowed to deploy.")
        allowed, rollback = found
        previous, now = self.entry(use_case_ref), self.clock()
        stacks, resources, stack_error = [], [], None
        try:
            stacks = self.reader.stacks(stack_prefix(use_case_ref, self.environ), self.tag_key, use_case_ref)
            resources = [item for stack in stacks for item in self.reader.resources(stack["StackName"])]
        except LiveReadUnavailable as error:
            stack_error = str(error)
        digest, observed = self._digest(allowed, stacks, stack_error, now, use_case_ref)
        checks = (digest, self._security(resources, stacks, stack_error, now), self._cost(use_case_ref, now),
                  self._telemetry(use_case_ref, allowed, now), self._gateway(use_case_ref, resources, now),
                  self._registry(allowed, now), health_gate_check(self.state.health.values(), use_case_ref, now))
        result = LiveCheckResult(use_case_ref=use_case_ref, candidate_ref=allowed.candidate_ref,
                                 approved_digest=allowed.approved_digest, observed_digest=observed, checks=checks,
                                 onboarded=onboarded_by(checks), checked_by_ref=actor,
                                 checked_at=now)
        stored = self._last(use_case_ref)
        record = LiveCheckRecord(ref="last", scope_ref=use_case_ref, revision=stored.revision + 1 if stored else 1,
                                 result=result, rollback_candidate=flags_rollback(previous, result))
        if stored:
            self.repository.replace(use_case_ref, LIVE_CHECK_KIND, "last", record, stored.revision)
        else:
            self.repository.insert(use_case_ref, LIVE_CHECK_KIND, "last", record)
        if rollback is not None:
            moved = rollback.model_copy(update={"state": "onboarded" if result.onboarded else "check-failed",
                                                "revision": rollback.revision + 1})
            self.repository.replace(use_case_ref, ROLLBACK_KIND, rollback_key(rollback), moved, rollback.revision)
        LOGGER.info("onboarding.live_check", extra={"use_case": use_case_ref, "onboarded": result.onboarded,
                                                    "outcomes": {item.kind.value: item.outcome.value for item in checks}})
        return result

    def _digest(self, allowed, stacks, stack_error, now, use_case_ref):
        kind = LiveCheckKind.DIGEST_MATCH
        if stack_error:
            return _check(kind, UNKNOWN, stack_error, now), None
        if not stacks:
            return _check(kind, UNKNOWN, f"no stack named {stack_prefix(use_case_ref, self.environ)}* with tag "
                                         f"{self.tag_key}={use_case_ref} is deployed", now), None
        tags = {stack["StackName"]: {tag["Key"]: tag["Value"] for tag in stack.get("Tags") or []}.get(DIGEST_TAG)
                for stack in stacks}
        wrong = {name: value for name, value in tags.items() if value not in (None, allowed.approved_digest)}
        observed = next(iter(set(tags.values()) - {None}), None) if len(set(tags.values()) - {None}) == 1 else None
        observed = observed if observed and observed.startswith("sha256:") and len(observed) == 71 else None
        if wrong:  # BLOCK: something other than the approved digest is live
            return _check(kind, FAIL, f"deployed digest differs from the approved {allowed.approved_digest}: "
                                      + ", ".join(f"{name} has {value}" for name, value in sorted(wrong.items())),
                          now, *sorted(wrong)), observed
        missing = sorted(name for name, value in tags.items() if value is None)
        if missing:
            return _check(kind, UNKNOWN, f"no {DIGEST_TAG} tag on " + ", ".join(missing), now, *missing), observed
        return _check(kind, PASS, f"every stack carries the approved digest {allowed.approved_digest}", now,
                      *sorted(tags)), observed

    def _security(self, resources, stacks, stack_error, now) -> LiveCheck:
        kind = LiveCheckKind.HUB_SECURITY
        if stack_error or not stacks:
            return _check(kind, UNKNOWN, stack_error or "no use-case stack is deployed to read", now)
        try:
            bundle = self.hub()
        except Exception as error:  # the hub head read failed: the hub's rules are unknown
            return _check(kind, UNKNOWN, f"hub control head unreadable: {error}", now)
        if bundle is None:
            return _check(kind, UNKNOWN, "no verified hub control head: the denied IAM actions are unknown", now)
        found = []
        for item in resources:
            kind_of, physical = item.get("ResourceType"), item.get("PhysicalResourceId") or ""
            try:
                if kind_of in ENCRYPTED_TYPES:
                    key = self.reader.encryption(kind_of, physical)
                    found.append((PASS, f"{physical} encrypted") if key else
                                 (FAIL, f"{kind_of} {physical} is not KMS-encrypted"))
                elif kind_of == "AWS::IAM::Role":
                    hits, unknown = denied_in(self.reader.role_statements(physical), bundle.denied_iam_actions)
                    found += [(FAIL, f"role {physical} allows denied {', '.join(hits)}")] if hits else []
                    found += [(UNKNOWN, f"role {physical} has {text}") for text in unknown]
            except LiveReadUnavailable as error:
                found.append((UNKNOWN, str(error)))
        if not found:
            return _check(kind, PASS, "no encrypted-type resource or role in the use-case stacks", now)
        outcome, detail = _worst(found)
        return _check(kind, outcome, detail if outcome is not PASS else
                      f"{len(found)} resources encrypted and no role allows a denied IAM action", now)

    def _cost(self, use_case_ref, now) -> LiveCheck:
        from aigp_console_api.cost_rows import recent_total

        kind = LiveCheckKind.COST_MEASURED
        total = recent_total(self.state, use_case_ref, now.date(), COST_WINDOW.days)
        if total is not None and total > Decimal(0):
            return _check(kind, PASS, f"{total} USD estimated (list price) for {use_case_ref} in the last "
                                      f"{COST_WINDOW.days} days", now)
        return _check(kind, UNKNOWN, f"no priced cost row for {use_case_ref} in the last {COST_WINDOW.days} days "
                                     "yet (the cost rollup runs hourly)", now)

    def _telemetry(self, use_case_ref, allowed, now) -> LiveCheck:
        kind = LiveCheckKind.TELEMETRY_SEEN
        if self.feed is None:
            return _check(kind, UNKNOWN, "no consumer telemetry feed is configured for this Console", now)
        from aigp_console_api.providers.aws.consumer_projection import MetricPayload, TracePayload

        environments = sorted({binding.environment for binding in self.feed.bindings
                               if use_case_ref in {binding.application_ref, binding.scope_ref}})
        if not environments:
            return _check(kind, UNKNOWN, f"the consumer feed has no approved binding for {use_case_ref}", now)
        rows = []
        try:
            for environment in environments:
                rows += self.feed.query(application_ref=use_case_ref, environment=environment, limit=250)[0]
        except Exception as error:  # the feed read failed: telemetry is unknown
            return _check(kind, UNKNOWN, f"consumer feed read failed: {error}", now)
        recent = [row for row in rows if row.observed_at >= allowed.approved_at]
        traces = sum(isinstance(row.payload, TracePayload) for row in recent)
        metrics = sum(isinstance(row.payload, MetricPayload) for row in recent)
        if traces and metrics:
            return _check(kind, PASS, f"{traces} trace spans and {metrics} metrics since the approval", now)
        missing = [name for name, count in (("traces", traces), ("metrics", metrics)) if not count]
        return _check(kind, UNKNOWN, f"no {' or '.join(missing)} in the consumer feed since the approval", now)

    def _gateway(self, use_case_ref, resources, now) -> LiveCheck:
        kind = LiveCheckKind.GATEWAY_TARGET_PRESENT
        gateway = gateway_binding.value(self.environ, "AIGP_HUB_GATEWAY_ID")
        if not gateway:
            return _check(kind, UNKNOWN, "AIGP_HUB_GATEWAY_ID is not set: the hub Gateway is not wired", now)
        try:
            targets = self.reader.gateway_targets(gateway)
        except LiveReadUnavailable as error:
            return _check(kind, UNKNOWN, str(error), now)
        stacked = " ".join(item.get("PhysicalResourceId") or "" for item in resources
                           if item.get("ResourceType") == "AWS::BedrockAgentCore::GatewayTarget")
        name = use_case_id(use_case_ref) + "-"
        mine = [item for item in targets if str(item.get("name", "")).startswith(name)
                or (item.get("targetId") and item["targetId"] in stacked)]
        ready = [item for item in mine if item.get("status") == "READY"]
        if ready:
            return _check(kind, PASS, f"{len(ready)} READY target(s) on {gateway}", now,
                          *(item["targetId"] for item in ready))
        if mine:
            return _check(kind, FAIL, "the use case's targets are not READY: " + ", ".join(
                f"{item.get('name')} {item.get('status')}" for item in mine), now)
        return _check(kind, FAIL, f"no target named {name}* (or created by the use-case stacks) on {gateway}", now)

    def _registry(self, allowed, now) -> LiveCheck:
        kind = LiveCheckKind.REGISTRY_RECORD_PRESENT
        if self.registry is None or not hasattr(self.registry, "current"):
            return _check(kind, UNKNOWN, "Agent Registry reads are not configured (AIGP_AGENT_REGISTRY_ARNS)", now)
        release = next((item for item in self.state.release_records.values()
                        if item.candidate_ref == allowed.candidate_ref), None)
        if release is None or not release.registry_records:
            return _check(kind, FAIL, "the approved release names no registry records", now)
        found = []
        try:
            for stage, refs in sorted(release.registry_records.items()):
                for record_id, current in self.registry.current(stage, refs).items():
                    status = current.get("status")
                    digest = (current.get("customMetadata") or {}).get("artifact_digest")
                    found.append((PASS, record_id) if status == "APPROVED" and digest == allowed.approved_digest else
                                 (FAIL, f"record {record_id} is {status} for {digest}"))
        except Exception as error:  # a registry error never reads as present
            return _check(kind, UNKNOWN, f"Agent Registry read failed: {error}", now)
        outcome, detail = _worst(found)
        return _check(kind, outcome, detail if outcome is not PASS else
                      f"{len(found)} APPROVED record(s) for the approved digest", now)

    # --- roll back -----------------------------------------------------------------------------------------------
    def rollback_target(self, request: UseCaseRollbackRequest):
        """The approved v<N-1>; refused before anything is paused."""
        approved = versions(self.state, request.use_case_ref)
        if request.from_version != len(approved):
            raise HTTPException(409, f"The use case's newest approved version is v{len(approved)}, "
                                     f"not v{request.from_version}.")
        return approved[request.to_version - 1]

    def record_rollback(self, request: UseCaseRollbackRequest, release, actor: str) -> RollbackRecord:
        record = RollbackRecord(use_case_ref=request.use_case_ref, from_version=request.from_version,
                                to_version=request.to_version, approved_digest=release.kit_digest,
                                requested_by_ref=actor, requested_at=self.clock(), state="allowed-to-deploy")
        self.repository.insert(request.use_case_ref, ROLLBACK_KIND, rollback_key(record), record)
        LOGGER.info("onboarding.rollback", extra={"use_case": request.use_case_ref, "actor_ref": actor,
                                                  "from_version": request.from_version})
        return record


def rollback_key(record) -> str:
    return f"v{record.from_version}-to-v{record.to_version}"


def live_onboarding_router(access, service: LiveOnboarding) -> APIRouter:
    """GET /v1/execute/onboarding and POST /v1/execute/onboarding/{use_case_ref}/check-live (roll back is in
    executor_routes, next to Pause)."""
    router = APIRouter(tags=["Execute"])

    @router.get("/v1/execute/onboarding", response_model=list[OnboardingEntry])
    def onboarding(principal: Principal):
        principal.require("execute:read")
        refs = [ref for ref in service.use_cases() if access.permitted_scope(principal, "execute:read", ref)]
        return [entry for ref in refs if (entry := service.entry(ref)) is not None]

    @router.post("/v1/execute/onboarding/{use_case_ref}/check-live", response_model=LiveCheckResult)
    def check_live(use_case_ref: str, principal: Principal):
        access.authorize_scope(principal, "execute:read", use_case_ref)
        return service.check(use_case_ref, principal.identity.subject_key)

    return router


def live_onboarding_from_environment(state, onboarding, environ=None) -> LiveOnboarding:
    """The hosted wiring: AWS describes in the Console's region, the verified hub head, the registry and the feed."""
    from aigp_console_api.control_bundles import hub_pair
    from aigp_console_api.providers.aws.live_check import AwsLiveCheckReader
    from aigp_console_api.qualification import registry_from_environment

    explicit, environ = environ is not None, os.environ if environ is None else environ

    def hub():
        pair = hub_pair(environ)
        return pair[0] if pair else None

    try:
        registry = registry_from_environment(environ) if explicit else registry_from_environment()
    except RuntimeError as error:  # misconfigured registry: the registry check reads UNKNOWN
        LOGGER.warning("onboarding.registry_unconfigured", extra={"reason": str(error)})
        registry = None
    return LiveOnboarding(state, onboarding.repository, reader=AwsLiveCheckReader(region=environ.get("AWS_REGION")),
                          hub=hub, registry=registry, feed=getattr(onboarding, "consumer_projection_reader", None),
                          environ=environ)


__all__ = ["LIVE_CHECK_KIND", "ROLLBACK_KIND", "LiveOnboarding", "live_onboarding_from_environment",
           "live_onboarding_router"]
