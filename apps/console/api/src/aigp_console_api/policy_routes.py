"""Hub and spoke Gateway policy sets: the Executor's pause forbids (CTL-5). Use-case, hub and spoke settings go through the native settings run (settings_extension.Applier).

Every scope's set lands on the one shared Gateway policy engine, where forbid
wins over any permit and zero policies permit no tool. The engine is the
validation authority (``FAIL_ON_ANY_FINDINGS``; a policy naming a tool with no
Gateway target fails there, so targets come first, F5.2).

A write is an operation (202): the route checks native limits and records the
desired set as a ``gateway-policies`` job with its durable command, then applies
it with a bounded wait. The engine re-validates each changed policy for longer
than the 29 s API (``ensure_policies`` states the time), so reading the operation re-applies the same
set (``ensure_policies`` converges: an unchanged policy is only read) until every
policy is ACTIVE; then one ``commit_records`` writes the scope's set, its receipt and the finished
job together. A policy change publishes no bundle version (owner decision
2026-12-11): the set binds to the current head, so spokes keep resolving on the
same hub; the receipt's set digest traces it. A rollout of many policies is one call.
AWS errors pass through unchanged (H4).
"""

from __future__ import annotations

import hashlib
import json
import logging
import os
import re
import time
from collections.abc import Callable, Iterable, Mapping
from contextvars import ContextVar
from datetime import UTC, datetime, timedelta
from typing import Annotated, Any, Literal, Protocol

from botocore.exceptions import ClientError
from fastapi import APIRouter, Depends, HTTPException
from pydantic import Field

from aigp.core.gateway_policies import (
    GatewayPolicy,
    GatewayPolicySet,
    PolicyLanguage,
    check_engine_limits,
)
from aigp.shared.config.canonical import content_digest
from aigp.shared.contracts import ImmutableSchema
from aigp_console_api import gateway_binding
from aigp_console_api.auth import ConsolePrincipal, resolve_principal
from aigp_console_api.contracts import ConsoleJob, EvidenceProjection, JobState, utc_now

Principal = Annotated[ConsolePrincipal, Depends(resolve_principal)]
_SCOPE = Field(min_length=1, max_length=512)
# T10.11: every policy change says why; the reason is kept with the change's desired set (its command) and receipt.


# The whole engine wait of one request, however many operations it converges (pause + view settle timed out the
# 29 s ConsoleApiFunction, console.yaml Timeout, demo run-26 15 Nov); the rest of a validation converges on later reads.
_POLICY_WAIT_SECONDS = 5.0
# GetPolicy, CreatePolicy, UpdatePolicy and ListPolicies are 5 TPS per account, not adjustable (AgentCore quotas);
# a whole-scope converge read one GetPolicy per policy and throttled every pause/restore (r5-b 11 Dec); it now reads
# ListPolicies pages (100 policies each), and this retry stays as the safety net.
_THROTTLE_CODES = frozenset({"ThrottlingException", "TooManyRequestsException"})
_THROTTLE_ATTEMPTS, _THROTTLE_BUDGET_SECONDS, _THROTTLE_FIRST_DELAY = 3, 6.0, 1.0
_LIST_REUSE_SECONDS = 1.0  # the pause view reads the engine; a listing this fresh is reused (5 TPS per account)
LOGGER = logging.getLogger(__name__)
_REQUEST_DEADLINE: ContextVar[float | None] = ContextVar("aigp_policy_wait_deadline", default=None)


def _request_wait() -> float:
    """Seconds left of this request's engine wait; the first engine call of a request starts the budget."""
    deadline = _REQUEST_DEADLINE.get()
    if deadline is None:
        deadline = time.monotonic() + _POLICY_WAIT_SECONDS
        _REQUEST_DEADLINE.set(deadline)
    return min(_POLICY_WAIT_SECONDS, max(0.0, deadline - time.monotonic()))
# An operation still validating after this is failed (bounded); a new write of the same set converges it.
OPERATION_DEADLINE = timedelta(minutes=15)
OPERATION_KIND, OPERATION_COMMAND = "gateway-policies", "aigp.console.gateway-policies.requested"


# One named policy statement.
class PolicyText(ImmutableSchema):
    name: str = Field(min_length=1, max_length=48, pattern=r"^[A-Za-z][A-Za-z0-9_]*$")
    language: PolicyLanguage
    statement: str = Field(min_length=35, max_length=10_000)


def policy_digest(policy: GatewayPolicy | PolicyText) -> str:
    """The content a shadow test reviewed: language and statement (not the mode, not the bundle head)."""
    return "sha256:" + hashlib.sha256(f"{policy.language.value}\n{policy.statement}".encode()).hexdigest()


