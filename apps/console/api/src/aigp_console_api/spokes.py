"""Spokes: one parent level under the hub, add or tighten only (CTL-2).

A spoke is a business unit under the hub: a Console scope ``spoke:<id>`` whose
parent is the hub scope, an owner and its controls. Its members are the use cases
whose record names it (``UseCase.spoke_ref``, owner decision 2026-12-09); Cedar
enforces it, no Cognito group is needed. With a group directory configured
(EnableSpokeGroups) the saga also creates a group ``spoke-<id>`` in the existing pool. The Controller creates it as one saga with
deterministic names and compensation (S1). The spoke's controls are its control
set (control_sets.py): tighten-only fields saved, signed and audited there. A spoke
profile activation still signs a spoke bundle that names the hub bundle it was
resolved on (``hub_ref``).

The deterministic contradiction check here is the gate (L5): a spoke that
removes or weakens a hub item is refused. The Contradiction Check agent (X-12)
only advises.
"""

from __future__ import annotations

import hashlib
import re
from datetime import datetime
from typing import Protocol

from fastapi import HTTPException
from pydantic import Field

from aigp.core import ControlProfileManifest
from aigp.core.control_bundle import BreachAction, BudgetLevel, ControlBundle
from aigp.core.control_catalog import (
    CatalogLevel,
    ControlCatalog,
)
from aigp.core.control_profiles import ControlMode
from aigp.shared.contracts import ImmutableSchema
from aigp_console_api.catalog_validation import CatalogFinding
from aigp_console_api.contracts import ScopeRef, ScopeType, utc_now

SPOKE_ID = r"^[a-z][a-z0-9-]{1,40}[a-z0-9]$"
_LOCKED_PROFILE_REFS = (
    "identity_profile_ref", "context_profile_ref", "finops_profile_ref", "hitl_profile_ref",
    "observability_profile_ref", "health_profile_ref", "ci_profile_ref", "cd_profile_ref",
    "deployment_profile_ref",
)
_ADDED_PROFILE_REFS = (
    "policy_profile_refs", "contract_profile_refs", "guardrail_profile_refs",
    "rate_limit_profile_refs", "evaluation_profile_refs",
)
_BREACH_STRENGTH = {BreachAction.WARN: 0, BreachAction.THROTTLE: 1, BreachAction.REFUSE: 2}


def group_name(spoke_id: str) -> str:
    """The Cognito group name of a spoke."""
    return f"spoke-{spoke_id}"


def scope_ref(spoke_id: str) -> str:
    """The scope reference of a spoke."""
    return f"spoke:{spoke_id}"


def saga_ref(spoke_id: str, hub_scope_ref: str, owner_ref: str) -> str:
    """Deterministic, so a retry of the same request finds its own group (Cognito groups have no tags)."""
    seed = "\n".join((spoke_id, hub_scope_ref, owner_ref)).encode()
    return f"aigp-saga:spoke:{hashlib.sha256(seed).hexdigest()[:32]}"


def _finding(path: str, reason: str) -> CatalogFinding:
    return CatalogFinding(path=path, reason=reason)


def _in_order(required: tuple[str, ...], actual: tuple[str, ...]) -> bool:
    """``required`` appears in ``actual`` in the same order; added steps may sit anywhere."""
    remaining = iter(actual)
    return all(item in remaining for item in required)


# --- Profiles: one parent level --------------------------------------------------------------


