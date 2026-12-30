"""X-5: the Guard hook template and its rules (offline)."""

from __future__ import annotations

import copy
import fnmatch
import json
import shutil
import subprocess
from pathlib import Path

import pytest
from cfnlint.decode import decode

from tests.support.live_values import require_live_files

ROOT = Path(__file__).resolve().parents[2]
INFRA = ROOT / "apps/console/infra"

GUARD = shutil.which("cfn-guard")
needs_guard = pytest.mark.skipif(GUARD is None, reason="cfn-guard binary not installed")
# Stacks in the demo account that are not ours to guard (other demos, shared resources).
# Live stacks outside this environment (the old environment and shared ones): never targeted.
NOT_NP = ("eaip-shared-gateway", "eaip-shared-gateway-execution", "eaip-shared-identity-pool",
          "eaip-console-shared-identity", "eaip-agentic-harness-packages", "onboarding-agent-source",
          "eaip-console-shared", "eaip-np", "other-demo-np-stack", "eaip-np2-console")


def _parsed(path: Path) -> dict:
    parsed, errors = decode(str(path))
    assert not errors, path
    return json.loads(json.dumps(parsed))


def _hooks() -> dict[str, dict]:
    from apps.console.infra.tools import iam_render as render
    resources = render.fold_environment(_parsed(INFRA / "templates/guard-hook.yaml"), "demo")["Resources"]  # as demo plans it
    return {name: body["Properties"] for name, body in resources.items()
            if body["Type"] == "AWS::CloudFormation::GuardHook"}


def _targeted(filters: dict, stack: str, own: str = "aigp-demo-guard-hook") -> bool:
    """Hook stack-name filter semantics: Include matches and no Exclude matches (* and ? wildcards)."""
    names = filters["StackNames"]
    exclude = [own if item == {"Ref": "AWS::StackName"} else item for item in names.get("Exclude", [])]
    return (any(fnmatch.fnmatchcase(stack, item) for item in names["Include"])
            and not any(fnmatch.fnmatchcase(stack, item) for item in exclude))


def test_stack_filter_targets_only_demo_stacks_and_never_delete():
    require_live_files("apps/console/infra/config/shared-identity-do-not-delete.json")
    hooks = _hooks()
    assert set(hooks) == {"StackGuardHook", "ResourceGuardHook"}
    demo_stacks = ["aigp-demo-console", "aigp-demo-gw-foundation", "aigp-demo-identity", "aigp-demo-hookup",
                 "aigp-demo-console-artifacts", "aigp-demo-stage-dev"]
    do_not_delete = json.loads((INFRA / "config/shared-identity-do-not-delete.json").read_text())
    stack_items = [item["match"].split(":stack/")[1].split("/")[0]
                   for item in do_not_delete["items"] if item["kind"] == "cloudformation-stack"
                   and item.get("owner") != "aigp-demo"]  # demo's own retained stacks stay guarded
    for props in hooks.values():
        filters = props["StackFilters"]
        assert filters["FilteringCriteria"] == "ALL" and "StackRoles" not in filters
        assert filters["StackNames"]["Include"] == ["aigp-demo-*"]
        assert "DELETE" not in props["TargetFilters"]["Actions"]
        assert all(_targeted(filters, name) for name in demo_stacks)
        assert not any(_targeted(filters, name) for name in NOT_NP)
        assert not _targeted(filters, "aigp-demo-guard-hook")  # the hook never guards its own stack
        for pattern in stack_items:  # the shared do-not-delete stacks (X-11) are never targeted
            assert not _targeted(filters, pattern.replace("*", "x")), pattern


@needs_guard
def test_template_guard_refuses_a_wider_filter_and_delete(tmp_path):
    rules = INFRA / "guard/guard-hook.guard"
    template = _parsed(INFRA / "templates/guard-hook.yaml")
    assert _guard(tmp_path, [rules], template) == 0
    wide = copy.deepcopy(template)
    wide["Resources"]["StackGuardHook"]["Properties"]["StackFilters"]["StackNames"]["Include"] = ["aigp-*"]
    assert _guard(tmp_path, [rules], wide) != 0
    delete = copy.deepcopy(template)
    delete["Resources"]["ResourceGuardHook"]["Properties"]["TargetFilters"]["Actions"].append("DELETE")
    assert _guard(tmp_path, [rules], delete) != 0


def _guard(tmp_path: Path, rules: list[Path], data: dict) -> int:
    path = tmp_path / "input.json"
    path.write_text(json.dumps(data))
    command = [GUARD, "validate", "--data", str(path), "--show-summary", "none"]
    for rule in rules:
        command += ["--rules", str(rule)]
    return subprocess.run(command, capture_output=True, text=True).returncode


def _bundle(tmp_path: Path) -> list[Path]:
    """The stack hook's rule files (the bundle the hook loads)."""
    return [INFRA / "guard/common.guard", INFRA / "guard-hook/stack.guard"]


@needs_guard
@pytest.mark.parametrize("template", sorted(p.name for p in (INFRA / "templates").glob("*.yaml")))
def test_stack_hook_passes_every_template_as_a_no_change_update(tmp_path, template):
    """Isolated rung: a re-deploy of any current template is not refused (live demo stacks stay deployable)."""
    body = _parsed(INFRA / "templates" / template)
    assert _guard(tmp_path, _bundle(tmp_path), {**body, "Previous": body}) == 0
    assert _guard(tmp_path, _bundle(tmp_path), body) == 0  # create: no Previous


@needs_guard
def test_stack_hook_refuses_retain_to_delete(tmp_path):
    before = {"Resources": {"Data": {"Type": "AWS::S3::Bucket", "DeletionPolicy": "Retain",
                                     "UpdateReplacePolicy": "Retain", "Properties": {}}}}
    after = copy.deepcopy(before)
    after["Resources"]["Data"]["DeletionPolicy"] = "Delete"
    assert _guard(tmp_path, _bundle(tmp_path), {**after, "Previous": before}) != 0
    assert _guard(tmp_path, _bundle(tmp_path), {**before, "Previous": before}) == 0


PROTECTED = [
    ("AWS::DynamoDB::Table", {"DeletionProtectionEnabled": True}, {"DeletionProtectionEnabled": "false"}),
    ("AWS::DynamoDB::Table", {"PointInTimeRecoverySpecification": {"PointInTimeRecoveryEnabled": "true"}},
     {"PointInTimeRecoverySpecification": {"PointInTimeRecoveryEnabled": False}}),
    ("AWS::S3::Bucket", {"VersioningConfiguration": {"Status": "Enabled"}},
     {"VersioningConfiguration": {"Status": "Suspended"}}),
    ("AWS::Cognito::UserPool", {"DeletionProtection": "ACTIVE"}, {"DeletionProtection": "INACTIVE"}),
    ("AWS::RDS::DBCluster", {"DeletionProtection": True}, {}),
]


@needs_guard
@pytest.mark.parametrize(("kind", "before", "after"), PROTECTED)
def test_resource_hook_refuses_lowering_data_protection(tmp_path, kind, before, after):
    rules = [INFRA / "guard-hook/resource.guard"]
    old = {"R": {"Type": kind, "Properties": before}}
    assert _guard(tmp_path, rules, {"Resources": {"R": {"Type": kind, "Properties": after}}, "Previous": old}) != 0
    assert _guard(tmp_path, rules, {"Resources": old, "Previous": old}) == 0
    assert _guard(tmp_path, rules, {"Resources": {"R": {"Type": kind, "Properties": after}}}) == 0  # create
