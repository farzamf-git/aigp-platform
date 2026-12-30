"""The layered control store (roadmap 2.E): signed, versioned, audited control sets per level.

A control set is generic, field -> value, at one level: the hub, a spoke or a use case. Each save
checks tighten-only against the values in effect above it (CTL-2, ``spokes.tightens``), takes the
canonical digest, signs it with the Control signing key (kms:Sign through the injected signer),
commits the version and its ControlEvent audit row in one transaction, and publishes every head
through the one Gateway overrides path (``OverridesWriter``, a v3 document). A save never creates
a hub bundle version and needs no second person. The interceptors verify each head
(``override_reader.ControlSetVerifier``) and refuse every call on an unsigned or altered set.
"""

from __future__ import annotations

import base64
import hashlib
import math
import os
import re

from fastapi import HTTPException

from aigp.core.clock import Clock, SystemClock
from aigp.shared.config.canonical import canonical_bytes
from aigp_console_api.contracts import ControlEvent
from aigp_console_api.control_configuration_contracts import (
    ControlFieldLayers,
    ControlLevel,
    ControlSetSave,
    ControlSetVersion,
    LayeredControlRead,
    SignedControlSet,
    control_set_payload,
)
from aigp_console_api.spokes import (
    CONTENT_FILTER_STRENGTH,
    GUARDRAIL_LAMBDA_NAME,
    GUARDRAIL_LAMBDAS,
    GUARDRAILS_ON,
    PROMPT_ATTACK_STRENGTH,
    REGISTRY_REQUIRED_FIELDS,
    RETENTION_DAYS,
    loosening_findings,
    resolve_control_layers,
)
from aigp_console_api.use_case_registry import pending_record

HUB = "hub"
# The fields the native renderer (native_settings) and the automatic pause read: listed even before a layer sets them,
# so the hub editor can save hub v1 (one copy each: the readers import these names).
RPM, TPM, TOOLS, BUDGET_FIELD = "rate.rpm", "rate.tpm", "tools.allowed", "budget.monthly_use_case_usd"
RENDERED_FIELDS = (RPM, TPM, TOOLS, BUDGET_FIELD)
# The Gateway spend cap per use case per UTC day, in USD (the automatic pause reads it with today's Cost Explorer cost;
# the month cap is BUDGET_FIELD). Lower is tighter.
DAILY_CAP_FIELD = "finops.gateway_budget.use_case_daily_usd"
# The other fields the renderer reads (native_settings imports these names).
MODELS, MAX_TOKENS, HUB_TPM = "models.allowed", "max_tokens", "rate.hub_tpm"
# The data classifications a use case may choose (Build > Create); a spoke may only narrow the list.
DATA_CLASSIFICATIONS = "data.classifications"
# Hub-only: the Console assistant's own Gateway client entry (the Console sign-in client, rate 0 "*" otherwise).
ASSISTANT_RPM, ASSISTANT_TPM = "rate.assistant_rpm", "rate.assistant_tpm"
# Calls per minute per tool per use-case client (a Gateway rate limit keyed on the client and toolName; native_settings
# renders it). The hub seeds a high default; a spoke or a use case may only lower it.
TOOL_CALLS_PER_MINUTE = "rate.tool_calls_per_minute"
PROMPT_ATTACK, CONTENT_FILTER = "guardrails.prompt_attack.threshold", "guardrails.content_filter.threshold"
# The daily rollup's health reading (cost_rollup.run_health): the error rate % above which a Runtime is degraded and
# the invocations it needs before it is judged. Lower is tighter for both; not seeded, so these defaults apply until a
# level sets them. Listed even before a level sets them, so the Health box shows them.
HEALTH_ERROR_RATE_MAX, HEALTH_MIN_INVOCATIONS = "health.error_rate_percent_max", "health.min_invocations"
HEALTH_DEFAULTS = {HEALTH_ERROR_RATE_MAX: 5, HEALTH_MIN_INVOCATIONS: 10}
LISTED_FIELDS = (*RENDERED_FIELDS, *HEALTH_DEFAULTS)
# The model request limits the size interceptor measures (native_contracts.RequestLimits name -> field); lower is
# tighter. The settings publish writes the values in effect per client to the AppConfig limits profile.
REQUEST_LIMIT_FIELDS = {name: f"gateway.model_request.{name}"
                        for name in ("system_chars", "history_turns", "history_turn_chars", "request_turn_chars")}
