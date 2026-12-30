"""The use-case binding's values and plan refusals (T8.12), shared by host.py's plan and the provisioning flow (T8.13).

``parameters`` builds the values only from the use-case record, its stage prefixes and budget role names and the
platform's own outputs, and refuses any value outside the template's pattern. ``plan_refusals`` is what the plan of a
binding change set refuses: a removal, any replacement, a change to a create-time-only property
(change_set_results below, the one owner of that rule) and any change to the machine client after it was added
(add-only on the shared pool). ``body`` is the rendered binding template (infra/tools/use_case_binding.py template
for host.py, the pinned object version for the flow).
"""

from __future__ import annotations

import hashlib
import json
import os
import re
from collections.abc import Mapping
from pathlib import Path
from typing import Any

from aigp_console_api.build_review import RuleResult, RuleStatus

# The binding stack's aigp:capability: the flow that creates it (demo.toml demo-provisioning). Not the kit's use-case
# capability, which would also require aigp:stage on every binding resource.
CAPABILITY = "provisioning"


# The tag policy and the create-time-only list (moved from the retired hook-up flow); build_bundle.py ships both
# next to this module for the Lambda.

# F1.2: the one create-time-only list X-1 owns; the same rules tools/check_cfn.py --change-set applies.
# The Lambda zip has no infra/ folder, so build_bundle.py ships the same file next to this module.
_BUNDLED_CREATE_TIME_ONLY = Path(__file__).resolve().with_name("create-time-only.yaml")
CREATE_TIME_ONLY_FILE = (_BUNDLED_CREATE_TIME_ONLY if _BUNDLED_CREATE_TIME_ONLY.is_file()
                         else Path(__file__).resolve().parents[4] / "infra/create-time-only.yaml")

# The one tag policy (guard/tag-policy.json, value-owners id tag-policy); build_bundle.py ships it here for the Lambda.
_BUNDLED_TAG_POLICY = Path(__file__).resolve().with_name("tag-policy.json")
TAG_POLICY_FILE = (_BUNDLED_TAG_POLICY if _BUNDLED_TAG_POLICY.is_file()
                   else Path(__file__).resolve().parents[4] / "infra/guard/tag-policy.json")
# The use-case tag key: the kit tag the tag policy fills from UseCaseRef. Every module reads it from here.
USE_CASE_TAG = next(key for key, parameter in json.loads(TAG_POLICY_FILE.read_text(encoding="utf-8"))["kit"]
                    ["parameters"].items() if parameter == "UseCaseRef")


def required_tags(environment: str | None, capability: str, *, use_case_ref: str | None = None,
                  stage: str | None = None, policy: Mapping[str, Any] | None = None) -> dict[str, str]:
    """The tag policy's required tags of one stack, with the kit's use-case and stage tags when given (the hook-up
    stage stacks; host.py and live_state.py through live_state.required_tags). No environment: every required tag but
    aigp:environment. A missing capability, or a use case without its stage, raises ValueError."""
    policy = policy or json.loads(TAG_POLICY_FILE.read_text(encoding="utf-8"))
    if not capability:
        raise ValueError("the tag policy needs a capability (aigp:capability) for every stack")
    inputs = {"environment": environment, "capability": capability}
    tags = {key: rule["value"] if "value" in rule else inputs[rule["from"]]
            for key, rule in policy["required_tags"].items()}
    tags = {key: value for key, value in tags.items() if value}
    if use_case_ref or stage:
        if not (use_case_ref and stage):
            raise ValueError("a kit resource needs both its use case and its stage (aigp:use-case-ref, aigp:stage)")
        tags.update({USE_CASE_TAG: use_case_ref, "aigp:stage": stage})
    return tags


def load_create_time_only(path: Path | None = None) -> Mapping[str, Any]:
    """Read the list; a missing or malformed file fails closed (every change set is then refused)."""
    import yaml

    path = Path(os.environ.get("AIGP_CREATE_TIME_ONLY_FILE", CREATE_TIME_ONLY_FILE)) if path is None else path
    rules = yaml.safe_load(path.read_text(encoding="utf-8"))
    if not isinstance(rules, dict) or not isinstance(rules.get("properties"), dict) \
            or not isinstance(rules.get("no_replacement_prefixes"), list):
        raise ValueError(f"{path.name} is not a create-time-only list")
    return rules


def change_set_results(changes: list[Mapping[str, Any]], rules: Mapping[str, Any] | None = None) -> list[RuleResult]:
    """Refuse a change set that edits a create-time-only property or replaces a protected resource."""
    try:
        rules = load_create_time_only() if rules is None else rules
    except (OSError, ValueError) as error:
        return [_rule("hub:create_time_only", RuleStatus.UNKNOWN, f"the create-time-only list is unreadable: {error}")]
    prefixes = tuple(rules["no_replacement_prefixes"])
    results = []
    for change in changes:
        resource = change.get("ResourceChange") or {}
        kind, name = resource.get("ResourceType", ""), resource.get("LogicalResourceId", "?")
        if resource.get("Action") != "Modify":
            continue
        frozen = set(rules["properties"].get(kind) or ())
        touched = sorted({str((detail.get("Target") or {}).get("Name") or "").split(".", 1)[0]
                          for detail in resource.get("Details") or []
                          if (detail.get("Target") or {}).get("Attribute") == "Properties"} & frozen)
        replaced = resource.get("Replacement") in {"True", "Conditional"} and kind.startswith(prefixes)
        if touched or replaced:
            reason = (f"{name} changes create-time-only {', '.join(touched)}" if touched
                      else f"{name} ({kind}) would be replaced ({resource.get('Replacement')})")
            results.append(_rule(f"hub:create_time_only:{name}", RuleStatus.MISSING, reason))
    return results or [_rule("hub:create_time_only", RuleStatus.MET)]