def resolve_profile(hub: ControlProfileManifest, spoke: ControlProfileManifest
                    ) -> tuple[ControlProfileManifest, tuple[CatalogFinding, ...]]:
    """Merge a spoke profile onto its hub profile; hub references are locked, lists only grow."""
    findings: list[CatalogFinding] = []
    update: dict[str, object] = {}
    for name in _LOCKED_PROFILE_REFS:
        mine, theirs = getattr(spoke, name), getattr(hub, name)
        if theirs is not None and mine not in (None, theirs):
            findings.append(_finding(f"profile.{name}", f"replaces the locked hub reference {theirs}"))
        update[name] = theirs if theirs is not None else mine
    for name in _ADDED_PROFILE_REFS:
        update[name] = tuple(dict.fromkeys((*getattr(hub, name), *getattr(spoke, name))))
    if hub.mode is ControlMode.ENFORCE and spoke.mode is not ControlMode.ENFORCE:
        findings.append(_finding("profile.mode", "weakens the hub's ENFORCE mode"))
    if spoke.scope_ref == hub.scope_ref:
        findings.append(_finding("profile.scope_ref", "a spoke has its own scope"))
    return spoke.model_copy(update=update), tuple(findings)


# --- Bundles and catalogs: the contradiction check -------------------------------------------


def contradiction_findings(hub: tuple[ControlBundle, ControlCatalog],
                           spoke: tuple[ControlBundle, ControlCatalog]) -> tuple[CatalogFinding, ...]:
    """Every way the spoke removes or weakens a hub item; empty means it only adds or tightens.

    List rules (evaluations, standards, denied IAM actions, Guardrails, interceptors, sinks,
    encryption types, call context) are merged as unions, so a spoke cannot drop them.
    """
    hub_bundle, hub_catalog = hub
    bundle, catalog = spoke
    findings: list[CatalogFinding] = []

    def refuse(path: str, reason: str) -> None:
        findings.append(_finding(path, reason))

    if hub_catalog.level is not CatalogLevel.HUB or catalog.level is not CatalogLevel.SPOKE:
        refuse("catalog.level", "a spoke catalog is checked against the hub catalog")
    if bundle.hub_ref != hub_bundle.ref:
        refuse("bundle.hub_ref", f"the spoke was resolved on {bundle.hub_ref}, not the loaded hub {hub_bundle.ref}")
    if hub_bundle.mode is ControlMode.ENFORCE and bundle.mode is not ControlMode.ENFORCE:
        refuse("bundle.mode", "weakens the hub's ENFORCE mode")
    if bundle.stages and not _in_order(hub_bundle.stages, bundle.stages):
        refuse("bundle.stages", "removes or reorders a hub stage")

    # Allow lists: a spoke may narrow them, never widen them.
    hub_ids = {*(m.model_id for m in hub_catalog.models), *(t.tool_id for t in hub_catalog.tools),
               *(s.server_id for s in hub_catalog.mcp_servers)}
    for index, pick in enumerate(catalog.picks):
        if pick not in hub_ids:
            refuse(f"catalog.picks[{index}]", f"{pick} is not in the hub catalog")
    for name in ("approved_idp_refs",):
        extra = set(getattr(bundle.identity, name)) - set(getattr(hub_bundle.identity, name))
        if getattr(hub_bundle.identity, name) and extra:
            refuse(f"bundle.identity.{name}", f"adds {sorted(extra)} outside the hub's list")
    extra_keys = set(bundle.keys_storage.kms_key_arns) - set(hub_bundle.keys_storage.kms_key_arns)
    if hub_bundle.keys_storage.kms_key_arns and extra_keys:
        refuse("bundle.keys_storage.kms_key_arns", f"adds {sorted(extra_keys)} outside the hub's KMS baseline")

    # Checks that are on at the hub stay on.
    if hub_bundle.identity.on_behalf_of_allowed is False and bundle.identity.on_behalf_of_allowed:
        refuse("bundle.identity.on_behalf_of_allowed", "allows on-behalf-of calls the hub refuses")
    if hub_bundle.sinks.xray_tracing_required and not bundle.sinks.xray_tracing_required:
        refuse("bundle.sinks.xray_tracing_required", "drops the hub's tracing check")
    if hub_bundle.keys_storage.customer_managed_keys_required and not bundle.keys_storage.customer_managed_keys_required:
        refuse("bundle.keys_storage.customer_managed_keys_required", "drops the hub's customer-managed key check")

    # Thresholds: never lower.
    hub_days, days = hub_bundle.keys_storage.retention_days, bundle.keys_storage.retention_days
    if hub_days is not None and days is not None and days < hub_days:
        refuse("bundle.keys_storage.retention_days", f"lowers the hub's retention of {hub_days} days to {days}")
    hub_budgets = {(rule.level, rule.scope_ref): rule for rule in hub_bundle.budgets}
    for index, rule in enumerate(bundle.budgets):
        same = hub_budgets.get((rule.level, rule.scope_ref))
        if rule.level is BudgetLevel.ACCOUNT:
            refuse(f"bundle.budgets[{index}]", "the hub owns the account budget")
        elif same is not None and (rule.limit_usd > same.limit_usd
                                 or _BREACH_STRENGTH[rule.breach_action] < _BREACH_STRENGTH[same.breach_action]):
            refuse(f"bundle.budgets[{index}]", "raises the hub's limit or weakens its breach action")
    for name in ("resilience", "memory_rules"):
        mine = getattr(bundle, name)
        if mine != type(mine)() and mine != getattr(hub_bundle, name):
            refuse(f"bundle.{name}", "the hub owns these values; a spoke inherits them")

    # CI and CD: add or tighten steps, never remove or weaken one (v26).
    base, steps = hub_catalog.ci_cd, catalog.ci_cd
    if base is not None and steps is not None:
        missing = [gate.value for gate in base.ci_required_gates if gate not in steps.ci_required_gates]
        if missing:
            refuse("catalog.ci_cd.ci_required_gates", f"removes the hub gates {missing}")
        if not _in_order(base.cd_stages, steps.cd_stages):
            refuse("catalog.ci_cd.cd_stages", "removes or reorders a hub CD stage")
        if not _in_order(base.flow_steps, steps.flow_steps):
            refuse("catalog.ci_cd.flow_steps", "removes or reorders a hub hook-up flow step")
        dropped = sorted({item.item_ref for item in base.required_evidence}
                         - {item.item_ref for item in steps.required_evidence})
        if dropped:
            refuse("catalog.ci_cd.required_evidence", f"removes the hub evidence items {dropped}")
        for name in ("rollback_rule_ref", "retirement_rule_ref"):
            if getattr(steps, name) != getattr(base, name):
                refuse(f"catalog.ci_cd.{name}", "replaces the hub's rule")
    return tuple(findings)


