"""Native settings (lane P5): render hub, spoke and use-case settings into Cedar and Gateway rate limits (T09), as a
digest-addressed settings artifact (T10), with the Build preview and "Controls that apply" (B2, B3), Control's check
of both artifacts (B4), one approval audit record naming both digests (B5) and the effective-settings projection (A1).

Everything here is deterministic: same inputs, same bytes, same digest. Policy names are ``aigp_<level>_...``
(AgentCore policy names allow letters, digits and ``_`` only, 48 characters). Every rule names the one Gateway ARN
(``AIGP_GATEWAY_ARN``); per-client rules key on ``AgentCore::OAuthUser::"<client_id>"`` (Cognito M2M ``sub`` equals
``client_id``). The renderer refuses a use case without its owner-created client ID (fail closed).
"""
from __future__ import annotations

import hashlib
import json
import os
import re
from collections.abc import Mapping
from decimal import Decimal

from aigp.shared.config.canonical import content_digest
from aigp_console_api import gateway_binding, registry_visibility
from aigp_console_api import native_model_routes as model_routes
from aigp_console_api.build_review import RuleStatus
from aigp_console_api.contracts import utc_now
from aigp_console_api.control_sets import (
    ASSISTANT_RPM,
    ASSISTANT_TPM,
    BUDGET_FIELD,
    CONTENT_FILTER,
    GUARDRAILS_ON,
    HUB,
    HUB_TPM,
    MAX_TOKENS,
    MODELS,
    PROMPT_ATTACK,
    REQUEST_LIMIT_FIELDS,
    RPM,
    TOOL_CALLS_PER_MINUTE,
    TOOLS,
    TPM,
    heads,
)
from aigp_console_api.native_contracts import (
    BuildNeeds,
    BuildPreview,
    CedarPolicySpec,
    ControlConflict,
    EffectiveSettings,
    GatewayTargetSpec,
    HubModelRoute,
    NativeApproval,
    NativeCandidateCheck,
    NativeCheckRow,
    NativeSettingsRead,
    PolicyEnforcementMode,
    RateLimitEntry,
    RateLimitMetric,
    RateLimitSpec,
    RequestLimits,
    RequestLimitsDocument,
    SettingsChangeArtifact,
    UseCaseStackArtifactRef,
)
from aigp_console_api.native_stack_checks import observability_findings
from aigp_console_api.onboarding_contracts import LiveCheckOutcome
from aigp_console_api.spokes import resolve_control_layers, tightens
from aigp_console_api.use_case_registry import record_for

# Control-set fields the renderer reads (generic field -> value sets, tighten-only by ``spokes.tightens``).
GUARDRAIL_FIELDS = {PROMPT_ATTACK: ("PromptAttack", ("JAILBREAK", "PROMPT_INJECTION", "PROMPT_LEAKAGE")),
                    CONTENT_FILTER: ("ContentFilter", ("VIOLENCE", "HATE", "SEXUAL", "MISCONDUCT", "INSULTS"))}
CLIENT_KEY = "$.context.jwt.client_id"
# The Gateway's tool dimension, "<target>___<tool>", resolved on MCP tool calls only (gateway-rate-limits-dimensions.html).
TOOL_KEY = "toolName"
RATE_IDS = {"rpm": "rl-uc-rpm", "tpm": "rl-uc-tpm", "hub_tpm": "rl-hub-tpm",
            "assistant_rpm": "rl-assistant-rpm", "assistant_tpm": "rl-assistant-tpm", "tool_calls": "rl-tool-calls"}
GATEWAY_ARN = re.compile(r"^arn:aws[a-z-]*:bedrock-agentcore:[a-z0-9-]+:\d{12}:gateway/[A-Za-z0-9_-]+$")


class RenderRefused(ValueError):
    """The settings cannot be rendered (missing client ID, Gateway ARN or a malformed control value)."""


def gateway_arn(environ=None) -> str:
    value = gateway_binding.value(environ, "AIGP_GATEWAY_ARN")
    if not GATEWAY_ARN.fullmatch(value):
        raise RenderRefused("AIGP_GATEWAY_ARN is not set to the Gateway ARN; nothing can be rendered")
    return value


def policy_name(level: str, scope: str, part: str, engine_id: str = "") -> str:
    """``aigp_<level>_<scope>_<part>[_<engine tag>]`` within 48 characters; a longer name keeps a prefix and a stable
    digest. An approved artifact holds the untagged (logical) name; ``engine_id`` gives the name on that engine (the
    tag is its id's random suffix, gateway_binding.engine_tag), so two engines can hold the same scope's policies and
    an artifact approved before an engine swap still applies. An empty ``part`` is the scope's owned prefix."""
    tag = _engine_tag(engine_id) if part else ""
    name = re.sub(r"[^A-Za-z0-9_]", "_", f"aigp_{level.replace('-', '')}_{scope}_{part}".replace("__", "_")
                  + (f"_{tag}" if tag else ""))
    return name if len(name) <= 48 else f"{name[:37]}_{hashlib.sha256(name.encode()).hexdigest()[:10]}"


def _engine_tag(engine_id: str) -> str:
    return re.sub(r"[^a-z0-9]", "", engine_id.rsplit("-", 1)[-1].lower())[:10] if "-" in engine_id else ""


def engine_name(logical: str, engine_id: str) -> str:
    """A rendered (logical) policy name on ``engine_id``: the engine tag appended within the 48-character cap."""
    tag = _engine_tag(engine_id)
    if not tag:
        return logical
    name = f"{logical}_{tag}"
    return name if len(name) <= 48 else f"{name[:37]}_{hashlib.sha256(name.encode()).hexdigest()[:10]}"


