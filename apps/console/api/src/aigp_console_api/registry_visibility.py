"""What a registry search may show the caller (roadmap 3.J): their scopes, the allowed kinds, and each record's digest check.

Decided in code after the Agent Registry search and before the Registry Search agent sees anything:

- Scope: a record is shown only when its ``customMetadata.use_case`` is a scope the caller may read, or the hub scope
  (AIGP's own records). A record without a use case is hidden.
- Kind: only record types in the hub control-store field ``registry.allowed_record_kinds`` (a list; spokes and use cases
  may only narrow it). Unset means ``DEFAULT_ALLOWED_KINDS``; a value that is not a list of strings shows nothing.
- Signature: the same rule the hook-up gate applies (``registry_result`` ``registry_artifact_differs``): the record's
  ``artifact_digest`` must be the digest the platform signed or shipped. ``verified`` when it matches, ``differs`` when
  it does not, ``unknown`` when the Console holds no signed digest for the record. Each record carries its status.
"""
from __future__ import annotations

import hashlib
import json
from collections.abc import Callable, Iterable, Mapping
from pathlib import Path
from typing import Any

import yaml

from aigp_console_api.build_review import RuleResult, RuleStatus
from aigp_console_api.native_stack_checks import _Loader
from aigp_console_api.spokes import REGISTRY_REQUIRED_FIELDS
from aigp_delivery.deployment.hookup_kit import RegistryRecordRef

ALLOWED_KINDS_FIELD = "registry.allowed_record_kinds"
DEFAULT_ALLOWED_KINDS = ("AGENT", "CUSTOM", "GATEWAY", "MCP", "SKILL")  # every AWS Agent Registry record type
AIGP_AGENTS = Path(__file__).resolve().parent / "aigp_agents" / "agents"


class RegistryKindsInvalid(ValueError):
    """The hub's allowed record kinds are not a list of strings; nothing is shown."""


def allowed_kinds(state) -> frozenset[str]:
    """The record types the hub control set allows (``control_sets.heads``), else the default list."""
    from aigp_console_api.control_sets import HUB, heads

    hub = heads(state).get(HUB)
    value = hub.controls.get(ALLOWED_KINDS_FIELD) if hub else None
    if value is None:
        return frozenset(DEFAULT_ALLOWED_KINDS)
    if not isinstance(value, list | tuple) or not all(isinstance(item, str) for item in value):
        raise RegistryKindsInvalid(f"The hub control {ALLOWED_KINDS_FIELD} is not a list of record types: {value!r}")
    return frozenset(item.upper() for item in value)


def aigp_agent_digest(name: str) -> str | None:
    """The shipped agent file's sha256, the digest ``use_case_kit.aigp_agent_manifests`` publishes for ``aigp.<id>``."""
    agent_id = name.removeprefix("aigp.")
    path = AIGP_AGENTS / f"{agent_id}.toml"
    if not name.startswith("aigp.") or not agent_id.replace("_", "").isalnum() or not path.is_file():
        return None
    return "sha256:" + hashlib.sha256(path.read_bytes()).hexdigest()


def signature(record: dict, *, hub_scope_ref: str | None,
              signed_digests: Callable[[str], Iterable[str]]) -> str:
    """``verified``, ``differs`` or ``unknown`` for one record's ``artifact_digest``."""
    use_case = record.get("use_case")
    expected = ({aigp_agent_digest(record.get("name") or "")} - {None} if use_case == hub_scope_ref
                else set(signed_digests(use_case)))
    if not expected:
        return "unknown"
    return "verified" if record.get("artifact_digest") in expected else "differs"


def visible_records(records: Iterable[dict], *, scopes: Iterable[str], hub_scope_ref: str | None,
                    kinds: frozenset[str], signed_digests: Callable[[str], Iterable[str]] = lambda _ref: ()) -> list:
    """The records the caller may see, each with its ``signature`` status."""
    readable = set(scopes) | ({hub_scope_ref} if hub_scope_ref else set())
    return [{**item, "signature": signature(item, hub_scope_ref=hub_scope_ref, signed_digests=signed_digests)}
            for item in records
            if item.get("use_case") in readable and (item.get("record_type") or "").upper() in kinds]