# The one tightenable-field set: a spoke or a use case may set only these (tighten-only below the hub). Every other
# field (the seeded guardrails.*, the other finops.*, ci.*, cd.*, models.*, deployment.*, ... hub controls) is hub-only.
# Phase 2: the fields a lower level's value reaches at deploy (log retention, the use case's Guardrail strengths and
# their switch).
TIGHTENABLE = frozenset({*RENDERED_FIELDS, DATA_CLASSIFICATIONS, MODELS, MAX_TOKENS, HUB_TPM, TOOL_CALLS_PER_MINUTE, PROMPT_ATTACK, CONTENT_FILTER,
                         GUARDRAIL_LAMBDAS, RETENTION_DAYS, PROMPT_ATTACK_STRENGTH, CONTENT_FILTER_STRENGTH,
                         GUARDRAILS_ON, REGISTRY_REQUIRED_FIELDS, *HEALTH_DEFAULTS, DAILY_CAP_FIELD,
                         *REQUEST_LIMIT_FIELDS.values()})
FIELD = re.compile(r"^[a-z][a-z0-9_.-]{0,255}$")
MAX_SET_BYTES = 8 * 1024  # 256 heads must still fit one AppConfig hosted version with the overrides
SCALARS = (str, int, float, bool)


def _valid_value(value) -> bool:
    if isinstance(value, float) and not math.isfinite(value):
        return False
    if isinstance(value, SCALARS):
        return True
    return isinstance(value, list | tuple) and all(isinstance(item, SCALARS) and _valid_value(item) for item in value)


def heads(state) -> dict[str, SignedControlSet]:
    """The newest version of every scope (the set the Gateway document carries)."""
    newest: dict[str, SignedControlSet] = {}
    for item in state.control_sets.values():
        current = newest.get(item.record.scope_ref)
        if current is None or item.record.version > current.record.version:
            newest[item.record.scope_ref] = item
    return newest


def in_effect(state, use_case_ref: str) -> dict:
    """Field -> value in effect for one use case over its hub, spoke and use-case heads (``resolve_control_layers``,
    as the Gateway resolves them). LookupError when the use case has no record."""
    record = state.use_cases.get(use_case_ref.removeprefix("use-case:"))
    if not use_case_ref.startswith("use-case:") or record is None:
        raise LookupError(f"{use_case_ref} has no use-case record, so its spoke's controls are unknown")
    current = heads(state)
    return {name: value for name, (value, _) in resolve_control_layers(*(
        current[ref].controls for ref in (HUB, record.use_case.spoke_ref, use_case_ref) if ref in current)).items()}


class HubControlUnset(LookupError):
    """The hub control-set head lacks a hub-only field its reader needs (control_seed.json seeds it; a Controller
    hub save sets it); the reader fails closed."""


def hub_control(state, field: str):
    """One hub-only field from the hub control-set head (the one owner); HubControlUnset when the head lacks it."""
    hub = heads(state).get(HUB)
    if hub is None or field not in hub.controls:
        raise HubControlUnset(f"the hub control set has no {field}; save it in the hub control set")
    return hub.controls[field]