# The scope's policies, their digests and the engine mode.
class GatewayPolicyView(ImmutableSchema):
    scope_ref: str = _SCOPE
    head_version: int = Field(ge=1)
    # The profile's engine mode (hardening.toml policy_engine_mode); LOG_ONLY applies no decision.
    engine_mode: Literal["LOG_ONLY", "ENFORCE"]
    policies: tuple[GatewayPolicy, ...] = ()
    policy_digests: dict[str, str] = Field(default_factory=dict)  # name -> policy_digest (the reviewed text)
    pending_operation_ref: str | None = None  # a write still converging; read it before the next write


class GatewayPolicyOwners(ImmutableSchema):
    """Per policy name, the scope_ref whose recorded set holds it (hub, spoke or application-environment)."""

    owners: dict[str, str]


class GatewayPolicyOperation(ImmutableSchema):
    """One policy write: ``running`` until every policy is ACTIVE on the engine, then ``succeeded`` (committed)."""

    operation_ref: str
    scope_ref: str = _SCOPE
    state: JobState
    # Engine status by policy name while running (CREATING, UPDATING, ACTIVE, ...); all ACTIVE once succeeded.
    statuses: dict[str, str] = Field(default_factory=dict)
    head_version: int | None = None  # the scope's current head once succeeded
    failure: str | None = None


class GatewayPolicyEngine(Protocol):
    """Applies a policy set to the Gateway policy engine."""
    mode: str

    def apply(self, policies: tuple[GatewayPolicy, ...], *, wait_seconds: float,
              remove: tuple[str, ...] = ()) -> dict[str, str]:
        """Create or converge each policy and delete each ``remove`` name; return each policy's ARN by name. Raise
        ``PolicyNotActiveError`` while any is still validating or deleting, and the AWS error unchanged."""

    def listed(self, names: Iterable[str]) -> dict[str, dict]:
        """The engine's own ListPolicies entry (status, enforcementMode, definition) of each of ``names`` it holds,
        keyed by logical name; the AWS error unchanged."""


class AgentCorePolicyEngine:
    """The SDK ``ensure_policies`` adapter on the shared Gateway's engine."""

    _engine_id = gateway_binding.LiveId("AIGP_POLICY_ENGINE")

    def __init__(self, *, engine_arn: str, mode: str, region: str, client=None, sleep=time.sleep,
                 environ=None) -> None:
        self.mode, self._engine_id, self._region, self._client = mode, engine_arn.rsplit("/", 1)[1], region, client
        self._sleep, self._listing, self._binding_environ = sleep, None, environ  # _listing: (time, entries by name)

    def apply(self, policies, *, wait_seconds=_POLICY_WAIT_SECONDS, remove=()):
        """``_converge`` with a bounded retry of throttling only (attempts and a total time budget); every other
        AWS error, and the last throttle, is raised unchanged. A converge is idempotent, so a retry is safe."""
        self._listing = None  # a write changes what the engine lists
        return self._retrying(lambda: self._converge(policies, wait_seconds=wait_seconds, remove=remove))

    def listed(self, names):
        """ListPolicies pages (#813: 100 policies a call, 5 TPS per account), at most one listing per
        ``_LIST_REUSE_SECONDS`` per container, so a polled view adds about one call a second at most."""
        from aigp.governance.policies.backends.agentcore.control_plane import (
            _engine_scoped_policy_name,
            _listed_policies,
        )

        if self._listing is None or time.monotonic() - self._listing[0] >= _LIST_REUSE_SECONDS:
            listing = self._retrying(lambda: _listed_policies(self._client, self._engine_id, "list_policies"))
            self._listing = (time.monotonic(), listing)
        listing = self._listing[1]
        found = {name: listing.get(name) or listing.get(_engine_scoped_policy_name(name, self._engine_id))
                 for name in names}
        return {name: entry for name, entry in found.items() if entry is not None}

    def _retrying(self, call):
        if self._client is None:  # one client per engine, so its adaptive retry bucket learns across requests
            from aigp.governance.policies.backends.agentcore.control_plane import (
                agentcore_client,
            )

            self._client = agentcore_client(self._region)
        started, delay = time.monotonic(), _THROTTLE_FIRST_DELAY
        for attempt in range(1, _THROTTLE_ATTEMPTS + 1):
            try:
                return call()
            except ClientError as error:
                code = error.response.get("Error", {}).get("Code")
                spent = time.monotonic() - started
                if (code not in _THROTTLE_CODES or attempt == _THROTTLE_ATTEMPTS
                        or spent + delay > _THROTTLE_BUDGET_SECONDS):
                    raise
                LOGGER.warning("AgentCore Policy throttled; retrying", extra={
                    "event": "aigp.gateway_policies.throttle_retry", "aws_error_code": code, "attempt": attempt,
                    "delay_seconds": delay, "request_id": error.response.get("ResponseMetadata", {}).get("RequestId")})
                self._sleep(delay)
                delay *= 2
        raise AssertionError("unreachable")  # the loop returns or raises

    def _converge(self, policies, *, wait_seconds, remove):
        from aigp.governance.policies.backends.agentcore.control_plane import (
            PolicyNotActiveError,
            delete_policies,
            ensure_policies,
        )
        from aigp.governance.policies.contracts import (
            CedarPolicySpec,
            DogwoodPolicySpec,
            PolicyEnforcementMode,
            PolicyValidationMode,
        )

        # A pause forbid is meant to deny every call of its clients, so the native "Overly Restrictive" finding is
        # its purpose, not a defect (CREATE_FAILED live 15 Nov); every other policy keeps FAIL_ON_ANY_FINDINGS.
        specs = [(CedarPolicySpec if item.language is PolicyLanguage.CEDAR else DogwoodPolicySpec)(
            name=item.name, statement=item.statement,
            enforcement_mode=PolicyEnforcementMode(item.enforcement_mode),
            **({"validation_mode": PolicyValidationMode.IGNORE_ALL_FINDINGS} if is_pause_forbid(item) else {}))
            for item in policies]
        results = ensure_policies(policy_engine_id=self._engine_id, policies=specs, region=self._region,
                                  client=self._client, wait_seconds=wait_seconds)
        if remove and (deleting := delete_policies(policy_engine_id=self._engine_id, names=remove,
                                                   region=self._region, client=self._client)):
            # Delete is asynchronous: the next read of the operation re-checks until the engine lists none of them.
            raise PolicyNotActiveError(f"still deleting: {deleting}",
                                       [*results, *({"name": name, "status": status} for name, status in deleting.items())])
        return {item.name: str(result.get("policyArn", "")) for item, result in zip(policies, results, strict=True)}