# The registry gate (moved from the retired hook-up flow): only an APPROVED record of exactly the deployed digest passes.
REGISTRY_RULE = "hub:registry_approved"
# GetRegistryRecord(registry id, record id) on the stage's Agent Registry (AgentRegistryControlPlane.get_record).
RegistryGet = Callable[[str, str], Mapping[str, Any]]


# The gate's refusal codes (``aigp explain <code>`` reads this table): code -> cause.
REGISTRY_REFUSALS = {
    "registry_record_missing": "no registry record for the artifact: the hook-up input registry_record_ids names none, "
                               "or the kit has no registry artifact",
    "registry_unreachable": "registry unreachable: no stage registry, or GetRegistryRecord failed (fail closed)",
    "registry_record_not_approved": "record not approved: its status is not APPROVED",
    "registry_record_differs": "record differs from the approved name or version the request names",
    "registry_artifact_differs": "artifact differs from approved: customMetadata.artifact_digest is another digest",
    "registry_artifact_unknown": "registry_record_ids names an artifact this kit does not deploy",
}


def _registry_refusal(artifact: str, digest: str, entry: Any, registry_id: str | None,
                      get_record: RegistryGet | None) -> str:
    """Why one artifact may not reach Execution, ending in its code ("" when its record is APPROVED and matches)."""
    if entry is None:
        return f"no registry record for {artifact} [registry_record_missing]"
    try:
        ref = RegistryRecordRef.model_validate(entry)
    except ValueError:
        return f"no registry record for {artifact} (malformed entry) [registry_record_missing]"
    if not registry_id or get_record is None:
        return f"registry unreachable for {artifact}: no Agent Registry for this stage [registry_unreachable]"
    try:
        record = get_record(registry_id, ref.record_id)
    except Exception as error:  # fail closed: any lookup failure refuses, never reads as approved
        return f"registry unreachable for {artifact}: {error_code(error)} [registry_unreachable]"
    if record.get("status") != "APPROVED":
        return f"record not approved for {artifact} ({record.get('status') or 'no status'}) [registry_record_not_approved]"
    if (record.get("name"), record.get("recordVersion")) != (ref.name, ref.record_version):
        return f"record differs from the approved name or version for {artifact} [registry_record_differs]"
    if (record.get("customMetadata") or {}).get("artifact_digest") != digest:
        return f"artifact differs from approved for {artifact} [registry_artifact_differs]"
    return ""


def registry_result(deployed: Mapping[str, str], records: Mapping[str, Any] | None, *, registry_id: str | None,
                    get_record: RegistryGet | None) -> RuleResult:
    """Only an APPROVED Agent Registry record of this stage's registry, of exactly this package digest, deploys.

    ``deployed``: artifact ref -> the digest being deployed (``registry_deployed``: every artifact at the kit digest).
    ``records`` is the hook-up input ``registry_record_ids``: artifact ref -> ``RegistryRecordRef``.
    A missing map or entry, an entry for another artifact, no artifact at all, or any registry error refuses.
    """
    records = records if isinstance(records, Mapping) else {}
    if not deployed:
        return _rule(REGISTRY_RULE, RuleStatus.MISSING, "the kit has no registry artifact [registry_record_missing]")
    reasons = [_registry_refusal(artifact, digest, records.get(artifact), registry_id, get_record)
               for artifact, digest in deployed.items()]
    reasons += [f"{artifact} is not an Execution artifact of this kit [registry_artifact_unknown]"
                for artifact in sorted(set(records) - set(deployed))]
    reasons = [item for item in reasons if item]
    return _rule(REGISTRY_RULE, RuleStatus.MISSING if reasons else RuleStatus.MET, "; ".join(reasons)[:1000])


# --- The record design (Control owns it; Build reads it; Control approves only when it is met) -------------------------

RECORD_DESIGN_RULE = "hub:registry_record_design"
NAME_PREFIX_FIELD = "registry.record.name_prefix"  # "{use_case}" is the use-case ID
REQUIRED_FIELDS_FIELD = REGISTRY_REQUIRED_FIELDS  # RegistryRecord properties; a lower level may only add (ADD_ONLY)
# The registry's custom metadata schema (agent-registry.yaml, Control's): its required keys are every record's.
# build_bundle.py ships the template next to this module for the Lambda; the checkout reads the source.
_BUNDLED_SCHEMA = Path(__file__).resolve().with_name("agent-registry.yaml")
REGISTRY_TEMPLATE = (_BUNDLED_SCHEMA if _BUNDLED_SCHEMA.is_file()
                     else Path(__file__).resolve().parents[3] / "infra/templates/agent-registry.yaml")