class ControlSetStore:
    """Save and read control sets; ``signer`` has ``key_id`` and ``sign(payload) -> bytes`` (AliasKmsSigner)."""

    def __init__(self, state, *, signer, overrides, authorize_scope, hub_scope_ref: str | None,
                 clock: Clock | None = None, native: bool = False) -> None:
        self._state, self._signer, self._overrides, self._native = state, signer, overrides, native
        self._authorize, self._hub_scope_ref = authorize_scope, hub_scope_ref
        self._clock = clock or SystemClock()

    # --- scopes ---------------------------------------------------------------------------------

    def _use_case(self, scope_ref: str):
        record = self._state.use_cases.get(scope_ref.removeprefix("use-case:"))
        if not scope_ref.startswith("use-case:") or record is None:
            raise HTTPException(404, "Use case not found.")
        return record

    def _spoke(self, spoke_ref: str):
        record = self._state.spokes.get(spoke_ref.removeprefix("spoke:"))
        if not spoke_ref.startswith("spoke:") or record is None:
            raise HTTPException(404, "Spoke not found.")
        return record

    def _governing_scope(self, level: ControlLevel, scope_ref: str) -> str:
        """The Console scope whose Control grant governs this level (a use case is tightened from its spoke)."""
        if level is ControlLevel.HUB:
            if scope_ref != HUB:
                raise HTTPException(422, "The hub control set's scope_ref is 'hub'.")
            if not self._hub_scope_ref:
                raise HTTPException(503, "The Control hub scope (ControlHubScopeRef) is not configured; nothing was saved.")
            return self._hub_scope_ref
        if level is ControlLevel.SPOKE:
            return self._spoke(scope_ref).scope_ref
        spoke_ref = self._use_case(scope_ref).use_case.spoke_ref
        return self._governing_scope(ControlLevel.SPOKE if spoke_ref else ControlLevel.HUB, spoke_ref or HUB)

    def _chain(self, level: ControlLevel, scope_ref: str) -> tuple[str, ...]:
        """The scope refs above ``scope_ref``, hub first."""
        if level is ControlLevel.HUB:
            return ()
        if level is ControlLevel.SPOKE:
            return (HUB,)
        spoke_ref = self._use_case(scope_ref).use_case.spoke_ref
        return (HUB, spoke_ref) if spoke_ref else (HUB,)

    # --- save -----------------------------------------------------------------------------------

    def save(self, principal, request: ControlSetSave) -> ControlSetVersion:
        """Tighten-only check, sign, record with its audit row, publish. 409 on a moved head or a loosening."""
        decision = self._authorize(principal, "control:activate", self._governing_scope(request.level,
                                                                                      request.scope_ref))
        bad = [name for name, value in request.controls.items() if not FIELD.match(name) or not _valid_value(value)]
        if bad or len(request.controls) > 128:
            raise HTTPException(422, f"Each control is a lower-case field name with a scalar or list value: {bad}")
        if request.level is not ControlLevel.HUB and (other := sorted(set(request.controls) - TIGHTENABLE)):
            raise HTTPException(422, f"{other} are hub-only; a spoke or a use case sets only {sorted(TIGHTENABLE)}.")
        lambdas = request.controls.get(GUARDRAIL_LAMBDAS, [])
        if not isinstance(lambdas, list | tuple) or not all(isinstance(name, str) and GUARDRAIL_LAMBDA_NAME.match(name)
                                                           for name in lambdas):
            raise HTTPException(422, f"{GUARDRAIL_LAMBDAS} lists Lambda function names that start aigp-demo-guard-.")
        controls = {name: list(value) if isinstance(value, tuple) else value for name, value in request.controls.items()}
        if len(canonical_bytes(controls)) > MAX_SET_BYTES:
            raise HTTPException(422, f"A control set is at most {MAX_SET_BYTES} bytes.")
        if not self._native:
            self._overrides._require_gateway()  # hosted without the overrides path: refuse before anything is recorded
        if self._signer is None:
            raise HTTPException(503, "The control-set signing key is not configured; nothing was saved.")
        if not self._native and self._overrides.schema != "v3":
            raise HTTPException(409, {"code": "GATEWAY_OVERRIDES_SCHEMA_V3",
                                      "message": "Control sets need the v3 Gateway overrides document "
                                                 "(GatewayOverridesSchema); nothing was saved."})
        current = heads(self._state)
        above = {name: value for name, (value, _) in resolve_control_layers(
            *(current[ref].controls for ref in self._chain(request.level, request.scope_ref) if ref in current)).items()}
        findings = loosening_findings(above, controls)
        if findings:
            raise HTTPException(409, {"code": "CONTROL_SET_LOOSENS", "message": "A lower level may only tighten "
                                      "the level above; nothing was saved.", "findings": list(findings)})
        head = current.get(request.scope_ref)
        author = principal.identity.subject_key
        if head is not None and head.record.version == request.expected_version + 1 and head.controls == controls \
                and head.record.author_ref == author and head.record.reason == request.reason:
            self._publish(f"control set {request.scope_ref} v{head.record.version} (replay)")
            return head.record  # the same save sent again: no new version, the document is published again
        if (head.record.version if head else 0) != request.expected_version:
            raise HTTPException(409, "The control set moved since it was read; reload and save again.")
        version, now = request.expected_version + 1, self._clock.now()
        draft = ControlSetVersion(
            level=request.level, scope_ref=request.scope_ref, version=version, digest="sha256:" + "0" * 64,
            signature_ref="pending", signing_key_ref=self._signer.key_id, author_ref=author, created_at=now,
            audit_ref="pending", reason=request.reason)
        payload = control_set_payload(draft, controls)
        signature = self._signer.sign(payload)  # KMS signs the SHA-256 of the payload (MessageType DIGEST)
        key = f"{request.scope_ref}@{version}"
        record = draft.model_copy(update={
            "digest": "sha256:" + hashlib.sha256(payload).hexdigest(),
            "signature_ref": "signature:sha256:" + hashlib.sha256(signature).hexdigest(),
            "audit_ref": "control-event:control-set:" + key})
        signed = SignedControlSet.model_validate({"record": record.model_dump(mode="json"), "controls": controls,
                                                  "signature": base64.b64encode(signature).decode()})
        event = ControlEvent(event_ref=record.audit_ref, scope_ref=request.scope_ref, profile_ref=key,
                             action="control_set_saved", actor_ref=author, authorization_decision_ref=str(decision),
                             observed_at=now, evidence_refs=(record.digest, record.signature_ref))
        from aigp_console_api.work import commit_records

        commit_records(self._state, (("control_sets", key, signed, None),  # create-only: one writer per version
                                     ("control_events", event.event_ref, event, None)))
        self._publish(f"control set {request.scope_ref} v{version}")
        return record

    def _publish(self, description: str) -> None:
        # Native enforcement: the values reach the Gateway as Cedar and rate entries in each use case's settings
        # artifact (re-rendered on every save, approved and run); there is no interceptor overrides document.
        if not self._native:
            self._overrides.publish(description)

    # --- reads ----------------------------------------------------------------------------------

    def history(self, principal, scope_ref: str) -> tuple[ControlSetVersion, ...]:
        """Every saved version of one scope, newest first."""
        level = ControlLevel.HUB if scope_ref == HUB else (
            ControlLevel.SPOKE if scope_ref.startswith("spoke:") else ControlLevel.USE_CASE)
        self._authorize(principal, "control:read", self._governing_scope(level, scope_ref))
        return tuple(sorted((item.record for item in self._state.control_sets.values()
                             if item.record.scope_ref == scope_ref), key=lambda item: -item.version))

    def layers(self, principal, use_case_ref: str, control: str | None = None) -> LayeredControlRead:
        """The use case's hub, spoke and use-case heads and the value in effect per field. ``hub`` or ``spoke:<id>``
        reads that level and the ones above it (Universal and Spoke controls before any use case exists)."""
        if use_case_ref == HUB or use_case_ref.startswith("spoke:"):
            level = ControlLevel.HUB if use_case_ref == HUB else ControlLevel.SPOKE
            # Build's create form reads the chosen spoke's values (classifications, stages, prefill) before any use
            # case exists, so a Builder without control:read reads them under build:read.
            # shortcut: a Builder's build:read covers every spoke's values (read-only, no secrets); scope it to the
            # Builder's own spokes when spoke-level build grants exist.
            if "control:read" in principal.actions or "build:read" not in principal.actions:
                self._authorize(principal, "control:read", self._governing_scope(level, use_case_ref))
            else:
                principal.require("build:read")
            spoke_ref = use_case_ref if level is ControlLevel.SPOKE else None
        elif (pending := pending_record(self._state, use_case_ref)) is not None:
            # Item 23: a pending use case (no scope yet) reads the hub and the spoke its record names, so Build sees the
            # spoke values before approval. scope_access grants its drafter build:read and a Controller control:read.
            self._authorize(principal, "control:read" if "control:read" in principal.actions else "build:read",
                            use_case_ref)
            spoke_ref = pending.use_case.spoke_ref
            if not spoke_ref:
                raise HTTPException(409, "The use case names no spoke; its layers cannot be resolved.")
        else:  # an approved use case: a Controller reads it under control:read, its Builder under build:read
            # (Build pre-fills a new build's limits from these layers; live 29 Dec: empty for a Builder).
            if "control:read" in principal.actions or "build:read" not in principal.actions:
                self._authorize(principal, "control:read", self._governing_scope(ControlLevel.USE_CASE, use_case_ref))
            else:
                self._authorize(principal, "build:read", use_case_ref)
            spoke_ref = self._use_case(use_case_ref).use_case.spoke_ref
            if not spoke_ref:
                raise HTTPException(409, "The use case names no spoke; its layers cannot be resolved.")
        (hub, spoke, use_case), fields = layer_fields(self._state, use_case_ref, spoke_ref, control)
        return LayeredControlRead(use_case_ref=use_case_ref, spoke_ref=spoke_ref, hub=hub.record if hub else None,
                                  spoke=spoke.record if spoke else None,
                                  use_case=use_case.record if use_case else None,
                                  fields=fields, observed_at=self._clock.now())