# --- CTL-2 for control sets: hub, spoke and use case ----------------------------------------
# A control set is generic (field -> value per level). A lower level may only tighten the level above:
# a number is a limit (lower or equal), True is "on" (stays on), a list is an allowlist (a subset), anything else
# must equal the parent. A field where a higher number is tighter (a minimum) is named here.
RETENTION_DAYS = "observability.retention_days"
HIGHER_IS_TIGHTER: frozenset[str] = frozenset({RETENTION_DAYS})
# Closed sets with an order, loosest first: a lower level may only move up the order.
STRENGTHS = ("NONE", "LOW", "MEDIUM", "HIGH")
PROMPT_ATTACK_STRENGTH, CONTENT_FILTER_STRENGTH = ("guardrails.guardrail.prompt_attack_input_strength",
                                                   "guardrails.guardrail.content_filter_strength")
ORDERED: dict[str, tuple[str, ...]] = {PROMPT_ATTACK_STRENGTH: STRENGTHS, CONTENT_FILTER_STRENGTH: STRENGTHS}
# Lists where a lower level may only add, never remove (a superset): each item is one more check that must pass.
# Roadmap 3.H2: the guardrail Lambdas the Gateway's custom chain calls on every request and response.
GUARDRAIL_LAMBDAS = "guardrails.lambdas"
GUARDRAIL_LAMBDA_NAME = re.compile(r"^aigp-demo-guard-[A-Za-z0-9_-]{1,50}$")  # the IAM grant's prefix; 64 chars max
CI_GATES, DENIED_ACTIONS, ENCRYPTED_TYPES = ("ci.ci_cd.ci_required_gates", "deployment.denied_iam_actions",
                                            "deployment.encryption_required_resource_types")