# The one key pattern a kit may create itself (v14, v24, v32); use_case_kit.py checks kits against it.
BUILD_USE_CASE_KEY_PATTERN = "key-policy:build-use-case-v1"
STAGE_STACK_PREFIX = "aigp-hookup-"  # every kit stage stack; the test-call role reads only these (demo.toml derives it)


def stage_stack_name(use_case_ref: str, stage: str, attempt_seq: int) -> str:
    """A kit stage stack's name: the prefix, the use case (at most 80 characters with a digest suffix) and the stage."""
    clean = re.sub(r"[^A-Za-z0-9_-]", "-", use_case_ref)
    tail = f"-{stage}-{attempt_seq}"
    if len(clean) + len(tail) > 80:
        suffix = "-" + hashlib.sha256(use_case_ref.encode()).hexdigest()[:12]
        clean = clean[: 80 - len(tail) - len(suffix)] + suffix
    return STAGE_STACK_PREFIX + (clean + tail).rsplit("-", 1)[0]


def _rule(rule_id: str, status: RuleStatus, reason: str = "") -> RuleResult:
    return RuleResult(rule_id=rule_id, source="hub", status=status, reason=reason, blocking=True)


class KmsSignatureVerifier:
    """The ``SignatureVerifier`` port on KMS ``Verify`` (DIGEST of the DSSE pre-authentication bytes)."""

    def __init__(self, client) -> None:
        self._client = client

    def verify(self, payload: bytes, *, signature: bytes, key_id: str, algorithm: str) -> None:
        """Verify a KMS signature over the payload's SHA-256 with the named key; raise ValueError otherwise."""
        result = self._client.verify(KeyId=key_id, Message=hashlib.sha256(payload).digest(), MessageType="DIGEST",
                                     Signature=signature, SigningAlgorithm=algorithm)
        if not result.get("SignatureValid") or result.get("KeyId") != key_id:
            raise ValueError("KMS did not verify the kit signature")


class BindingRefused(ValueError):
    """A binding value or plan the render path refuses (fail closed)."""


def stack_name(use_case_id: str, environment: str) -> str:
    return f"aigp-{environment}-uc-{use_case_id}"


def stage_role_name(use_case_id: str, environment: str, stage: str) -> str:
    """The binding's named stage role (the template's <Stage>StageRoleName; use_case_resources checks it is gone)."""
    return f"aigp-{environment}-stage-{use_case_id}-{stage}"


def stack_tags(environment: str) -> list[dict[str, str]]:
    """The binding change set's stack Tags: the tag policy's required tags (required_tags, the one rule)."""
    return [{"Key": key, "Value": value} for key, value in sorted(required_tags(environment, CAPABILITY).items())]


def parameters(record, *, environment: str, prefixes: dict[str, str], budget_roles: list[str],
               platform: dict[str, str], body: dict[str, Any]) -> dict[str, str]:
    """The binding's values for one use case (``record``: a use_case_registry.UseCase). ``prefixes`` are the kit
    manifest's stage ResourcePrefixes, ``budget_roles`` its Runtime and KB role names, ``platform`` the platform
    outputs and Control values (boundary, keys, pool, resource server, hub models and budget, approver)."""
    declared = body["Parameters"]
    # The template's stages (one role parameter each, like use-case-key.yaml); the hub owns the stage list itself.
    stages = [name.removesuffix("StageRoleName").lower() for name in declared if name.endswith("StageRoleName")]
    if set(prefixes) != set(stages):
        raise BindingRefused(f"{record.id}: the kit must name the stages {stages}, not {sorted(prefixes)}")
    values = {
        "UseCaseId": record.id, "UseCaseRef": record.use_case_ref, "ApplicationRef": record.application_ref,
        "EnvironmentRef": f"environment:{environment}", "AuthorityScopeRef": record.environment_scope_ref(environment),
        **{f"{stage.capitalize()}ResourcePrefix": prefixes[stage] for stage in stages},
        **{f"{stage.capitalize()}StageRoleName": stage_role_name(record.id, environment, stage) for stage in stages},
        "RepositoryName": f"aigp-{environment}-{record.id}", "BudgetName": f"aigp-{environment}-{record.id}",
        "BudgetTargetRoleNames": ",".join(budget_roles), **platform}
    if set(values) != set(declared):
        raise BindingRefused(f"{record.id}: binding values {sorted(set(values) ^ set(declared))} do not match the template")
    from aigp_delivery.deployment.provisioning.cloudformation_review import (
        CloudFormationInput,
        validate_cloudformation_parameters,
    )
    try:
        validate_cloudformation_parameters(declared, tuple(CloudFormationInput(key=key, value=str(value))
                                                           for key, value in values.items()))
    except ValueError as error:
        raise BindingRefused(f"{record.id}: {error}") from error
    return {key: str(value) for key, value in values.items()}


def plan_refusals(changes: list[dict[str, Any]]) -> list[str]:
    """Why a binding change set (DescribeChangeSet ``Changes``) may not run; empty when it may."""
    found = [result.reason for result in change_set_results(changes) if result.status != "met"]
    for change in changes:
        resource = change.get("ResourceChange") or {}
        name, action = resource.get("LogicalResourceId", "?"), resource.get("Action")
        if action == "Remove":
            found.append(f"{name} would be removed")
        elif resource.get("Replacement", "False") != "False":
            found.append(f"{name} would be replaced ({resource.get('Replacement')})")
        elif action != "Add" and resource.get("ResourceType") == "AWS::Cognito::UserPoolClient":
            found.append(f"{name}: the machine client is add-only on the shared pool ({action})")
    return sorted(set(found))


__all__ = ["BindingRefused", "parameters", "plan_refusals", "stack_name"]