PAUSE_PREFIX = "pause_"


def is_pause_forbid(policy: PolicyText) -> bool:
    """An Executor pause, revoke or disable forbid (``pause_forbid_policy``)."""
    return policy.name.startswith(PAUSE_PREFIX) and policy.statement.startswith("forbid")


def _permit_name(tool: str, prefix: str = "permit_") -> str:
    """``<prefix><tool>`` within the 48-character PolicyText cap; a longer name keeps a prefix and a stable digest."""
    name = prefix + re.sub(r"[^A-Za-z0-9]", "_", tool)
    if len(name) <= 48:
        return name
    return f"{name[:37]}_{hashlib.sha256(tool.encode()).hexdigest()[:10]}"


# Gateway Cedar action names by target type (policy-scope.html "Action names by target type"): an MCP tool is
# <target>___<tool> and an AgentCore Runtime target <target>___POST:/invocations. A model route is permitted as its
# target's action group (policy-scope.html "Multiple actions": ``action in AgentCore::Action::"<TargetName>"``), so no
# per-operation path string is guessed (blueprints/governance/policies/BEST_PRACTICES.md: action groups for inference).
RUNTIME_ACTION = "POST:/invocations"


def pause_name(routing_scope: str, target_ref: str) -> str:
    """The forbid's name on the active engine (native_settings.engine_name), so two engines never share one."""
    from aigp_console_api.native_settings import engine_name

    engine_id = gateway_binding.value(None, "AIGP_POLICY_ENGINE").partition(" ")[2].rsplit("/", 1)[-1]
    return engine_name(_permit_name(f"{routing_scope}:{target_ref}", PAUSE_PREFIX), engine_id)


def _cedar_datetime(value: datetime) -> str:
    return f'datetime("{value.astimezone(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")}")'


def pause_forbid_policy(gateway: Mapping[str, Any], *, routing_scope: str, target_ref: str,
                        expires_at: datetime) -> PolicyText:
    """DR18: the Cedar forbid of an Executor pause, credential revoke (``*``: every action of the use case's clients)
    or route disable (``target_ref``: that one route), until ``expires_at`` (``context.system.now``,
    example-policies-time-based.html). The clients are matched on the ``client_id`` claim tag, which a Cognito access
    token carries for the user and the machine hop alike, so the binding client and its agent client are both
    stopped. A forbid wins over every permit. ``gateway`` is the approved configuration's ``shared_gateway``."""
    clients = [item for item in gateway.get("clients") or () if item["scope_ref"] == routing_scope]
    if not clients:
        raise ValueError(f"no approved Gateway client is in {routing_scope}")
    arn = gateway_binding.value(None, "AIGP_GATEWAY_ARN") or gateway["gateway_arn"]  # the active Gateway first
    if not re.fullmatch(r"arn:aws[a-z-]*:bedrock-agentcore:[a-z0-9-]+:\d{12}:gateway/[A-Za-z0-9_-]+", arn):
        raise ValueError("the approved configuration's gateway_arn is not a Gateway ARN")
    ids = sorted({client_id for client in clients for client_id in
                  (client["client_id"], (client.get("agent_client") or {}).get("client_id")) if client_id})
    if target_ref == "*":
        action = "action"  # any action: the scope is a type check on the resource (policy-scope.html)
    else:
        route = next((tool for client in clients for tool in client["tools"] if tool["name"] == target_ref), None)
        if route is None:
            raise ValueError(f"{target_ref!r} is not an approved route of {routing_scope}")
        kind = route.get("route_kind", "tool")
        action = (f'action == AgentCore::Action::"{route["name"]}"' if kind == "tool" else
                  f'action == AgentCore::Action::"{route["target_id"]}___{RUNTIME_ACTION}"' if kind == "a2a" else
                  f'action in AgentCore::Action::"{route["target_id"]}"')  # a model route: its target's action group
    # Always the one Gateway: a type-only resource makes it an admin-scope policy (ManageAdminPolicy, live 15 Nov).
    resource = f'resource == AgentCore::Gateway::"{arn}"'
    matched = " || ".join(f'principal.getTag("client_id") == {json.dumps(item)}' for item in ids)
    statement = (
        "forbid (\n"
        "    principal,\n"
        f"    {action},\n"
        f"    {resource}\n"
        ")\n"
        "when {\n"
        f"    context.system.now < {_cedar_datetime(expires_at)} &&\n"
        '    principal.hasTag("client_id") &&\n'
        f"    ({matched})\n"
        "};")
    return PolicyText(name=pause_name(routing_scope, target_ref), language=PolicyLanguage.CEDAR,
                      statement=statement)