def required_metadata(path: Path = REGISTRY_TEMPLATE) -> tuple[str, ...]:
    """The ``required`` keys of the registry's DefaultSchema (Mappings.CustomMetadata.DefaultSchema.Json)."""
    template = yaml.load(path.read_text(encoding="utf-8"), Loader=_Loader)  # noqa: S506 - SafeLoader subclass
    return tuple(json.loads(template["Mappings"]["CustomMetadata"]["DefaultSchema"]["Json"])["required"])


def _literal(template: dict, value):
    """A literal value, or a Ref to a parameter's Default; None when it is any other intrinsic (unknown)."""
    if isinstance(value, dict) and set(value) == {"Ref"}:
        value = (template.get("Parameters") or {}).get(value["Ref"], {}).get("Default")
    return None if isinstance(value, dict | list) else value


def record_design_result(template_text: str | None, use_case_ref: str, controls: Mapping[str, Any],
                         metadata: Iterable[str] | None = None) -> RuleResult:
    """Met when every AWS::AgentRegistry::RegistryRecord of the candidate template has an allowed RecordType, a Name
    with the design's prefix, every required record field and every required custom metadata key, and
    ``customMetadata.use_case`` is the use case. Missing names each gap; a value only an intrinsic gives is unknown."""
    try:
        template = yaml.load(template_text or "", Loader=_Loader)  # noqa: S506 - SafeLoader subclass
        keys = tuple(required_metadata() if metadata is None else metadata)
    except Exception as error:  # an unreadable template or schema cannot be told
        return _rule(RECORD_DESIGN_RULE, RuleStatus.UNKNOWN, f"cannot read the template or the registry schema: {error}")
    resources = (template or {}).get("Resources") if isinstance(template, dict) else None
    records = {name: item.get("Properties") or {} for name, item in (resources or {}).items()
               if isinstance(item, dict) and item.get("Type") == "AWS::AgentRegistry::RegistryRecord"}
    if not records:
        return _rule(RECORD_DESIGN_RULE, RuleStatus.MISSING, "the stack creates no AWS::AgentRegistry::RegistryRecord")
    kinds = controls.get(ALLOWED_KINDS_FIELD) or DEFAULT_ALLOWED_KINDS
    prefix = controls.get(NAME_PREFIX_FIELD)
    prefix = prefix.replace("{use_case}", use_case_ref.removeprefix("use-case:")) if isinstance(prefix, str) else None
    fields = controls.get(REQUIRED_FIELDS_FIELD) or ()
    missing, unknown = [], []
    for name, properties in sorted(records.items()):
        kind = _literal(template, properties.get("RecordType"))
        if kind is None:
            unknown.append(f"{name}: RecordType is not a literal")
        elif kind not in kinds:
            missing.append(f"{name}: RecordType {kind} is not in {list(kinds)}")
        record_name = _literal(template, properties.get("Name"))
        if prefix is not None and record_name is None:
            unknown.append(f"{name}: Name is not a literal")
        elif prefix is not None and not str(record_name).startswith(prefix):
            missing.append(f"{name}: Name {record_name} does not start with {prefix}")
        missing += [f"{name}: {field} is not set" for field in fields if properties.get(field) in (None, "", [], {})]
        metadata_values = properties.get("CustomMetadata") or {}
        metadata_values = metadata_values if isinstance(metadata_values, dict) else {}
        missing += [f"{name}: customMetadata.{key} is not set" for key in keys if key not in metadata_values]
        if "use_case" in metadata_values:
            value = _literal(template, metadata_values["use_case"])
            if value is None:
                unknown.append(f"{name}: customMetadata.use_case is not a literal")
            elif value != use_case_ref:
                missing.append(f"{name}: customMetadata.use_case is {value}, not {use_case_ref}")
    if missing:
        return _rule(RECORD_DESIGN_RULE, RuleStatus.MISSING, "; ".join(missing + unknown)[:1000])
    if unknown:
        return _rule(RECORD_DESIGN_RULE, RuleStatus.UNKNOWN, "; ".join(unknown)[:1000])
    return _rule(RECORD_DESIGN_RULE, RuleStatus.MET)