_GATEWAY_RESOURCE = re.compile(r'AgentCore::Gateway::"arn:aws[a-z-]*:bedrock-agentcore:[a-z0-9-]+:\d{12}:gateway/[A-Za-z0-9_-]+"')


def bound(spec: CedarPolicySpec, *, engine_id: str, gateway_arn: str) -> CedarPolicySpec:
    """``spec`` as it lives on the active engine and Gateway: its engine name, and its resource the active Gateway
    (an approved artifact names the Gateway it was rendered for, so a settings re-run after a swap moves it)."""
    definition = _GATEWAY_RESOURCE.sub(f'AgentCore::Gateway::"{gateway_arn}"', spec.definition) if gateway_arn else (
        spec.definition)
    return spec.model_copy(update={"name": engine_name(spec.name, engine_id), "definition": definition})


def _actions(tools) -> str:
    return "[" + ", ".join(f"AgentCore::Action::{json.dumps(tool)}" for tool in sorted(tools)) + "]"


def _principals(clients) -> str:
    return "[" + ", ".join(f"AgentCore::OAuthUser::{json.dumps(item)}" for item in sorted(clients)) + "]"


def _head(effect: str, principal: str, action: str, arn: str) -> str:
    return f'{effect} (\n    {principal},\n    {action},\n    resource == AgentCore::Gateway::"{arn}"\n)'


def _number(value, field: str) -> int:
    if isinstance(value, bool) or not isinstance(value, int) or value < 1:
        raise RenderRefused(f"{field} must be a positive whole number, not {value!r}")
    return value


def level_policies(level: str, scope: str, controls: Mapping, arn: str, clients=()) -> tuple[CedarPolicySpec, ...]:
    """Hub and spoke forbids (they only tighten: forbid wins). A spoke's rules apply to its clients only."""
    if level == "spoke" and not clients:
        return ()  # a spoke with no client yet constrains nobody; rendering it would forbid everyone
    who = "principal" if level == "hub" else "principal is AgentCore::OAuthUser"
    scoped = "" if level == "hub" else f"{_principals(clients)}.contains(principal) && "
    out = []
    if (tools := controls.get(TOOLS)) is not None:
        if not isinstance(tools, list | tuple) or not tools:
            raise RenderRefused(f"{TOOLS} is a non-empty list of Gateway tool names")
        out.append(CedarPolicySpec(name=policy_name(level, scope, "catalog"), definition=(
            _head("forbid", who, "action", arn) + f"\nwhen {{ {scoped}!{_actions(tools)}.contains(action) }};")))
    # No max_tokens rule here: on every action the engine refuses it as overly restrictive (live, W5c). capped()
    # carries the hub and spoke max_tokens into each use case's forbid on its model route instead.
    if (cap := controls.get(MAX_TOKENS)) is not None:
        _number(cap, MAX_TOKENS)
    # models.allowed renders no Cedar here: a route target sees the use case's profile ARN as context.input.model, never
    # a model ID, so a model-ID forbid denied every route call. Build and Control gate the route's model instead
    # (conflicts and native_model_routes.check_row).
    return tuple(out)


# The model route is an Anthropic Messages target (native_model_routes): user text is a string or typed blocks
# (example-policies-guardrails.html "Screen the Messages API"). PromptAttack
# leaves out $.system (the use case's own prompt); a path that matches nothing contributes nothing.
ROUTE_INPUT = {PROMPT_ATTACK: ("$.messages[*].content", "$.messages[*].content[*].text"),
               CONTENT_FILTER: ("$.messages[*].content", "$.messages[*].content[*].text", "$.system")}


def _guard(effect: str, action: str, kind: str, categories, paths, threshold: str, arn: str) -> str:
    # Any caller of the action (the use case's client, the Console assistant): the head names no principal.
    # One line: a line break before .maxConfidenceScore() makes the engine fail every evaluation with "type error:
    # expected decimal, got record" (live probes, 29 Dec: same text on one line evaluates).
    return (_head(effect, "principal", action, arn) + f"\nwhen guardrails {{\n    BedrockGuardrails::{kind}("
            f"{json.dumps(list(categories))}, {paths}).maxConfidenceScore().greaterThan(decimal(\"{threshold}\"))\n}};")


def _guardrail_rules(scope: str, controls: Mapping, tools, field: str | None, route_target: str | None, arn: str):
    """guardrails.enabled true: per check, a forbid on the model route's input and, when Build names guardrail_input,
    a forbid on the tools' context.input.<field>. Off or unset: none. On with a threshold unset: refused (fail
    closed)."""
    enabled = controls.get(GUARDRAILS_ON)
    if enabled is not None and not isinstance(enabled, bool):
        raise RenderRefused(f"{GUARDRAILS_ON} is true or false")
    if not enabled:
        return ()
    rules = []
    for name, (kind, categories) in GUARDRAIL_FIELDS.items():
        threshold = controls.get(name)
        if threshold is None:
            raise RenderRefused(f"{GUARDRAILS_ON} is true but {name} is not set")
        if isinstance(threshold, bool) or not isinstance(threshold, int | float) or not 0 <= threshold <= 1:
            raise RenderRefused(f"{name} is a score between 0 and 1")
        score, part = f"{float(threshold):.1f}", kind.lower()
        if route_target:
            route = f"action in AgentCore::Action::{json.dumps(route_target)}"
            rules.append(CedarPolicySpec(name=policy_name("use-case", scope, f"guard_in_{part}"), definition=_guard(
                "forbid", route, kind, categories, json.dumps(list(ROUTE_INPUT[name])), score, arn)))
        if field is not None and tools:
            rules.append(CedarPolicySpec(name=policy_name("use-case", scope, f"guard_{part}"), definition=_guard(
                "forbid", f"action in {_actions(tools)}", kind, categories, f"[context.input.{field}]", score, arn)))
    return tuple(rules)


