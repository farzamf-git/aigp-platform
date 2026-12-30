"""Forward-looking permissions gate: every role a planned step acts as is checked BEFORE it runs.

The plan is the batch files (config/live-batches/*.toml) and the stack steps they name (config/demo.toml), plus the
hook-up flow's kit stack (AIGP's use-case template and the onboarding-agent kit fragments). For every role a planned
template defines, the role is in the IAM catalog; for every resource those templates touch, each run-time role
(catalog ``runtime_for``) maps and is granted what the IAM module's ``run_time_permissions`` give that resource, and
when the requirement acts on a customer managed key the resource names (e.g. a Guardrail's ``KmsKeyArn``), the role's
grant resolves to that key and the KMS matrix has the row. Today's examples: the Gateway calling the kit's Lambda
(attempt 7) and the interceptors applying a Guardrail encrypted with the use-case key. Hermetic; the live half is the
deploy preflight's ``iam:SimulatePrincipalPolicy`` on the real roles (tools/deploy_preflight.py).
"""

from __future__ import annotations

import sys
import tomllib
from pathlib import Path
from typing import Any

import yaml

from aigp_delivery.iam.manifest import load_run_time_permissions
from aigp_delivery.iam.manifest.compiler import (
    _load_cloudformation,
    cloudformation_role_statements,
)
from aigp_delivery.iam.manifest.run_time import applies

sys.path.insert(0, str(Path(__file__).parent))
import test_aigp_iam_catalog as catalog_gate  # noqa: E402  (its KMS key resolution and matrix rows)
import test_deploy_coverage as coverage  # noqa: E402  (its templates, catalog and kit readers; one owner)

from tests.support.live_values import require_live_files

ROOT, INFRA, AIGP = coverage.ROOT, coverage.INFRA, coverage.AIGP
require_live_files()  # demo.toml: absent from the public export
AIGP_ENV = tomllib.loads((INFRA / "config/demo.toml").read_text(encoding="utf-8"))
# host.py up deploys these two stacks itself (no [stack_steps] entry).
UP_STACKS = {"aigp-demo-console": "apps/console/infra/templates/console.yaml",
             "aigp-demo-identity": "apps/console/infra/templates/shared-identity.yaml"}
KIT_STAGE = "kit"  # the hook-up flow's stage stack (aigp-hookup-<use case>-<stage>), applied by a stage role


def planned_steps() -> dict[str, list[str]]:
    """Batch step -> the templates it deploys (stack steps by --step, host.py up by its stacks)."""
    by_stack = {step["stack"]: step["template"] for step in AIGP_ENV["stack_steps"].values()} | UP_STACKS
    planned: dict[str, list[str]] = {}
    for batch in sorted((INFRA / "config/live-batches").glob("*.toml")):
        for step in tomllib.loads(batch.read_text(encoding="utf-8")).get("steps", []):
            command = step["command"]
            if "--step" in command:
                planned[step["name"]] = [AIGP_ENV["stack_steps"][command[command.index("--step") + 1]]["template"]]
            elif step.get("stacks"):
                planned[step["name"]] = [by_stack[stack] for stack in step["stacks"] if stack in by_stack]
    # The stack steps the retired batch-1 file ran, in its order (aigp_deploy up runs them now).
    for name in ("demo-gw-execution-role", "demo-gw-foundation", "demo-agent-registry",
                 "demo-audit-archive", "demo-budget-backstop", "demo-bedrock-invocation-logging",
                 "demo-agentcore-data-events"):
        planned.setdefault(name, [AIGP_ENV["stack_steps"][name]["template"]])
    planned.setdefault("demo-up-1", list(UP_STACKS.values()))
    planned[KIT_STAGE] = ["apps/console/infra/templates/use-case-dedicated-services.yaml"]
    return planned


def _template_resources(path: str) -> dict[str, Any]:
    full = (ROOT / path).resolve()
    return (_load_cloudformation(full).get("Resources") or {}) if full.is_file() else {}


def _key_parameter(value: Any) -> str | None:
    return value["Ref"] if isinstance(value, dict) and isinstance(value.get("Ref"), str) else None


# Types whose run-time principal is the resource's own role (the property naming it, followed through versions to the
# function); every other type's run-time role is the catalog role that declares it in ``runtime_for``.
OWN_ROLE = {"AWS::Lambda::Function": "Role", "AWS::StepFunctions::StateMachine": "RoleArn",
            "AWS::Lambda::EventSourceMapping": "FunctionName"}