_EXPIRY = re.compile(r'context\.system\.now < datetime\("([0-9:TZ-]+)"\)')


def _may_enforce(entry: Mapping[str, Any], now: datetime) -> bool:
    """False only when a ListPolicies entry provably denies nothing; any other status (validating, UPDATE_FAILED with
    the old version still live, unknown) may still enforce."""
    status, mode = entry.get("status"), entry.get("enforcementMode")
    if status == "CREATE_FAILED":
        return False  # never created, so never enforced
    if status != "ACTIVE":
        return True
    if mode != "ACTIVE":
        return False
    expiry = _EXPIRY.search(str((entry.get("definition") or {}).get("cedar", {}).get("statement", "")))
    return expiry is None or datetime.strptime(expiry[1], "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=UTC) > now


class PauseForbids:
    """The Executor's pause, revoke and disable as Cedar forbids on the shared engine (DR18, owner decision
    2026-11-14): published ACTIVE at once, since a forbid only removes access; restore sets the forbid LOG_ONLY with
    an expiry in the past (the engine has no delete in this path). The forbid lives in the scope that holds the
    clients' permits."""

    def __init__(self, service: GatewayPolicyService, gateway, clock=None) -> None:
        self._service, self._gateway = service, gateway  # gateway(): the approved configuration's shared_gateway
        self._clock = clock or (lambda: datetime.now(UTC))

    def apply(self, *, routing_scope: str, target_ref: str, expires_at: datetime, actor: str) -> str:
        """Apply the pause forbid and return its operation ref; 409 when the engine is LOG_ONLY."""
        if self._service.engine_mode() != "ENFORCE":
            raise HTTPException(409, "The Gateway policy engine is LOG_ONLY, so a forbid applies no decision; "
                                     "nothing was paused.")
        policy = self._policy(routing_scope, target_ref, expires_at)
        return self._service.emergency(self._scope(policy), policy, active=True, actor=actor).operation_ref

    def lift(self, *, routing_scope: str, target_ref: str, actor: str) -> str | None:
        """Lift the pause forbid and return its operation ref; None when no forbid was applied."""
        policy = self._policy(routing_scope, target_ref, self._clock() - timedelta(seconds=1))
        # A pause still applying is not in the committed set yet: lifting "nothing" would leave it to land ACTIVE
        # after the restore (demo run-24, 15 Nov). Settle it first; refuse while it is still running.
        mode, latest = self._service.forbid_state(policy.name)
        if latest is not None and latest.state is JobState.RUNNING:
            raise HTTPException(409, {"message": "The pause forbid is still being applied; retry the restore once "
                                                 "its operation settles.", "operation_ref": latest.operation_ref})
        scope = self._service.scope_of(policy.name)
        if scope is None:
            return None  # never paused through a forbid (or its pause failed): nothing to lift
        return self._service.emergency(scope, policy, active=False, actor=actor).operation_ref

    def state(self, *, routing_scope: str, target_ref: str) -> tuple[str | None, GatewayPolicyOperation | None]:
        """The committed mode of the target's forbid (ACTIVE, LOG_ONLY or None) and its latest operation."""
        name = pause_forbid_policy(self._gateway(), routing_scope=routing_scope, target_ref=target_ref,
                                   expires_at=self._clock()).name
        return self._service.forbid_state(name)

    def engine_active(self, *, routing_scope: str) -> tuple[str, ...]:
        """Every target of ``routing_scope`` ("*" and each approved route) whose forbid the engine itself may still
        enforce, whatever the committed set or the override record says (demo r5-c 11 Dec: a lost update re-armed the
        ``*`` forbid ACTIVE under a RESTORE record and the view showed nothing blocking). Fail closed: only an ACTIVE
        LOG_ONLY entry, a CREATE_FAILED one, or an ACTIVE one past its expiry holds nothing."""
        return tuple(sorted(self.engine_state(routing_scope=routing_scope)))

    def engine_state(self, *, routing_scope: str) -> dict[str, dict[str, str | None]]:
        """``engine_active``'s targets with their ListPolicies ``status`` and ``mode`` (enforcementMode), so a reader
        tells a forbid UPDATING towards LOG_ONLY (a restore settling, demo r5-d 11 Dec) from one ACTIVE and enforcing."""
        clients = [item for item in self._gateway().get("clients") or () if item["scope_ref"] == routing_scope]
        targets = {"*", *(tool["name"] for client in clients for tool in client["tools"])}
        names = {pause_name(routing_scope, target): target for target in targets}
        listed = self._service.engine_policies(tuple(names))
        return {names[name]: {"status": entry.get("status"), "mode": entry.get("enforcementMode")}
                for name, entry in sorted(listed.items()) if _may_enforce(entry, self._clock())}

    def _policy(self, routing_scope, target_ref, expires_at) -> PolicyText:
        try:
            return pause_forbid_policy(self._gateway(), routing_scope=routing_scope, target_ref=target_ref,
                                       expires_at=expires_at)
        except ValueError as error:
            raise HTTPException(422, str(error)) from None

    def _scope(self, policy: PolicyText) -> str:
        if owner := self._service.scope_of(policy.name):
            return owner
        clients = set(re.findall(r'== "([A-Za-z0-9]+)"', policy.statement))
        scopes = self._service.scopes_naming(clients)
        if len(scopes) != 1:
            raise HTTPException(409, "The paused clients' permits are in "
                                     f"{len(scopes)} policy scopes, so the forbid has no single home: {scopes}")
        return scopes[0]


def pause_forbids_from_environment(service: GatewayPolicyService, environ=None) -> PauseForbids | None:
    """None without a Gateway policy engine (local development records the override only)."""
    if not service.configured():
        return None

    def gateway():
        from aigp_console_api.providers.aws.platform_onboarding import load_configuration

        shared = load_configuration(environ=environ).shared_gateway
        if shared is None:
            raise HTTPException(503, "The approved configuration has no shared Gateway; nothing was paused.")
        return shared.model_dump(mode="json")

    return PauseForbids(service, gateway)


def policy_engine_from_environment(environ=None) -> GatewayPolicyEngine | None:
    """``AIGP_POLICY_ENGINE`` is "<profile mode> <engine ARN>"; no ARN publishes no Gateway policy."""
    environ = os.environ if environ is None else environ
    mode, _, arn = gateway_binding.value(environ, "AIGP_POLICY_ENGINE").partition(" ")
    if not arn:
        return None
    if mode not in {"LOG_ONLY", "ENFORCE"} or not environ.get("AWS_REGION"):
        raise RuntimeError("AIGP_POLICY_ENGINE needs the profile mode (LOG_ONLY or ENFORCE) and AWS_REGION")
    return AgentCorePolicyEngine(engine_arn=arn, mode=mode, region=environ["AWS_REGION"], environ=environ)


def policy_service_from_environment(state, environ=None) -> GatewayPolicyService:
    """The policy service wired from the environment."""
    from aigp_console_api.control_bundles import publisher_from_environment
    from aigp_console_api.use_case_registry import RecordReader

    # The same key rule as main.py's publisher: the platform key plus the registry records' keys (T8.5b).
    return GatewayPolicyService(state, engine=policy_engine_from_environment(environ),
                                publisher=publisher_from_environment(environ, record_keys=RecordReader(state).key_arns))


def _aws_error(error) -> HTTPException:
    """Pass an AWS refusal through unchanged with its request ID."""
    response = getattr(error, "response", {})
    if not isinstance(error, ClientError):  # ensure_policies raises ValueError with the native statusReasons
        return HTTPException(422, str(error))
    details = response.get("Error", {})
    metadata = response.get("ResponseMetadata", {})
    return HTTPException(metadata.get("HTTPStatusCode", 502), {
        "aws_error_code": details.get("Code"), "message": details.get("Message"),
        "request_id": metadata.get("RequestId")})


class GatewayPolicyService:
    """Records and converges a scope's Gateway policy set (Executor pause forbids)."""
    def __init__(self, state, *, engine: GatewayPolicyEngine | None, publisher) -> None:
        self._state, self._engine, self._publisher = state, engine, publisher

    def view(self, scope_ref: str) -> GatewayPolicyView:
        """The scope's policy view, or 404 without a published bundle."""
        head = self._state.control_bundle_heads.get(scope_ref)
        if head is None:
            raise HTTPException(404, "This scope has no published control bundle.")
        current = self._state.gateway_policy_sets.get(scope_ref)
        policies = current.policies if current else ()
        pending = self._pending(scope_ref)
        return GatewayPolicyView(scope_ref=scope_ref, head_version=head.version, engine_mode=self._ready().mode,
                                 policies=policies, policy_digests={item.name: policy_digest(item) for item in policies},
                                 pending_operation_ref=pending.job_ref if pending else None)

    def configured(self) -> bool:
        """Whether an engine and a publisher are wired."""
        return self._engine is not None and self._publisher is not None

    def engine_mode(self) -> str:
        """The engine's mode (ENFORCE or LOG_ONLY)."""
        return self._ready().mode

    def scope_of(self, name: str) -> str | None:
        """The scope whose set holds a policy of that name (a name belongs to one scope on the shared engine)."""
        return next((scope for scope, value in self._state.gateway_policy_sets.items()
                     if any(item.name == name for item in value.policies)), None)

    def forbid_state(self, name: str) -> tuple[str | None, GatewayPolicyOperation | None]:
        """The committed enforcement mode of policy ``name`` (None when no set holds it) and the view of the newest
        operation that writes it, converged first so a write nobody re-read cannot stay RUNNING forever."""
        jobs = [job for job in self._state.jobs.values() if job.kind == OPERATION_KIND and name in self._names(job)]
        latest = max(jobs, key=lambda job: job.created_at, default=None)
        view = self._converge(latest) if latest is not None else None
        scope = self.scope_of(name)
        mode = self._current(scope)[name].enforcement_mode if scope else None
        return mode, view

    def engine_policies(self, names: tuple[str, ...]) -> dict[str, dict]:
        """The engine's own entries of ``names`` (ListPolicies); an AWS refusal passes through, so a view that cannot
        read the engine answers an error instead of "nothing blocking"."""
        try:
            return self._ready().listed(names)
        except ClientError as error:
            raise _aws_error(error) from None

    def _names(self, job) -> set[str]:
        command = self._state.worker_documents.get("command:" + job.job_ref)
        return {item["name"] for item in command.attributes["detail"]["policies"]} if command else set()

    def owners(self, readable: Callable[[str], bool]) -> GatewayPolicyOwners:
        """Every recorded policy name and its owning scope, for the scopes ``readable`` admits."""
        return GatewayPolicyOwners(owners={item.name: scope for scope, value in self._state.gateway_policy_sets.items()
                                           if readable(scope) for item in value.policies})

    def scopes_naming(self, client_ids: set[str]) -> list[str]:
        """The scopes with a permit naming any of ``client_ids`` (as a quoted principal ID or claim value)."""
        return sorted(scope for scope, value in self._state.gateway_policy_sets.items()
                      if any(item.statement.startswith("permit") and any(f'"{client}"' in item.statement
                                                                         for client in client_ids)
                             for item in value.policies))

    def emergency(self, scope_ref: str, policy: PolicyText, *, active: bool,
                  actor: str = "actor:unknown") -> GatewayPolicyOperation:
        """Publish one forbid in its final mode: ACTIVE at once for a pause (a forbid only removes access, so no
        shadow test; owner decision 2026-11-14), LOG_ONLY for its restore. Every other policy is kept as it is."""
        if not policy.statement.startswith("forbid"):
            raise HTTPException(422, "Only a forbid skips the shadow test.")
        with self._state.lock:
            head = self._state.control_bundle_heads.get(scope_ref)
            if head is None:
                raise HTTPException(409, "Enforce a Control profile for this scope before publishing policies.")
            updated = self._settled(scope_ref)
            updated[policy.name] = GatewayPolicy(
                **policy.model_dump(), enforcement_mode="ACTIVE" if active else "LOG_ONLY",
                shadow_tested_version=head.version if active else None)
            return self._submit(scope_ref, tuple(updated.values()), actor,
                                f"Executor {'pause' if active else 'restore'}: {policy.name}")

    def _ready(self) -> GatewayPolicyEngine:
        if self._engine is None or self._publisher is None:
            raise HTTPException(503, "No Gateway policy engine or bundle publisher is configured for this Console.")
        return self._engine


    def operation(self, scope_ref: str, operation_ref: str) -> GatewayPolicyOperation:
        """Read one write; a running one is re-applied (bounded wait) and commits once every policy is ACTIVE."""
        job = self._state.jobs.get(operation_ref)
        if job is None or job.kind != OPERATION_KIND or job.scope_ref != scope_ref:
            raise HTTPException(404, "This scope has no policy operation with that reference.")
        return self._converge(job)


    def _current(self, scope_ref) -> dict[str, GatewayPolicy]:
        current = self._state.gateway_policy_sets.get(scope_ref)
        return {item.name: item for item in current.policies} if current else {}

    def _settled(self, scope_ref) -> dict[str, GatewayPolicy]:
        """The committed set once no earlier write is still converging. A desired set built from the committed set
        before the pending write commits re-publishes what that write changed (demo r5-c 11 Dec: a route disable,
        submitted while the ``*`` restore was still RUNNING, re-sent the ``*`` forbid ACTIVE until its expiry)."""
        # Converge a write nobody re-read (demo 15 Nov: a RUNNING pause blocked every later pause with 409).
        if (pending := self._pending(scope_ref)) and self._converge(pending).state is JobState.RUNNING:
            raise HTTPException(409, {"message": "A policy operation for this scope is still converging; read it "
                                                 "until it finishes, then retry.",
                                      "operation_ref": pending.job_ref})
        return self._current(scope_ref)

    def _pending(self, scope_ref) -> ConsoleJob | None:
        return next((job for job in self._state.jobs.values() if job.kind == OPERATION_KIND
                     and job.scope_ref == scope_ref and job.state is JobState.RUNNING), None)

    def _check(self, scope_ref, policies) -> None:
        others = [item for key, value in self._state.gateway_policy_sets.items() if key != scope_ref
                  for item in value.policies]
        # One engine for every scope: a name belongs to one scope, so a spoke cannot redefine a hub rule.
        if taken := sorted({item.name for item in others} & {item.name for item in policies}):
            raise HTTPException(409, f"Another scope owns these policy names on the shared engine: {taken}")
        try:
            check_engine_limits((*others, *policies))
        except ValueError as error:
            raise HTTPException(422, str(error)) from error
        from aigp_console_api.enterprise import assert_control_change_available

        assert_control_change_available(self._state, scope_ref)

    def _submit(self, scope_ref, policies, actor, reason) -> GatewayPolicyOperation:
        """Record the desired set as a running operation (no engine call yet), then apply it once."""
        from uuid import uuid4

        from aigp_console_api.work import command_record, commit_records, initial_events

        self._ready()
        if self._pending(scope_ref):  # every caller builds ``policies`` from ``_settled``, under the same lock
            raise AssertionError("a policy write was built while an earlier one was still converging")
        self._check(scope_ref, policies)
        now = utc_now()
        job = ConsoleJob(job_ref=f"job:{uuid4()}", kind=OPERATION_KIND, state=JobState.RUNNING,
                         requested_by_ref=actor, scope_ref=scope_ref, journey_ref=f"journey:{uuid4()}",
                         created_at=now, updated_at=now)
        commit_records(self._state, (
            ("jobs", job.job_ref, job, None),
            ("job_events", job.job_ref, initial_events(job, "Gateway policy change submitted."), None),
            command_record(job, OPERATION_COMMAND, {
                "scope_ref": scope_ref, "reason": reason,
                "policies": [item.model_dump(mode="json") for item in policies]}),
        ))
        return self._converge(job, refuse=True)

    def _converge(self, job: ConsoleJob, *, refuse: bool = False) -> GatewayPolicyOperation:
        from aigp.governance.policies.backends.agentcore.control_plane import (
            PolicyNotActiveError,
        )

        if job.state is not JobState.RUNNING:
            return self._operation_view(job)
        if utc_now() - job.created_at > OPERATION_DEADLINE:
            return self._finish(job, f"Not committed within {OPERATION_DEADLINE}. Re-publish to retry.")
        command = self._state.worker_documents.get("command:" + job.job_ref)
        policies = tuple(GatewayPolicy.model_validate(item) for item in command.attributes["detail"]["policies"])
        # A name in the committed set and not in the desired one is a removal.
        before = self._current(job.scope_ref)
        removed = tuple(sorted(set(before) - {item.name for item in policies}))
        try:
            arns = self._ready().apply(policies, wait_seconds=_request_wait(), remove=removed)
        except PolicyNotActiveError as error:  # still validating or deleting: not a refusal, the next read converges
            statuses = {item.name: str(result.get("status") or "")
                        for item, result in zip(policies, error.results, strict=False)}
            statuses |= {item["name"]: str(item["status"]) for item in error.results[len(policies):]}
            return self._operation_view(job, statuses)
        except (ClientError, ValueError) as error:  # the AWS code or native CREATE_FAILED reasons, unchanged
            refusal = _aws_error(error)
            failed = self._finish(job, refusal.detail if isinstance(refusal.detail, str) else json.dumps(refusal.detail))
            if refuse:  # the submitting call answers with the refusal itself (the job records it as failed)
                raise refusal from error
            return failed
        with self._state.lock:
            try:
                self._check(job.scope_ref, policies)
            except HTTPException as error:
                return self._finish(job, str(error.detail))
            done = self._done(job, None)
            if policies == tuple(self._current(job.scope_ref).values()):  # nothing changed: nothing to commit
                return self._commit_job(job, done, ())
            from aigp_console_api.enterprise import governance_fence_record

            # Owner decision 11 Dec: a policy-only change publishes no bundle version, so spokes keep resolving on
            # the same hub (a pause moved hub:demo@85 to @86 and quarantined every spoke's clients). The set binds to
            # the current head and the receipt carries its digest; the next real publish signs the set in.
            head = self._state.control_bundle_heads[job.scope_ref]
            current = self._state.gateway_policy_sets.get(job.scope_ref)
            policy_set = GatewayPolicySet(bundle_ref=head.bundle_ref, bundle_digest=head.bundle_digest,
                                          policies=policies)
            receipt = self._receipt(job, command.attributes["detail"].get("reason"), before, policy_set, removed,
                                    arns, head)
            # The fence CAS orders writers and the job CAS commits once; the set carries no version (document 0).
            return self._commit_job(job, done, (
                governance_fence_record(self._state, job.scope_ref),
                ("gateway_policy_sets", job.scope_ref, policy_set, 0 if current else None),
                ("evidence", receipt.evidence_ref, receipt, None)))

    def _receipt(self, job, reason, before, policy_set, removed, arns, head) -> EvidenceProjection:
        """T10.11: the evidence of one committed change: before and after set (name -> mode), the engine policy ARNs,
        the removed names, the engine mode, the approver and the reason. A policy change has no bundle version of its
        own, so the receipt names the head it applied on and the committed set's digest (its trace)."""
        now = utc_now()
        policies = policy_set.policies
        return EvidenceProjection(
            evidence_ref=f"gateway-policies:{job.scope_ref}:{job.job_ref}", journey_ref=job.journey_ref,
            category="gateway-policy-change", outcome="passed", producer="control:gateway-policies", observed_at=now,
            attributes={"scope_ref": job.scope_ref, "operation_ref": job.job_ref, "reason": reason,
                        "approver": job.requested_by_ref, "engine_mode": self._ready().mode,
                        "before": {name: item.enforcement_mode for name, item in before.items()},
                        "after": {item.name: item.enforcement_mode for item in policies},
                        "removed": list(removed), "policy_arns": arns,
                        "bundle_ref": head.bundle_ref, "head_version": head.version,
                        "policy_set_digest": content_digest(policy_set.model_dump(mode="json"))})

    def _done(self, job, failure):
        return job.model_copy(update={"state": JobState.FAILED if failure else JobState.SUCCEEDED,
                                      "version": job.version + 1, "progress": 100, "updated_at": utc_now(),
                                      "terminal_outcome": failure or "succeeded"})

    def _finish(self, job, failure) -> GatewayPolicyOperation:
        return self._commit_job(job, self._done(job, failure), ())

    def _commit_job(self, job, done, records) -> GatewayPolicyOperation:
        from aigp_console_api.work import commit_records, record_event

        try:
            commit_records(self._state, (*records, ("jobs", job.job_ref, done, job.version)))
        except HTTPException as error:
            if error.status_code != 409:
                raise
            return self._operation_view(self._state.jobs[job.job_ref])  # a concurrent read finished it first
        record_event(self._state, done, "Gateway policies committed." if done.state is JobState.SUCCEEDED
                     else f"Gateway policy change failed: {done.terminal_outcome}")
        return self._operation_view(done)

    def _operation_view(self, job, statuses=None) -> GatewayPolicyOperation:
        succeeded = job.state is JobState.SUCCEEDED
        if succeeded:
            command = self._state.worker_documents["command:" + job.job_ref]
            statuses = {item["name"]: "ACTIVE" for item in command.attributes["detail"]["policies"]}
        head = self._state.control_bundle_heads.get(job.scope_ref)
        return GatewayPolicyOperation(
            operation_ref=job.job_ref, scope_ref=job.scope_ref, state=job.state, statuses=statuses or {},
            head_version=head.version if succeeded and head else None,
            failure=job.terminal_outcome if job.state is JobState.FAILED else None)


def gateway_policy_router(authorize_scope, service: GatewayPolicyService) -> APIRouter:
    """The route that reads Gateway policy owners (the native settings run writes the policies)."""
    router = APIRouter(tags=["Gateway policies"])

    @router.get("/v1/control/policies/owners", response_model=GatewayPolicyOwners)
    def read_policy_owners(principal: Principal):
        def readable(scope_ref: str) -> bool:
            try:
                authorize_scope(principal, "control:read", scope_ref)
            except HTTPException as error:
                if error.status_code != 403:
                    raise
                return False
            return True
        return service.owners(readable)

    return router


__all__ = [
    "AgentCorePolicyEngine",
    "GatewayPolicyEngine",
    "GatewayPolicyOperation",
    "GatewayPolicyOwners",
    "GatewayPolicyService",
    "GatewayPolicyView",
    "PolicyText",
    "PauseForbids",
    "gateway_policy_router",
    "pause_forbid_policy",
    "pause_forbids_from_environment",
    "policy_digest",
    "policy_engine_from_environment",
    "policy_service_from_environment",
]