def with_digest(artifact: SettingsChangeArtifact) -> SettingsChangeArtifact:
    return artifact.model_copy(update={"digest": artifact_digest(artifact)})


def artifact_digest(artifact: SettingsChangeArtifact) -> str:
    """SHA-256 of the artifact's canonical JSON without its digest."""
    # An artifact without a model route keeps the digest it had before routes existed.
    return content_digest(artifact.model_dump(mode="json", exclude={"digest"} | (
        {"model_route"} if artifact.model_route is None else set()) | (
        {"request_limits"} if artifact.request_limits is None else set())))


def request_limits(controls: Mapping) -> RequestLimits | None:
    """The size interceptor's limits from the values in effect; None while a level above sets none of them. A value
    that is not a whole number in range is refused (fail closed)."""
    values = {name: controls.get(field) for name, field in REQUEST_LIMIT_FIELDS.items()}
    if all(value is None for value in values.values()):
        return None
    try:
        return RequestLimits(**values)
    except ValueError as error:
        raise RenderRefused(f"gateway.model_request.* is not a set of whole numbers in range: {error}") from error


def request_limits_document(state) -> RequestLimitsDocument:
    """The AppConfig limits profile, whole: ``*`` the hub's limits, then each use case client's in effect."""
    clients = {}
    if (hub := heads(state).get(HUB)) is not None and (limits := request_limits(hub.controls)) is not None:
        clients["*"] = limits
    for record in state.use_cases.values():
        client = record.use_case.gateway_client_id
        if client and (limits := request_limits(controls_in_effect(state, record))) is not None:
            clients[client] = limits
    return RequestLimitsDocument(clients=clients)


def _rate(name: str, client: str, metric: RateLimitMetric, limit: int) -> RateLimitSpec:
    return RateLimitSpec(name=name, dimension_keys=(CLIENT_KEY,), entries=(
        RateLimitEntry(values=(client,), metric=metric, limit=limit, period_seconds=60),))


def assistant_client(environ=None) -> str | None:
    """The Console assistant's Gateway caller: the Console sign-in client (the first AIGP_CONSOLE_JWT_AUDIENCE
    value, as console.yaml's ConsoleClientId output), whose user tokens the assistant sends to the Gateway."""
    value = ((os.environ if environ is None else environ).get("AIGP_CONSOLE_JWT_AUDIENCE") or "").split(",")[0]
    return value.strip() or None


def assistant_rates(controls: Mapping, client: str | None) -> tuple[RateLimitSpec, ...]:
    """The assistant client's entries from the hub's rate.assistant_rpm and rate.assistant_tpm (hub-only fields). They
    ride on every use case's settings artifact, so the same settings run writes them (UpdateGatewayRateLimit, no
    redeploy); unset fields render none. A field set without the Console client fails closed."""
    fields = [(key, field, metric) for key, field, metric in (
        ("assistant_rpm", ASSISTANT_RPM, RateLimitMetric.REQUESTS),
        ("assistant_tpm", ASSISTANT_TPM, RateLimitMetric.TOKENS)) if controls.get(field) is not None]
    if fields and not client:
        raise RenderRefused("rate.assistant_* is set but AIGP_CONSOLE_JWT_AUDIENCE names no Console client")
    return tuple(_rate(RATE_IDS[key], client, metric, _number(controls[field], field)) for key, field, metric in fields)


def tool_call_rates(controls: Mapping, client_id: str) -> tuple[RateLimitSpec, ...]:
    """rate.tool_calls_per_minute in effect: one entry (client, "*") keyed on (client_id, toolName), so each tool the
    client calls gets its own bucket at that rate (a "*" value is a per-value bucket, gateway-rate-limits-dimensions
    .html). Unset: none (the hub seeds a default)."""
    if (limit := controls.get(TOOL_CALLS_PER_MINUTE)) is None:
        return ()
    return (RateLimitSpec(name=RATE_IDS["tool_calls"], dimension_keys=(CLIENT_KEY, TOOL_KEY), entries=(RateLimitEntry(
        values=(client_id, "*"), metric=RateLimitMetric.REQUESTS, limit=_number(limit, TOOL_CALLS_PER_MINUTE),
        period_seconds=60),)),)