def _target(value: Any) -> str | None:
    if isinstance(value, dict) and isinstance(value.get("Ref"), str):
        return value["Ref"]
    found = value.get("Fn::GetAtt") if isinstance(value, dict) else None
    return (found[0] if isinstance(found, list) else str(found).split(".")[0]) if found else None


def own_role(resources: dict[str, Any], kind: str, properties: dict[str, Any]) -> str | None:
    """The logical id of the role a function, state machine or event source mapping runs as (same template)."""
    name = _target(properties.get(OWN_ROLE[kind]))
    for _ in range(3):  # mapping -> version -> function -> role
        body = resources.get(name or "", {})
        if body.get("Type") == "AWS::IAM::Role":
            return name
        props = body.get("Properties") or {}
        name = _target(props.get("Role") or props.get("FunctionName"))
    return None


def _kit_fragments() -> list[tuple[str, dict[str, Any]]]:
    """(type, properties) of a neutral use case's own resources (test_deploy_coverage.USE_CASE_FIXTURE)."""
    bodies = [coverage.USE_CASE_FIXTURE]
    return [(item["Type"], item.get("Properties") or {}) for body in bodies
            for item in (body.get("Resources") or {}).values() if isinstance(item, dict)]


def forward_findings(planned: dict[str, list[str]], catalog: dict[str, Any], templates: dict[str, dict[str, Any]],
                     matrix: dict[str, list[dict]], refs: dict[str, Any], kit=None, permissions=None) -> list[str]:
    permissions = load_run_time_permissions(AIGP) if permissions is None else permissions
    kit = _kit_fragments() if kit is None else kit
    roles = {role["definition_source"]: role for role in catalog["roles"]}
    aigp = yaml.safe_load(AIGP.read_text(encoding="utf-8"))
    actions_of = {item["ref"]: set(item["actions"]) for item in [*aigp["requirements"], *catalog["requirements"]]}

    def maps(role: dict[str, Any], item) -> bool:
        """The ref itself, or consumer requirements of the role that hold every action the page names."""
        needed = set(item.actions) or actions_of[item.requirement]
        return item.requirement in role["requirements"] or needed <= set().union(
            *(actions_of.get(ref, set()) for ref in role["requirements"]))

    findings: set[str] = set()
    touched: list[tuple[str, str | None, str, dict[str, Any]]] = []  # (step, template, type, raw properties)
    for step, paths in planned.items():
        for path in paths:
            resources = _template_resources(path)
            if not resources and not path.startswith("../"):
                findings.add(f"planned-template-missing:{step}:{path}")
            for logical, body in resources.items():
                if body.get("Type") == "AWS::IAM::Role" and not path.startswith("../") \
                        and f"{path}#Resources.{logical}" not in roles:
                    findings.add(f"planned-role-not-in-catalog:{step}:{path}#{logical}")
                touched.append((step, None if path.startswith("../") else path, body.get("Type", ""),
                                body.get("Properties") or {}))
    touched += [(KIT_STAGE, None, kind, properties) for kind, properties in kit]
    planned_templates = {path for paths in planned.values() for path in paths}
    for step, path, kind, properties in touched:
        for item in permissions:
            if item.resource_type != kind or item.requirement is None or not applies(item, properties):
                continue
            if kind in OWN_ROLE:
                if path is None:
                    continue  # a kit fragment's own role: onboarding-agent's, checked there (tests/test_kit.py)
                logical = own_role(templates[Path(path).stem].get("Resources", {}), kind, properties)
                role = roles.get(f"{path}#Resources.{logical}")
                if role is None:
                    findings.add(f"own-role-unresolved:{step}:{path}:{kind}")
                elif not maps(role, item):
                    findings.add(f"run-time-requirement-not-mapped:{step}:{role['id']}:{item.requirement}")
                continue
            runtime = [role for role in catalog["roles"] if kind in role.get("runtime_for", [])]
            if not runtime:
                findings.add(f"no-run-time-role:{step}:{kind}:{item.requirement}")
            for role in runtime:
                template, _, logical = role["definition_source"].rpartition("#Resources.")
                if template not in planned_templates:
                    findings.add(f"run-time-role-not-planned:{step}:{role['id']}")
                if not maps(role, item):
                    findings.add(f"run-time-requirement-not-mapped:{step}:{role['id']}:{item.requirement}")
                parameter = _key_parameter(properties.get(item.resource or "")) if item.resource else None
                if parameter is None or not item.resource.endswith("KmsKeyArn"):
                    continue
                key = refs.get(parameter)
                stem = Path(template).stem
                body = templates[stem].get("Resources", {})
                statements = cloudformation_role_statements(body).get(logical, [])
                actions = set(item.actions) or {"kms:Decrypt"}
                held = {action for statement in statements if statement.get("Effect", "Allow") == "Allow"
                        for action in coverage.statement_actions(statement)
                        if key in catalog_gate._key_ids(statement.get("Resource"), stem, body, refs,
                                                        condition=statement.get("Condition"), tags=TAGS)}
                for action in sorted(actions - held):
                    findings.add(f"run-time-key-not-granted:{step}:{role['id']}:{action}:{key}")
                rows = [row for row in matrix.get(key, []) if catalog_gate._row_names_role(
                    row, logical, body.get(logical, {}).get("Properties", {}).get("RoleName"))]
                for action in sorted(actions):
                    if not any(action in row.get("operations", []) for row in rows):
                        findings.add(f"run-time-key-no-matrix-row:{step}:{role['id']}:{action}:{key}")
    return sorted(findings)