# The Guardrails switch (native_settings renders the Cedar guard_in_* rules from it): a boolean, so a spoke may turn
# them on and never off.
GUARDRAILS_ON = "guardrails.enabled"
# The registry record design's required RegistryRecord properties (registry_visibility.record_design_result).
REGISTRY_REQUIRED_FIELDS = "registry.record.required_fields"
ADD_ONLY: frozenset[str] = frozenset({GUARDRAIL_LAMBDAS, CI_GATES, DENIED_ACTIONS, ENCRYPTED_TYPES,
                                      REGISTRY_REQUIRED_FIELDS})


def _number(value) -> bool:
    return isinstance(value, int | float) and not isinstance(value, bool)


def tightens(field: str, parent, child) -> bool:
    """Whether ``child`` is as tight as ``parent`` or tighter; an unset side (None) always holds."""
    if parent is None or child is None:
        return True
    if field in ORDERED:
        order = ORDERED[field]
        return parent in order and child in order and order.index(child) >= order.index(parent)
    if isinstance(parent, bool) or isinstance(child, bool):
        return isinstance(parent, bool) and isinstance(child, bool) and (child or not parent)
    if _number(parent) and _number(child):
        return child >= parent if field in HIGHER_IS_TIGHTER else child <= parent
    if isinstance(parent, list | tuple) and isinstance(child, list | tuple):
        return all(item in child for item in parent) if field in ADD_ONLY else all(item in parent for item in child)
    return type(parent) is type(child) and parent == child


def loosening_findings(parent: dict, child: dict) -> tuple[str, ...]:
    """The fields ``child`` would loosen against the values in effect above it (empty: the save tightens only)."""
    return tuple(f"{field}: {child[field]!r} is looser than {parent[field]!r}" for field in sorted(child)
                 if field in parent and not tightens(field, parent[field], child[field]))


def resolve_control_layers(*layers: dict) -> dict[str, tuple]:
    """Field -> (value in effect, index of the layer it comes from), hub first. A lower value that no longer tightens
    (the hub moved after it was saved) never loosens: the value above stays in effect."""
    effective: dict[str, tuple] = {}
    for index, layer in enumerate(layers):
        for field, value in layer.items():
            if value is None:
                continue
            current = effective.get(field)
            if field in ADD_ONLY and current is not None and isinstance(current[0], list | tuple) \
                    and isinstance(value, list | tuple):  # added items always add, even after the level above moved
                effective[field] = ([*current[0], *(item for item in value if item not in current[0])], index)
            elif current is None or tightens(field, current[0], value):
                effective[field] = (value, index)
    return effective


# --- The spoke saga --------------------------------------------------------------------------


class GroupExists(Exception):
    """The directory already has a group of that name (Cognito ``GroupExistsException``)."""


class SpokeGroupDirectory(Protocol):
    """Create, read and delete groups only: no membership calls exist on this port (L3)."""

    def create_group(self, name: str, *, description: str) -> None:
        """Create the group with its description."""

    def group_description(self, name: str) -> str | None:
        """The group's description, ``None`` if it does not exist."""

    def delete_group(self, name: str) -> None:
        """Delete the group; an absent group is already deleted."""


# Create a spoke under a hub scope.
class SpokeRequest(ImmutableSchema):
    spoke_id: str = Field(pattern=SPOKE_ID)
    display_name: str = Field(min_length=1, max_length=256)
    hub_scope_ref: str = Field(min_length=1, max_length=512)
    owner_ref: str = Field(min_length=1, max_length=512)