def render_use_case(use_case_ref: str, client_id: str, needs: BuildNeeds, controls: Mapping,
                    arn: str, route: HubModelRoute | None = None, assistant: str | None = None) -> SettingsChangeArtifact:
    """The use case's own permit, caps, guardrail rules and rate entries. Controls in effect above it are applied as
    caps here too (the use case never asks for more than its hub and spoke allow; B3 flags it before Submit).
    ``route``: the model route Build chose; its inference target is the model target, its cap bounds max_tokens."""
    scope = use_case_ref.removeprefix("use-case:")
    client = f'principal == AgentCore::OAuthUser::"{client_id}"'
    if route is not None:
        needs = needs.model_copy(update={"model_target": route.target_name,
                                         "max_tokens": min(needs.max_tokens, route.max_tokens)})
    needs = capped(needs, controls)
    allowed = (*needs.tools, needs.model_target) if needs.model_target and needs.tools else needs.tools
    policies = [CedarPolicySpec(name=policy_name("use-case", scope, "permit"), definition=(
        _head("permit", client, f"action in {_actions(allowed)}", arn) + ";"))] if allowed else []
    # The caps scope to the inference target's action group (policy-scope.html "Multiple actions"): only its actions
    # carry context.input; on every action the engine refuses them as overly restrictive (live, W5c).
    model = f"action in AgentCore::Action::{json.dumps(needs.model_target)}" if needs.model_target else None
    if model and needs.tools:
        policies.append(CedarPolicySpec(name=policy_name("use-case", scope, "max_tokens"), definition=(
            _head("forbid", client, model, arn) + "\nwhen { context has input && context.input has max_tokens && "
            f"context.input.max_tokens > {needs.max_tokens} }};")))
    # A model route serves one model: its target's only operation maps the route's own inference profile
    # (onboarding/model_route.py), so the Gateway refuses any other model on that action. The Gateway sees the
    # profile there, never the model ID, so a model-ID forbid on the route denied every call (live, 24 Dec).
    if model and needs.tools and needs.models and route is None:
        policies.append(CedarPolicySpec(name=policy_name("use-case", scope, "models"), definition=(
            _head("forbid", client, model, arn) + "\nwhen { context has input && context.input has model && "
            f"!{json.dumps(sorted(needs.models))}.contains(context.input.model) }};")))
    target = needs.target_ref.rsplit(":", 1)[-1][:100]
    # The Console assistant calls the use case's own Runtime target with the Console client's tokens: one permit on
    # that target's actions only (never the model route), so ENFORCE does not deny it by default.
    if assistant and (runtime := tuple(tool for tool in needs.tools if tool.startswith(f"{target}___"))):
        # A user token's principal ID is its sub (the user); the client is the client_id claim, a principal tag
        # (policy-scope.html, policy-conditions.html).
        policies.append(CedarPolicySpec(name=policy_name("use-case", scope, "assistant"), definition=(
            _head("permit", "principal is AgentCore::OAuthUser", f"action in {_actions(runtime)}", arn)
            + f'\nwhen {{ principal.hasTag("client_id") && principal.getTag("client_id") == {json.dumps(assistant)} }};')))
    artifact = SettingsChangeArtifact(
        use_case_ref=use_case_ref, digest="sha256:" + "0" * 64,
        gateway_target=GatewayTargetSpec(name=target, target_ref=needs.target_ref),
        rate_limits=(_rate(RATE_IDS["rpm"], client_id, RateLimitMetric.REQUESTS, needs.rpm),
                     _rate(RATE_IDS["tpm"], client_id, RateLimitMetric.TOKENS, needs.tpm),
                     *tool_call_rates(controls, client_id), *assistant_rates(controls, assistant)),
        cedar_policies=tuple(policies),
        guardrail_rules=_guardrail_rules(scope, controls, needs.tools, needs.guardrail_input,
                                         route.target_name if route else None, arn),
        agent_flags=dict(needs.agent_flags), model_route=route, request_limits=request_limits(controls))
    return with_digest(artifact)


def capped(needs: BuildNeeds, controls: Mapping) -> BuildNeeds:
    """The needs within the hub and spoke values in effect: RPM and TPM at most the caps, tools in the allowed list."""
    update = {}
    for field, need in ((RPM, "rpm"), (TPM, "tpm")):
        if (cap := controls.get(field)) is not None:
            update[need] = min(getattr(needs, need), _number(cap, field))
    if (cap := controls.get(MAX_TOKENS)) is not None:
        update["max_tokens"] = min(needs.max_tokens, _number(cap, MAX_TOKENS))
    if (models := controls.get(MODELS)) is not None and needs.models:
        update["models"] = tuple(item for item in needs.models if item in models)
    if (allowed := controls.get(TOOLS)) is not None:
        update["tools"] = tuple(tool for tool in needs.tools if tool in allowed)  # () renders no permit: deny all
    return needs.model_copy(update=update)


def rerender(state, use_case_ref: str, actor: str, environ=None):
    """A hub or spoke save, or a new spoke assignment, renders the use case's newest candidate again under the values
    now in effect: a new candidate (same stack) for the normal approval and settings run. None: nothing changed."""
    from aigp_console_api.native_contracts import NativeCandidate  # noqa: PLC0415 - the contracts import this module
    from aigp_console_api.work import commit_records, document_version

    record = state.use_cases.get(use_case_ref.removeprefix("use-case:"))
    latest = max((item for item in state.native_candidates.values()
                  if item.settings_artifact.use_case_ref == use_case_ref), key=lambda item: item.submitted_at,
                 default=None)
    if record is None or latest is None or not record.use_case.gateway_client_id:
        return None
    # The needs are Build's (its own candidate), so a cap that is lowered and later restored renders the need again.
    build = state.native_candidates.get(latest.rendered_from) if latest.rendered_from else latest
    if build is None:
        return None
    needs = needs_of(build.settings_artifact).model_copy(update={"agent_flags": dict(build.settings_artifact.agent_flags)})
    artifact = render_use_case(use_case_ref, record.use_case.gateway_client_id, needs,
                               controls_in_effect(state, record), gateway_arn(environ),
                               build.settings_artifact.model_route, assistant_client(environ))
    if artifact.digest == latest.settings_artifact.digest:
        return None
    if (existing := state.native_candidates.get(artifact.digest)) is not None:  # back to an earlier rendering
        candidate = existing.model_copy(update={"submitted_at": utc_now()})
        commit_records(state, (("native_candidates", artifact.digest, candidate, document_version(existing)),))
        return candidate
    candidate = NativeCandidate(**build.model_dump(exclude={"settings_artifact", "submitted_by_ref", "submitted_by_name", "submitted_at",
                                                            "schema_version", "rendered_from"}),
                                settings_artifact=artifact, submitted_by_ref=actor, submitted_at=utc_now(),
                                rendered_from=build.settings_artifact.digest if build.settings_artifact.digest !=
                                artifact.digest else None)
    commit_records(state, (("native_candidates", artifact.digest, candidate, None),
                           *((("settings_changes", artifact.digest, artifact, None),)
                             if artifact.digest not in state.settings_changes else ())))
    return candidate