# Key classes bound by tag (T8.11: platform roles reach use-case keys as key/* with the key's tags).
TAGS = yaml.safe_load((INFRA / "kms-access-matrix/references/parameters.yaml").read_text())["tags"]


def _inputs() -> tuple[dict[str, Any], dict[str, Any], dict[str, list[dict]], dict[str, Any]]:
    refs = yaml.safe_load((INFRA / "kms-access-matrix/references/parameters.yaml").read_text())["parameters"]
    return coverage._catalog(), coverage._templates(), catalog_gate._matrix_rows(), refs


def test_every_planned_step_role_holds_what_the_resources_it_touches_need():
    planned = planned_steps()
    assert {"demo-gw-execution-role", "demo-gw-foundation", KIT_STAGE} <= set(planned)
    assert forward_findings(planned, *_inputs()) == []


def test_the_guardrail_key_gap_is_flagged_and_its_fix_closes_it():
    """A use case's Guardrail is encrypted with its use-case key; Policy guardrail conditions run as the Gateway service
    role, which needs kms:Decrypt on it and a matrix row (guardrails-permissions-kms.html)."""
    catalog, templates, matrix, refs = _inputs()
    planned = planned_steps()
    role = "shared-gateway-execution-role.GatewayExecutionRole"
    without_rows = {**matrix, "use-case-key.UseCaseKey": [
        row for row in matrix["use-case-key.UseCaseKey"] if row.get("principal") != "GatewayExecutionRole"]}
    stripped = {**templates, "shared-gateway-execution-role": _without_sid(templates["shared-gateway-execution-role"],
                                                                           "GuardrailKeys")}
    findings = forward_findings(planned, catalog, stripped, without_rows, refs)
    assert f"run-time-key-not-granted:{KIT_STAGE}:{role}:kms:Decrypt:use-case-key.UseCaseKey" in findings
    assert f"run-time-key-no-matrix-row:{KIT_STAGE}:{role}:kms:Decrypt:use-case-key.UseCaseKey" in findings


def test_a_planned_role_outside_the_catalog_and_an_unmapped_target_kind_fail():
    catalog, templates, matrix, refs = _inputs()
    planned = planned_steps()
    gateway = "shared-gateway-execution-role.GatewayExecutionRole"
    no_lambda = {**catalog, "roles": [
        {**role, "requirements": [ref for ref in role["requirements"]
                          if ref not in {"aigp.gateway.target-lambda-invoke", "aigp.gateway.targets"}]}
        if role["id"] == gateway else role for role in catalog["roles"]
        if role["id"] != "shared-services.SettingsExtensionRole"]}
    findings = forward_findings(planned, no_lambda, templates, matrix, refs)
    assert f"run-time-requirement-not-mapped:{KIT_STAGE}:{gateway}:aigp.gateway.target-lambda-invoke" in findings
    assert ("planned-role-not-in-catalog:demo-gw-foundation:apps/console/infra/templates/shared-services.yaml"
            "#SettingsExtensionRole") in findings


def _without_sid(template: dict[str, Any], sid: str) -> dict[str, Any]:
    def strip(node):
        if isinstance(node, dict):
            if node.get("Sid") == sid:
                return {"Effect": "Allow", "Action": [], "Resource": []}
            return {key: strip(value) for key, value in node.items()}
        if isinstance(node, list):
            return [strip(item) for item in node]
        return node
    return strip(template)
