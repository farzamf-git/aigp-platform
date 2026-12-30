"""Hub control set seed (phase 1 of the control-set owner): the one bootstrap copy and the field codec.

The Console's hub control set owns every hub control. ``control_seed.json`` (owned by this module) holds the values a
brand-new account starts with: ``seed-hub`` (``demo_console.py seed-hub``) saves them as the next hub control-set
version through ``POST /v1/control/control-sets``, so ControlSetStore checks, signs and audits them. After that the
live system never reads the seed: hub publish, ``live_state.hub_value`` and every ``from_hub``/``hub:`` deploy read
come from the hub head.

Field codec: a control-set field is ``<box>.<path>`` (lower case, dotted; a list of objects uses numeric segments).
``hub_document`` drops the box and rebuilds the nested hub document the publisher and the deploy reads take, so the
box names only where the Console shows a field (ControlLayers BOX_OF). ``deployment.edition.<snake>`` fields are the
signed edition switches (CloudFormation parameter ``Snake`` -> ``SnakeCase``).
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

SEED = Path(__file__).with_name("control_seed.json")
EDITIONS = ("demo", "production")
# The boxes whose fields make up the hub document. The Gateway renderer's own fields (rate.*, tools.allowed,
# budget.*) are not hub document values; max_tokens is, as model_request.max_tokens (it renders to Cedar too); inside these boxes the renderer's models.allowed and
# guardrails.<threshold>/lambdas decode to keys the publisher never reads.
BOXES = frozenset({"registry", "identity", "deployment", "observability", "ci", "cd", "models", "gateway", "finops",
                   "guardrails"})


def hub_document(controls: dict[str, Any]) -> dict[str, Any]:
    """The nested hub document from flat ``<box>.<path>`` fields (the box is dropped; numeric keys become lists).
    Two fields that land on one path (a value and a table, or two boxes) fail closed."""
    root: dict[str, Any] = {}
    for name, value in sorted(controls.items()):
        box, *parts = name.split(".")
        if box not in BOXES or not parts:
            continue
        node = root
        for part in parts[:-1]:
            node = node.setdefault(part, {})
            if not isinstance(node, dict):
                raise ValueError(f"control {name} nests under a value")
        if parts[-1] in node:
            raise ValueError(f"control {name} lands on a path another field already set")
        node[parts[-1]] = value

    def lists(node):
        if not isinstance(node, dict):
            return node
        items = {key: lists(value) for key, value in node.items()}
        if items and all(key.isdigit() for key in items):
            return [items[key] for key in sorted(items, key=int)]
        return items
    document = lists(root)
    if "max_tokens" in controls:  # the one owner of the hub's max_tokens; the bundle's model_request carries a copy
        document.setdefault("model_request", {})["max_tokens"] = controls["max_tokens"]
    return document


def flatten(box: str, document: Any, prefix: str = "") -> dict[str, Any]:
    """``<box>.<path>`` fields for one nested value; lists of scalars stay lists, lists of objects get indices."""
    path = f"{box}.{prefix}" if prefix else box
    if isinstance(document, dict):
        out: dict[str, Any] = {}
        for key, value in document.items():
            out.update(flatten(box, value, f"{prefix}.{key}" if prefix else key))
        return out
    if isinstance(document, list) and any(isinstance(item, dict) for item in document):
        out = {}
        for index, item in enumerate(document):
            out.update(flatten(box, item, f"{prefix}.{index}"))
        return out
    return {path: document}


def camel(snake: str) -> str:
    """``data_deletion_policy`` -> ``DataDeletionPolicy`` (the edition switch's CloudFormation parameter name)."""
    return "".join(part.title() for part in snake.split("_"))


# The closed edition switches (code reads each value by name, never the mode); an unknown or missing one fails closed.
EDITION_CHOICES = {
    "hardening_mode": {"demo", "production"},
    "policy_engine_mode": {"ENFORCE", "LOG_ONLY"},
    "iam_analysis": {"block", "report"},
    "aigp_agents_evaluations": {"on", "off"},
    "key_mode": {"per_purpose", "per_use_case"},
    "sdk_release": {"published", "signed-candidate"},  # build_bundle.py SDK input (gap 27)
    "model_fault_injection": {"on", "off"},  # Try the agent forced primary failure (E5)
    "report_live_reads": {"run", "skip"},  # DR35: a deploy's report-only wiring stages
    "use_case_approvers": {1, 2},
    "separation_of_duties": {True, False},
}


def edition(document: dict[str, Any]) -> dict[str, Any]:
    """ControlBundle.edition from a hub document's ``edition`` table: every switch as a string parameter. Every
    closed switch must hold an allowed value and the hook-up window 1 to 8 whole hours (fail closed)."""
    values = dict(document.get("edition") or {})
    wrong = sorted(name for name, allowed in EDITION_CHOICES.items()
                   if name not in values or type(values[name]) not in {type(item) for item in allowed}
                   or values[name] not in allowed)
    hours = values.get("onboarding_window_hours")
    if type(hours) is not int or not 1 <= hours <= 8:
        wrong.append("onboarding_window_hours")
    if "cognito_pool_id" in values:  # owner rule: the live-state register owns the pool ID (shared_identity.pool)
        raise ValueError("the edition must not name the Cognito pool; the live-state register owns its ID")
    if wrong:
        raise ValueError(f"the hub control set's deployment.edition fields {wrong} are missing or outside their "
                         "allowed values (control_seed.EDITION_CHOICES; onboarding_window_hours 1 to 8)")
    return {"mode": values["hardening_mode"], "key_mode": values.pop("key_mode"),
            "parameters": {camel(name): str(value).lower() if isinstance(value, bool) else str(value)
                           for name, value in values.items()}}


def seed_controls(mode: str, environment: str = "demo", path: Path = SEED) -> dict[str, Any]:
    """The seed's hub fields plus one edition's, for one save (``{environment}`` filled in the hub's names); an unknown
    edition fails closed."""
    if mode not in EDITIONS:
        raise ValueError(f"edition {mode!r} is not one of {EDITIONS}")
    data = json.loads(path.read_text(encoding="utf-8"))
    if data.get("schema") != "aigp.control-seed.v1":
        raise ValueError(f"{path.name} is not an aigp.control-seed.v1 document")
    return {name: value.replace("{environment}", environment) if isinstance(value, str) else value
            for name, value in {**data["hub"], **data["editions"][mode]}.items()}


def seed_document(mode: str, environment: str = "demo") -> dict[str, Any]:
    """The hub document the seed saves (tests and the seed preview; the live system reads the hub head)."""
    return hub_document(seed_controls(mode, environment))


def seeded(controls: dict[str, Any]) -> bool:
    """The head holds a hub-document field (a seeded or Controller-saved box field), so the head alone is the owner."""
    return any(name.split(".", 1)[0] in BOXES and "." in name for name in controls)


def bootstrap_controls(environment: str, head: dict[str, Any], hardening: Path | None = None) -> dict[str, Any]:
    """Before seed-hub: the seed's fields for hardening.toml's mode, the head's own fields over them. Only the first
    deploy reads this (the Console must exist before seed-hub can save the seed)."""
    import tomllib

    path = hardening or Path(__file__).resolve().parents[4] / "production/hardening.toml"
    mode = tomllib.loads(path.read_text(encoding="utf-8")).get("mode")
    return {**seed_controls(mode, environment), **head}


def seed_save(head: dict[str, Any] | None, mode: str, environment: str, *,
              reason: str = "seed hub control set") -> dict[str, Any]:
    """The ControlSetSave body: every seed field the head does not set yet, added to the head's own fields (a value the
    Controller already set always wins; rate.rpm and the like stay). ``head`` is GET /v1/control/layers?scope_ref=hub
    (None before hub v1)."""
    current = {item["field"]: item["hub"] for item in (head or {}).get("fields", ()) if item.get("hub") is not None}
    record = (head or {}).get("hub") or {}
    return {"level": "hub", "scope_ref": "hub", "expected_version": record.get("version", 0),
            "controls": {**seed_controls(mode, environment), **current}, "reason": reason}


__all__ = ["bootstrap_controls", "seeded", "BOXES", "EDITION_CHOICES", "SEED", "camel", "edition", "flatten", "hub_document", "seed_controls", "seed_document",
           "seed_save"]