def propagate(state, use_case_ref: str, actor: str, reason: str, run, actor_name: str | None = None) -> dict:
    """A hub or spoke save applies directly: the use case's settings re-rendered under the values now in effect are
    checked, recorded as approved by the saving Controller (the save is the approval) and run as the executor through
    the settings applier (``run(use_case_ref, digest, actor)``). Fail closed: a failing check or run is reported, never
    applied in part."""
    candidate = rerender(state, use_case_ref, actor)
    if candidate is None:
        return {"use_case_ref": use_case_ref, "outcome": "unchanged"}
    artifact = candidate.settings_artifact
    result = check(state, artifact, candidate.stack_artifact, None, candidate.stack_template)
    if not result.passed:
        return {"use_case_ref": use_case_ref, "outcome": "not applied", "settings_artifact_digest": artifact.digest,
                "reason": "; ".join(row.detail for row in result.rows if row.outcome == "FAIL")[:2048]}
    approve(state, artifact, candidate.stack_artifact, result, actor=actor, reason=reason, actor_name=actor_name)
    try:
        ran = run(use_case_ref, artifact.digest, actor)
    except Exception as error:  # noqa: BLE001 - reported per member; the save itself stands
        return {"use_case_ref": use_case_ref, "outcome": "not applied", "settings_artifact_digest": artifact.digest,
                "reason": f"{type(error).__name__}: {getattr(error, 'detail', error)}"[:2048]}
    return {"use_case_ref": use_case_ref, "outcome": str(getattr(ran.outcome, "value", ran.outcome)),
            "settings_artifact_digest": artifact.digest,
            "reason": "; ".join(ran.reasons)[:2048] or None}


def render_level(level: str, scope_ref: str, controls: Mapping, arn: str, clients=()) -> SettingsChangeArtifact:
    """A hub or spoke save renders its own artifact (same approve and run path as a use case's)."""
    scope = "all" if level == "hub" else scope_ref.removeprefix("spoke:")
    rates = ()
    if level == "hub" and (hub_tpm := controls.get(HUB_TPM)) is not None:
        rates = (RateLimitSpec(name=RATE_IDS["hub_tpm"], dimension_keys=(CLIENT_KEY,), entries=(RateLimitEntry(
            values=("*",), metric=RateLimitMetric.TOKENS, limit=_number(hub_tpm, HUB_TPM), period_seconds=60),)),)
    return with_digest(SettingsChangeArtifact(use_case_ref=scope_ref, digest="sha256:" + "0" * 64, rate_limits=rates,
                                              cedar_policies=level_policies(level, scope, controls, arn, clients)))



# --- Universal policies (item 14): the use-case templates rendered with the hub values, no use case needed --------

def universal_policies(state, arn: str) -> list[dict]:
    """The policies every use case gets, as render_use_case writes them, with the hub values in effect and a
    ``{use case}`` placeholder where a use case's client, agent target or model route goes. Read only: nothing is
    stored. ``applied`` is false when the hub leaves the rule off (guardrails off or a threshold unset)."""
    hub = heads(state).get(HUB)
    controls = hub.controls if hub is not None else {}
    client = 'principal == AgentCore::OAuthUser::"{use case client}"'
    route = 'action in AgentCore::Action::"{use case model route}"'
    cap = controls.get(MAX_TOKENS)
    rows = [
        {"key": "permit", "title": "Use case permit", "purpose": "Each use case's client may call its own agent target",
         "effect": "permit", "hub_value": "the use case's own client", "applied": True,
         "definition": _head("permit", client, 'action in [AgentCore::Action::"{use case agent target}"]', arn) + ";"},
        {"key": "max_tokens", "title": "Max tokens cap", "purpose": "Refuse a model call asking for more tokens",
         "effect": "forbid", "hub_value": f"{cap} (hub max_tokens; a spoke or use case may lower it)" if cap is not None
         else "not set at the hub (the use case's own value)", "applied": True,
         "definition": _head("forbid", client, route, arn) + "\nwhen { context has input && context.input has max_tokens"
         f" && context.input.max_tokens > {cap if cap is not None else '{use case max_tokens}'} }};"}]
    on = controls.get(GUARDRAILS_ON) is True
    for name, (kind, categories) in GUARDRAIL_FIELDS.items():
        threshold = controls.get(name)
        number = isinstance(threshold, int | float) and not isinstance(threshold, bool)
        score = f"{float(threshold):.1f}" if number else "{threshold}"
        rows.append({"key": f"guard_in_{kind.lower()}", "title": f"Guardrail: {kind}",
                     "purpose": f"Refuse a model call whose {kind} score is above the threshold", "effect": "forbid",
                     "hub_value": score if on else f"{score} (off: {GUARDRAILS_ON} is not true at the hub)",
                     "applied": on and number,
                     "definition": _guard("forbid", route, kind, categories, json.dumps(list(ROUTE_INPUT[name])),
                                          score, arn)})
    rows.append({"key": "default_deny", "title": "Default deny", "purpose": "Any call no permit covers is refused",
                 "effect": "engine", "hub_value": "always", "applied": True, "definition": None})
    return rows


# --- "Controls that apply" (B3) --------------------------------------------------------------------------------------

def _layers(state, record) -> tuple[tuple[str, dict], ...]:
    current = heads(state)
    refs = (("hub", HUB), ("spoke", record.use_case.spoke_ref), ("use-case", record.use_case.use_case_ref))
    return tuple((level, current[ref].controls) for level, ref in refs if ref and ref in current)