# A spoke, its scope and its group.
class SpokeRecord(ImmutableSchema):
    version: int = 1
    spoke_id: str = Field(pattern=SPOKE_ID)
    display_name: str
    group_name: str | None = None  # None: created without a group directory (membership is the use-case records)
    scope_ref: str
    hub_scope_ref: str
    owner_ref: str
    saga_ref: str
    created_by_ref: str
    created_at: datetime


class SpokeService:
    """Creates, deletes and reads spokes. A spoke's controls are its control set (control_sets.py, tighten-only):
    its picks (``models.allowed``, ``tools.allowed``), CI gates and Guardrails are saved there, not published here."""
    def __init__(self, state, *, groups: SpokeGroupDirectory | None) -> None:
        self._state, self._groups = state, groups

    def create(self, request: SpokeRequest, *, actor_ref: str) -> SpokeRecord:
        """Create the spoke, its scope and its group."""
        from aigp_console_api.work import commit_records

        hub = self._state.scopes.get(request.hub_scope_ref)
        if hub is None:
            raise HTTPException(422, "The hub scope is not registered.")
        saga = saga_ref(request.spoke_id, request.hub_scope_ref, request.owner_ref)
        existing = self._state.spokes.get(request.spoke_id)
        if existing is not None:
            if existing.saga_ref != saga:
                raise HTTPException(409, "That spoke already exists for another hub or owner.")
            return existing
        name, created = None, False
        if self._groups is not None:
            name = group_name(request.spoke_id)
            try:
                self._groups.create_group(name, description=saga)
                created = True
            except GroupExists:
                if self._groups.group_description(name) != saga:
                    raise HTTPException(409, "The spoke group exists and belongs to another saga.") from None
        record = SpokeRecord(
            spoke_id=request.spoke_id, display_name=request.display_name, group_name=name,
            scope_ref=scope_ref(request.spoke_id), hub_scope_ref=request.hub_scope_ref,
            owner_ref=request.owner_ref, saga_ref=saga, created_by_ref=actor_ref, created_at=utc_now(),
        )
        scope = ScopeRef(scope_type=ScopeType.ORGANISATION, safe_ref=record.scope_ref,
                         display_name=request.display_name, parent_ref=hub.safe_ref,
                         security_domain_ref=hub.security_domain_ref, environment=hub.environment)
        try:
            commit_records(self._state, (("scopes", record.scope_ref, scope, None),
                                         ("spokes", record.spoke_id, record, None)))
        except BaseException:
            if created:  # compensation: only the group this attempt created
                self._groups.delete_group(name)
            raise
        return record

    def delete(self, spoke_id: str) -> SpokeRecord:
        """Delete the spoke and its group."""
        record = self.get(spoke_id)
        if record.group_name is not None:
            if self._groups is None:
                raise HTTPException(503, "This spoke has a group but this Console has no spoke group directory.")
            if self._groups.group_description(record.group_name) not in (None, record.saga_ref):
                raise HTTPException(409, "The spoke group belongs to another saga; it is not deleted.")
            self._groups.delete_group(record.group_name)
        del self._state.spokes[spoke_id]
        if record.scope_ref in self._state.scopes:
            del self._state.scopes[record.scope_ref]
        return record

    def list(self) -> list[SpokeRecord]:
        """Every spoke, by id."""
        return sorted(self._state.spokes.values(), key=lambda item: item.spoke_id)

    def get(self, spoke_id: str) -> SpokeRecord:
        """The spoke, or 404."""
        record = self._state.spokes.get(spoke_id)
        if record is None:
            raise HTTPException(404, "Spoke not found.")
        return record


__all__ = [
    "SPOKE_ID",
    "GroupExists",
    "SpokeGroupDirectory",
    "SpokeRecord",
    "SpokeRequest",
    "SpokeService",
    "contradiction_findings",
    "group_name",
    "resolve_profile",
    "saga_ref",
    "scope_ref",
]