def layer_fields(state, scope_ref: str, spoke_ref: str | None, control: str | None = None):
    """The hub, spoke and use-case heads of a scope and its fields (each level's value, in effect, tightenable).
    The one resolution GET /v1/control/layers and the Control helper agents' read_control_layers tool share."""
    current = heads(state)
    hub = current.get(HUB)
    spoke = current.get(spoke_ref) if spoke_ref else None
    use_case = current.get(scope_ref) if scope_ref.startswith("use-case:") else None
    sets = (hub.controls if hub else {}, spoke.controls if spoke else {}, use_case.controls if use_case else {})
    levels = (ControlLevel.HUB, ControlLevel.SPOKE, ControlLevel.USE_CASE)
    resolved = resolve_control_layers(*sets)
    fields = tuple(
        ControlFieldLayers(field=name, hub=sets[0].get(name), spoke=sets[1].get(name),
                           use_case=sets[2].get(name), in_effect=resolved[name][0] if name in resolved else None,
                           in_effect_level=levels[resolved[name][1]] if name in resolved else None,
                           tightenable=name in TIGHTENABLE)
        for name in sorted({*resolved, *LISTED_FIELDS})
        if control is None or name == control or name.startswith(control + "."))
    return (hub, spoke, use_case), fields


def control_set_signer_from_environment(environ=None):
    """The Control signing key (alias/aigp-control-bundle-signing) on a hosted Console; None locally (saves 503)."""
    environ = os.environ if environ is None else environ
    if not environ.get("AIGP_CONSOLE_STATE_TABLE"):
        return None
    from aigp_console_api.control_bundles import SIGNING_KEY_ALIAS, AliasKmsSigner

    return AliasKmsSigner(alias=SIGNING_KEY_ALIAS, region_name=environ.get("AWS_REGION", ""))


__all__ = ["HEALTH_DEFAULTS", "HEALTH_ERROR_RATE_MAX", "HEALTH_MIN_INVOCATIONS", "LISTED_FIELDS", "TIGHTENABLE", "ControlSetStore", "HubControlUnset", "control_set_signer_from_environment", "heads",
           "hub_control", "in_effect", "layer_fields"]