def proposal_findings(state, record, proposed: Mapping) -> tuple[ControlConflict, ...]:
    """Each proposed use-case control value that is looser than the hub or spoke value in effect (the same
    ``tightens`` rule the control-set save applies, so a conflict shows in Build before the approval refuses it)."""
    layers = tuple(item for item in _layers(state, record) if item[0] != "use-case")
    effective = resolve_control_layers(*(controls for _, controls in layers))
    scope_of = {"hub": "all", "spoke": (record.use_case.spoke_ref or "").removeprefix("spoke:")}
    found = []
    for field in sorted(proposed):
        if field in effective and not tightens(field, effective[field][0], proposed[field]):
            value, index = effective[field]
            level = layers[index][0]
            found.append(ControlConflict(level=level, policy_name=policy_name(level, scope_of[level], "control"),
                                         need=field, reason=f"{field} {proposed[field]!r} is looser than {value!r}"))
    return tuple(found)


def conflicts(state, record, needs: BuildNeeds, proposed: Mapping | None = None) -> tuple[ControlConflict, ...]:
    """Each hub or spoke forbid or cap that would deny a declared need or loosen a proposed control value, naming
    the level and rendered policy."""
    layers = _layers(state, record)
    effective = resolve_control_layers(*(controls for _, controls in layers))
    scope_of = {"hub": "all", "spoke": (record.use_case.spoke_ref or "").removeprefix("spoke:"),
                "use-case": record.use_case.id}
    found = []

    def flag(field, part, need, reason):
        value, index = effective[field]
        level = layers[index][0]
        found.append(ControlConflict(level=level, policy_name=policy_name(level, scope_of[level], part), need=need,
                                     reason=reason.format(value=value)))

    if TOOLS in effect_of(effective):
        for tool in needs.tools:
            if tool not in effective[TOOLS][0]:
                flag(TOOLS, "catalog", tool, f"{tool} is not in the catalog {{value}}")
    if MODELS in effect_of(effective):
        route = needs.model_route.new.model_id if needs.model_route and needs.model_route.new else None
        for model in (*needs.models, *((route,) if route and route not in needs.models else ())):
            if model not in effective[MODELS][0]:
                flag(MODELS, "models", model, f"{model} is not in the allowed models {{value}}")
    for field, part, need, value in ((MAX_TOKENS, "max_tokens", "max_tokens", needs.max_tokens),
                                     (RPM, "rate", "rpm", needs.rpm), (TPM, "rate", "tpm", needs.tpm)):
        if field in effective and isinstance(effective[field][0], int) and value > effective[field][0]:
            flag(field, part, need, f"{need} {value} is above the cap {{value}}")
    return (*found, *proposal_findings(state, record, proposed or {}))


def effect_of(effective: dict) -> set[str]:
    return {field for field, (value, _) in effective.items() if isinstance(value, list | tuple)}


def controls_in_effect(state, record) -> dict:
    return {field: value for field, (value, _) in
            resolve_control_layers(*(controls for _, controls in _layers(state, record))).items()}


def set_by(state, record, *fields: str) -> str | None:
    """The most specific level whose value is in effect for any of these fields; None when no level sets one."""
    if record is None or not fields:
        return None
    layers = _layers(state, record)
    effective = resolve_control_layers(*(controls for _, controls in layers))
    found = [effective[field][1] for field in fields if field in effective]
    return layers[max(found)][0] if found else None


def preview(state, use_case_ref: str, needs: BuildNeeds, stack: UseCaseStackArtifactRef | None,
            environ=None, routes: tuple[HubModelRoute, ...] = (), proposed: Mapping | None = None,
            template: str | None = None, live: NativeSettingsRead | None = None) -> BuildPreview:
    """B2 + B3: the rendered settings artifact next to the stack artifact, and every conflict before Submit. With the
    template text, also Control's candidate check on the draft (A35) and the record design item by item (A30)."""
    record = record_for(state, use_case_ref)  # a pending record previews too (its drafter builds on it)
    if record is None or record.use_case.use_case_ref != use_case_ref:
        raise LookupError(f"{use_case_ref} has no use-case record")
    found = conflicts(state, record, needs, proposed)
    if not record.use_case.gateway_client_id:
        return BuildPreview(stack_artifact=stack, conflicts=found, reason=(
            "No Cognito client ID is recorded for this use case: the owner runs the printed command (O5), then the "
            "record names gateway_client_id"))
    try:
        route = model_routes.resolve(needs.model_route, routes) if needs.model_route else None
        artifact = render_use_case(use_case_ref, record.use_case.gateway_client_id, needs,
                                   controls_in_effect(state, record), gateway_arn(environ), route,
                                   assistant_client(environ))
    except (RenderRefused, ValueError) as error:
        return BuildPreview(stack_artifact=stack, conflicts=found, reason=str(error))
    if template is None:
        return BuildPreview(settings_artifact=artifact, stack_artifact=stack, conflicts=found)
    design = registry_visibility.record_design_items(template, use_case_ref, controls_in_effect(state, record))
    return BuildPreview(settings_artifact=artifact, stack_artifact=stack, conflicts=found,
                        check=check(state, artifact, stack, live, template, routes), record_design=design)


# --- Control checks both artifacts (B4) ----------------------------------------------------------------------------

def definition_digest(definition: str) -> str:
    return "sha256:" + hashlib.sha256(definition.encode()).hexdigest()


def cedar_syntax_findings(artifact: SettingsChangeArtifact) -> tuple[str, ...]:
    """Offline structure check (the AppConfig validator runs it too). The engine is the real Cedar validator.
    shortcut: no Cedar parser in the repo; upgrade to the open-source Cedar tooling if a parser dependency is allowed."""
    findings = []
    for policy in (*artifact.cedar_policies, *artifact.guardrail_rules):
        text = policy.definition.strip()
        if not text.startswith(("permit", "forbid")) or not text.endswith(";"):
            findings.append(f"{policy.name}: a Cedar policy starts with permit or forbid and ends with ;")
        for opening, closing in ("()", "{}", "[]"):
            if text.count(opening) != text.count(closing):
                findings.append(f"{policy.name}: unbalanced {opening}{closing}")
        if 'resource == AgentCore::Gateway::"' not in text:
            findings.append(f"{policy.name}: every rule names the Gateway ARN")
    names = [policy.name for policy in (*artifact.cedar_policies, *artifact.guardrail_rules)]
    if len(set(names)) != len(names):
        findings.append("policy names repeat")
    return tuple(findings)