def record_design_items(template_text: str | None, use_case_ref: str, controls: Mapping[str, Any],
                        metadata: Iterable[str] | None = None) -> tuple[dict, ...]:
    """A30: the record design ``record_design_result`` checks, one item per rule (rule, required, in_draft, status
    met, missing or unknown), over every AWS::AgentRegistry::RegistryRecord of the draft's template."""
    try:
        template = yaml.load(template_text or "", Loader=_Loader)  # noqa: S506 - SafeLoader subclass
        keys = tuple(required_metadata() if metadata is None else metadata)
    except Exception as error:  # an unreadable template or schema cannot be told
        return ({"rule": "Record design", "required": "a readable template and registry schema",
                 "in_draft": str(error)[:2048], "status": "unknown"},)
    resources = (template.get("Resources") if isinstance(template, dict) else None) or {}
    records = [item.get("Properties") or {} for item in resources.values()
               if isinstance(item, dict) and item.get("Type") == "AWS::AgentRegistry::RegistryRecord"]
    if not records:
        return ({"rule": "Registry record", "required": "AWS::AgentRegistry::RegistryRecord",
                 "in_draft": "none in the template", "status": "missing"},)
    kinds = controls.get(ALLOWED_KINDS_FIELD) or DEFAULT_ALLOWED_KINDS
    prefix = controls.get(NAME_PREFIX_FIELD)
    prefix = prefix.replace("{use_case}", use_case_ref.removeprefix("use-case:")) if isinstance(prefix, str) else None

    def item(rule, required, values, ok):
        shown = [str(value) for value in values]
        status = "unknown" if None in values else "met" if all(ok(value) for value in values) else "missing"
        return {"rule": rule, "required": required[:2048], "in_draft": ", ".join(shown)[:2048], "status": status}

    items = [item("Record type", ", ".join(kinds), [_literal(template, p.get("RecordType")) for p in records],
                  lambda value: value in kinds)]
    if prefix is not None:
        items.append(item("Name prefix", prefix, [_literal(template, p.get("Name")) for p in records],
                          lambda value: str(value).startswith(prefix)))
    for field in controls.get(REQUIRED_FIELDS_FIELD) or ():
        items.append(item(f"Required field: {field}", "set, not empty",
                          ["not set" if p.get(field) in (None, "", [], {}) else "set" for p in records],
                          lambda value: value == "set"))
    metadata_values = [p.get("CustomMetadata") if isinstance(p.get("CustomMetadata"), dict) else {} for p in records]
    present = [sum(key in values for key in keys) for values in metadata_values]
    items.append({"rule": "Required metadata keys", "required": ", ".join(keys)[:2048],
                  "in_draft": ", ".join(f"{count} of {len(keys)} present" for count in present),
                  "status": "met" if all(count == len(keys) for count in present) else "missing"})
    if "use_case" in keys:
        items.append(item("use_case value", use_case_ref,
                          [_literal(template, values["use_case"]) if "use_case" in values else "not set"
                           for values in metadata_values], lambda value: value == use_case_ref))
    return tuple(items)


def error_code(error: Exception) -> str:
    """Return an AWS error's code, or the exception class name."""
    response = getattr(error, "response", None)
    return (response or {}).get("Error", {}).get("Code") or type(error).__name__


def _rule(rule_id: str, status: RuleStatus, reason: str = "") -> RuleResult:
    return RuleResult(rule_id=rule_id, source="hub", status=status, reason=reason, blocking=True)


__all__ = ["ALLOWED_KINDS_FIELD", "DEFAULT_ALLOWED_KINDS", "RegistryKindsInvalid", "allowed_kinds",
           "aigp_agent_digest", "signature", "visible_records", "REGISTRY_REFUSALS", "REGISTRY_RULE",
           "registry_result", "RECORD_DESIGN_RULE", "NAME_PREFIX_FIELD", "REQUIRED_FIELDS_FIELD", "required_metadata",
           "record_design_result", "record_design_items"]