def check(state, artifact: SettingsChangeArtifact, stack: UseCaseStackArtifactRef | None,
          live: NativeSettingsRead | None, template: str | None = None,
          routes: tuple[HubModelRoute, ...] = ()) -> NativeCandidateCheck:
    """Settings: digest, Cedar structure, compliance with the controls above, Cedar diff against live, model route.
    Stack: digest present, observability (the template text delivers the Runtime's logs and traces and tags them;
    FAIL without the text) and the registry record design."""
    rows = []
    record = record_for(state, artifact.use_case_ref)

    def row(name, kind, outcome, detail, *fields):
        rows.append(NativeCheckRow(name=name, artifact=kind, outcome=outcome, detail=detail,
                                   level=set_by(state, record, *fields)))

    ok = artifact_digest(artifact) == artifact.digest
    row("digest", "settings", LiveCheckOutcome.PASS if ok else LiveCheckOutcome.FAIL,
        "The digest matches the canonical artifact" if ok else "The digest does not match the artifact")
    syntax = cedar_syntax_findings(artifact)
    row("cedar-structure", "settings", LiveCheckOutcome.FAIL if syntax else LiveCheckOutcome.PASS,
        "; ".join(syntax) or "Every policy is a permit or forbid naming the Gateway")
    if record is None:
        row("compliance", "settings", LiveCheckOutcome.UNKNOWN, "The use case has no record")
    elif not any(item.name.endswith("_permit") for item in artifact.cedar_policies):
        row("compliance", "settings", LiveCheckOutcome.PASS,
            "The artifact permits no action, so no hub or spoke control can be exceeded")
    else:
        found = conflicts(state, record, needs_of(artifact))
        row("compliance", "settings", LiveCheckOutcome.FAIL if found else LiveCheckOutcome.PASS,
            "; ".join(f"{item.level} {item.policy_name}: {item.reason}" for item in found)
            or "No hub or spoke control denies a declared need", TOOLS, MODELS, MAX_TOKENS, RPM, TPM)
    if live is None or live.status != "available":
        row("cedar-diff", "settings", LiveCheckOutcome.UNKNOWN,
            f"Live policies not read: {live.reason if live else 'no live reader'}")
    else:
        live_by_name = {item.name: item.definition_digest for item in live.policies}
        changed = [policy.name for policy in (*artifact.cedar_policies, *artifact.guardrail_rules)
                   if live_by_name.get(policy.name) != definition_digest(policy.definition)]
        row("cedar-diff", "settings", LiveCheckOutcome.PASS,
            f"Changes against live: {', '.join(changed)}" if changed else "Equal to live")
    allowed = controls_in_effect(state, record).get(MODELS) if record is not None else None
    if (route := model_routes.check_row(artifact, routes, allowed)) is not None:
        row("model-route", "settings", LiveCheckOutcome(route[0]), route[1], MODELS)
    if stack is None:
        row("stack-artifact", "stack", LiveCheckOutcome.FAIL, "No CloudFormation artifact names this use case")
    else:
        same = stack.use_case_ref == artifact.use_case_ref
        row("stack-artifact", "stack", LiveCheckOutcome.PASS if same else LiveCheckOutcome.FAIL,
            f"{stack.stack_name} at {stack.template_digest}" if same else "The stack artifact names another use case")
        missing = observability_findings(template, artifact.use_case_ref)
        row("observability", "stack", LiveCheckOutcome.FAIL if missing else LiveCheckOutcome.PASS,
            "; ".join(missing)[:4096] or "Every Runtime delivers its logs to CloudWatch and its traces to X-Ray, "
                                         "tagged with the use case")
        # The registry record design (Control's): met passes; missing and unknown both fail, so approve waits for met.
        design = registry_visibility.record_design_result(
            template, artifact.use_case_ref, controls_in_effect(state, record) if record is not None else {})
        row("registry-record-design", "stack",
            LiveCheckOutcome.PASS if design.status is RuleStatus.MET else LiveCheckOutcome.FAIL,
            design.reason or "The registry record meets the hub record design", registry_visibility.ALLOWED_KINDS_FIELD,
            registry_visibility.NAME_PREFIX_FIELD, registry_visibility.REQUIRED_FIELDS_FIELD)
    return NativeCandidateCheck(use_case_ref=artifact.use_case_ref, settings_artifact_digest=artifact.digest,
                                stack_template_digest=stack.template_digest if stack else None, rows=tuple(rows),
                                passed=all(item.outcome != LiveCheckOutcome.FAIL for item in rows),
                                checked_at=utc_now())


def needs_of(artifact: SettingsChangeArtifact) -> BuildNeeds:
    """The needs an artifact grants, read back from its own rules (for the compliance row)."""
    permit = next((item.definition for item in artifact.cedar_policies if item.name.endswith("_permit")), "")
    model_target = next((m.group(1) for item in artifact.cedar_policies if item.name.endswith("_max_tokens")
                         and (m := re.search(r'action in AgentCore::Action::"([^"]+)"', item.definition))), None)
    tools = tuple(tool for tool in re.findall(r'AgentCore::Action::"([^"]+)"', permit) if tool != model_target) or ("none",)
    cap = next((int(m.group(1)) for item in artifact.cedar_policies
                if (m := re.search(r"max_tokens > (\d+)", item.definition)) and item.name.endswith("_max_tokens")), 1)
    models = next((tuple(json.loads(m.group(1))) for item in artifact.cedar_policies
                   if item.name.endswith("_models") and (m := re.search(r"!(\[[^\]]*\])", item.definition))),
                  (artifact.model_route.model_id,) if artifact.model_route else ())  # a route: its one model
    rates = {spec.name: spec.entries[0].limit for spec in artifact.rate_limits}
    return BuildNeeds(tools=tools, models=models, max_tokens=cap, rpm=rates.get(RATE_IDS["rpm"], 1),
                      tpm=rates.get(RATE_IDS["tpm"], 1),
                      target_ref=artifact.gateway_target.target_ref if artifact.gateway_target else "none",
                      model_target=model_target, guardrail_input=next((m.group(1) for item in artifact.guardrail_rules
                                                       if (m := re.search(r"\[context\.input\.(\w+)\]", item.definition))), None))


# --- Approval (B5) and the effective-settings projection (A1) ------------------------------------------------------

def native_approval_key(use_case_ref: str, version: int | str) -> str:
    """The native_approvals key, ``<use_case_ref>@<version>`` (the one owner: approve writes it, agents read it)."""
    return f"{use_case_ref}@{version}"


def approve(state, artifact: SettingsChangeArtifact, stack: UseCaseStackArtifactRef | None,
            result: NativeCandidateCheck, *, actor: str, reason: str,
            actor_name: str | None = None, routes: tuple[HubModelRoute, ...] = (),
            record: tuple | None = None) -> NativeApproval:
    """One audit record naming both digests and the check rows; demo mode: one approver, the preparer may approve.
    A model route not in the hub list is approved with the candidate (the record says ``new``); Execute creates it.
    ``record`` (use_case_registry.approval_writes): the pending use-case record approved in the same write, named in
    the same audit record."""
    from aigp_console_api import audit_chain

    if not result.passed:
        raise ValueError("A check row fails: " + "; ".join(r.detail for r in result.rows if r.outcome == "FAIL"))
    if artifact.use_case_ref.startswith("use-case:") and stack is None:
        raise ValueError("A use-case approval names its CloudFormation artifact")
    scope = artifact.use_case_ref
    newest = max((item for item in state.native_approvals.values() if item.use_case_ref == scope),
                 key=lambda item: item.version, default=None)
    if record is None and newest is not None and newest.settings_artifact_digest == artifact.digest and (
            stack is None or newest.stack_artifact.template_digest == stack.template_digest):
        return newest  # the same two digests approved again: the existing approval, no new version
    version = 1 + (newest.version if newest else 0)
    stack = stack or UseCaseStackArtifactRef(use_case_ref=scope, stack_name="none", template_ref="none",
                                             template_digest=artifact.digest)  # hub/spoke: settings only
    payload = {"approval": {"version": version, "settings_artifact_digest": artifact.digest,
                            "stack_template_digest": stack.template_digest, "stack_name": stack.stack_name},
               "artifact": artifact.model_dump(mode="json"), "check": result.model_dump(mode="json"),
               "reason": reason, "mode": "demo"}
    if (route := model_routes.candidate_route(artifact, routes)) is not None:
        payload["model_route"] = route.model_dump(mode="json")
    if record is not None:
        payload["use_case_record"] = record[0].model_dump(mode="json")
    approval_key = native_approval_key(scope, version)
    head = audit_chain.chain(state, scope).records[-1:]
    sequence = head[0].sequence + 1 if head else 0
    approval = NativeApproval(use_case_ref=scope, version=version, settings_artifact_digest=artifact.digest,
                              stack_artifact=stack, approved_by_ref=actor, approved_by_name=actor_name,
                              approved_at=utc_now(),
                              audit_ref=f"audit:{scope}@{sequence:08d}")
    audit_chain.append(state, scope_ref=scope, action="settings.approve", subject_ref=artifact.digest,
                       actor_ref=actor, payload=payload,
                       extra=(("native_approvals", approval_key, approval, None), *(record[1] if record else ())))
    return approval


def approved(state, use_case_ref: str, digest: str) -> NativeApproval | None:
    """The newest approval of ``use_case_ref`` naming ``digest``; the runner refuses every other digest."""
    found = [item for item in state.native_approvals.values()
             if item.use_case_ref == use_case_ref and item.settings_artifact_digest == digest]
    return max(found, key=lambda item: item.version, default=None)


def effective(state, artifact: SettingsChangeArtifact, audit_digest: str) -> EffectiveSettings:
    needs = needs_of(artifact)
    record = state.use_cases.get(artifact.use_case_ref.removeprefix("use-case:"))
    budget = controls_in_effect(state, record).get(BUDGET_FIELD) if record else None
    valid = not isinstance(budget, bool) and isinstance(budget, int | float | Decimal) and budget > 0
    return EffectiveSettings(use_case_ref=artifact.use_case_ref, settings_artifact_digest=artifact.digest,
                             audit_digest=audit_digest, tools=needs.tools if needs.tools != ("none",) else (),
                             models=needs.models, max_tokens=needs.max_tokens, rpm=needs.rpm, tpm=needs.tpm,
                             monthly_budget_usd=str(Decimal(str(budget))) if valid else None,
                             agent_flags=dict(artifact.agent_flags))


__all__ = ["RenderRefused", "approve", "approved", "artifact_digest", "cedar_syntax_findings", "check", "conflicts",
           "definition_digest", "effective", "gateway_arn", "level_policies", "policy_name", "preview",
           "proposal_findings", "render_level",
           "render_use_case", "request_limits", "request_limits_document", "with_digest"]

_ = PolicyEnforcementMode  # re-exported for the extension's per-policy enforcementMode
