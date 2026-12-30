"""Deploy coverage gate (deploy-readiness proposal, owner-approved 2026-11-11): permissions proven *enough*.

The IAM catalog gate (test_aigp_iam_catalog.py) proves each role holds nothing untraced. This gate proves the
reverse: every CloudFormation service role, and every role the catalog says deploys stacks (``deploys:``), allows
every action the registry handlers and the overlay of each deployed resource type need (the IAM module,
blueprints/delivery/iam/manifests/deploy-time), minus its reasoned ``deploy_exclusions``; each runtime role
(``runtime_for:``) holds what the IAM module's ``run_time_permissions`` give the configurations the demo templates and
the kit use; the KMS matrix rows that list ``consumes:`` hold exactly the key actions of those types (the KMS module,
kms-access-matrix/references/resource-type-key-actions.yaml); the hook-up key gate allows exactly those service key
actions. Permissions are read only from the IAM and KMS modules (tools/permissions.py); resource-requirements holds
no IAM action. Hermetic: no AWS calls.
"""

from __future__ import annotations

import fnmatch
import json
import re
import tomllib
from pathlib import Path
from typing import Any

import pytest
import yaml

from aigp_delivery.iam.manifest import load_run_time_permissions
from aigp_delivery.iam.manifest.compiler import (
    _load_cloudformation,
    cloudformation_role_statements,
    statement_actions,
)
from aigp_delivery.iam.manifest.run_time import applies
from apps.console.infra.tools import permissions as pm
from tests.support.live_values import require_live_files

ROOT = Path(__file__).resolve().parents[2]
INFRA = ROOT / "apps/console/infra"
CATALOG = INFRA / "iam-catalog/aigp-iam.yaml"
AIGP = ROOT / "blueprints/delivery/iam/manifests/aigp-permissions.yaml"
MATRIX = INFRA / "kms-access-matrix"
rr = pm.rr  # the non-IAM facts (resource-requirements)
# CloudFormation calls create, read, update and delete during a stack operation and its rollback; it calls the list
# handler only for discovery (IaC generator, Cloud Control ListResources), never in a stack create/update/delete.
STACK_HANDLERS = ("create", "read", "update", "delete")
# Key actions a deploying role may use on a key it does not administer; a service principal on a kit key may use
# these minus grant management (the caller's grant, never a service's).
GRANT_ACTIONS = {"kms:CreateGrant", "kms:ListGrants", "kms:RetireGrant", "kms:RevokeGrant"}


def _templates() -> dict[str, dict[str, Any]]:
    """Every template as host.py plans it (roles with a grants file rendered from the catalog, T3.5)."""
    from apps.console.infra.tools import iam_render as render
    return {path.stem: render.rendered(path, load=_load_cloudformation)
            for path in sorted((INFRA / "templates").glob("*.yaml"))}


def _catalog() -> dict[str, Any]:
    return yaml.safe_load(CATALOG.read_text(encoding="utf-8"))


def _granted(statements: list[dict[str, Any]]) -> set[str]:
    return {a for s in statements if s.get("Effect", "Allow") == "Allow" for a in statement_actions(s)}


def _covered(action: str, granted: set[str]) -> bool:
    return any(fnmatch.fnmatchcase(action.lower(), item.lower()) for item in granted)


def role_types(role: dict[str, Any]) -> set[str]:
    """The resource types a catalog role deploys: its ``deploys`` templates plus ``deploys_types``."""
    types = set(role.get("deploys_types", []))
    for path in role.get("deploys", []):
        types |= rr.template_types(_load_cloudformation(ROOT / path))
    return types


def required(types: set[str], handlers=STACK_HANDLERS) -> dict[str, set[str]]:
    """Non-key action -> the types that need it. Key actions are checked per key, through the KMS matrix."""
    need: dict[str, set[str]] = {}
    for kind in sorted(types):
        for action in pm.deploy_actions(kind, handlers, scope="resource"):
            need.setdefault(action, set()).add(kind)
    return need


def key_consumers(types: set[str]) -> set[str]:
    """The types that use a customer managed key (``key_property``) and need key actions from the deploying role."""
    return {kind for kind in types for child in rr.expanded(kind)
            if rr.get(child).key_property and pm.deploy_actions(child, STACK_HANDLERS, scope="key")}


def _matrix() -> dict[str, list[dict[str, Any]]]:
    return {path.stem: yaml.safe_load(path.read_text(encoding="utf-8"))["rows"] for path in sorted(MATRIX.glob("*.yaml"))}


def coverage_findings(templates: dict[str, dict[str, Any]], catalog: dict[str, Any],
                      matrix: dict[str, list[dict[str, Any]]] | None = None) -> list[str]:
    matrix = _matrix() if matrix is None else matrix
    findings: list[str] = []
    for role in catalog["roles"]:
        template, _, logical_id = role["definition_source"].rpartition("#Resources.")
        resources = templates[Path(template).stem].get("Resources", {})
        statements = cloudformation_role_statements(resources).get(logical_id, [])
        granted = _granted(statements)
        trusted = "'cloudformation.amazonaws.com'" in str(resources[logical_id]["Properties"]["AssumeRolePolicyDocument"])
        if trusted and not (role.get("deploys") or role.get("deploys_types")):
            findings.append(f"cloudformation-role-without-deploys:{role['id']}")
        excluded = role.get("deploy_exclusions", {})
        need = required(role_types(role))
        for action, kinds in sorted(need.items()):
            if action not in excluded and not _covered(action, granted):
                findings.append(f"deploy-not-covered:{role['id']}:{action}:{','.join(sorted(kinds))}")
        findings += [f"unused-deploy-exclusion:{role['id']}:{a}" for a in sorted(set(excluded) - set(need))]
        rows = {kind for key_rows in matrix.values() for row in key_rows if row.get("principal") == logical_id
                for kind in row.get("consumes", [])}
        key_excluded = role.get("key_exclusions", {})
        findings += [f"key-consumer-without-matrix-row:{role['id']}:{kind}"
                     for kind in sorted(key_consumers(role_types(role)) - rows - set(key_excluded))]
    return findings


def test_every_template_and_kit_resource_type_has_a_requirements_file():
    types = {kind for body in _templates().values() for kind in rr.template_types(body)}
    types |= {kind for role in _catalog()["roles"] for kind in role.get("deploys_types", [])}
    missing = sorted(kind for kind in types if not (rr.FOLDER / rr.file_name(kind)).is_file())
    assert missing == [], "add resource-requirements/<type>.yaml and the IAM module file: tools/permissions.py refresh --write --type <type>"
    for kind in types:
        for child in rr.expanded(kind):
            assert pm.deploy_time(child).deploy, f"{child} has no registry handler permissions in the IAM module"


def test_every_deploying_role_covers_its_resource_types_and_every_runtime_role_its_runtime():
    assert coverage_findings(_templates(), _catalog()) == []


def test_the_attempt_5_stage_role_is_flagged_and_the_fix_closes_it():
    """demo hook-up attempt 5 (CloudTrail 2026-11-11T02:58Z): the attempt-5 stage-apply policy fails this gate."""
    templates = _templates()
    catalog = _catalog()
    attempt_5 = _load_cloudformation(Path(__file__).with_name("fixtures") / "stage-service-role.attempt-5.yaml")
    before = {**templates, "stage-service-role": attempt_5}
    stage = [item for item in coverage_findings(before, catalog)
             if item.startswith("deploy-not-covered:stage-service-role.StageServiceRole:")]
    flagged = {":".join(item.split(":")[2:4]) for item in stage}
    assert {"bedrock:ListTagsForResource", "s3vectors:ListTagsForResource"} <= flagged
    # The Memory key call: the role's UseCaseKey statement lacks what the matrix row derives, and it has no Gateway key.
    keys = [item for item in matrix_row_findings(before) if "stage-service-role#StageServiceRole" in item]
    assert any("UseCaseKey" in item for item in keys) and any("GatewayKey holds []" in item for item in keys)
    assert "kms:GenerateDataKeyWithoutPlaintext" in pm.deploy_actions("AWS::BedrockAgentCore::Memory", scope="key")
    assert not [item for item in coverage_findings(templates, catalog) + matrix_row_findings(templates)
                if "StageServiceRole" in item]


def test_a_new_type_or_a_missing_overlay_action_fails_the_gate():
    catalog = {"roles": [{"id": "t.Role", "definition_source": "x/t.yaml#Resources.Role",
                          "deploys_types": ["AWS::Bedrock::Guardrail"]}]}
    role = {"Type": "AWS::IAM::Role", "Properties": {
        "AssumeRolePolicyDocument": {"Statement": [{"Principal": {"Service": "cloudformation.amazonaws.com"}}]},
        "Policies": [{"PolicyName": "p", "PolicyDocument": {"Statement": [
            {"Effect": "Allow", "Action": ["bedrock:*Guardrail", "bedrock:TagResource", "bedrock:UntagResource",
                                           "kms:CreateGrant", "kms:Decrypt", "kms:DescribeKey", "kms:GenerateDataKey",
                                           "kms:RetireGrant"], "Resource": "*"}]}}]}}
    assert coverage_findings({"t": {"Resources": {"Role": role}}}, catalog, {}) == [
        "deploy-not-covered:t.Role:bedrock:ListTagsForResource:AWS::Bedrock::Guardrail",
        "key-consumer-without-matrix-row:t.Role:AWS::Bedrock::Guardrail"]
    matrix = {"k": [{"principal": "Role", "consumes": ["AWS::Bedrock::Guardrail"]}]}
    role["Properties"]["Policies"][0]["PolicyDocument"]["Statement"][0]["Action"].append("bedrock:ListTagsForResource")
    assert coverage_findings({"t": {"Resources": {"Role": role}}}, catalog, matrix) == []
    catalog["roles"][0]["deploys_types"] = []
    assert coverage_findings({"t": {"Resources": {"Role": role}}}, catalog, {}) == [
        "cloudformation-role-without-deploys:t.Role"]


def matrix_row_findings(templates: dict[str, dict[str, Any]]) -> list[str]:
    """Rows with ``consumes:`` hold exactly the key actions of those types (registry kms actions + key overlays),
    and the role's statement ``statement`` (or ``role_sid``, a rendered role's KeyRow grant) holds exactly the row's
    operations: a hand-written role (the kit's, the attempt-5 fixture) can drift from its row."""
    findings = []
    for path in sorted(MATRIX.glob("*.yaml")):
        for index, row in enumerate(yaml.safe_load(path.read_text(encoding="utf-8"))["rows"]):
            if "consumes" not in row:
                continue
            derived = set().union(*(pm.deploy_actions(kind, STACK_HANDLERS, scope="key") for kind in row["consumes"]))
            derived -= set(row.get("excluded", {}))
            if set(row["operations"]) != derived:
                findings.append(f"{path.stem}:{row.get('sid', row.get('principal', index))}: operations "
                                f"{sorted(row['operations'])} != derived {sorted(derived)}")
            sid = row.get("statement", row.get("role_sid"))
            for template, resources in templates.items():
                statements = cloudformation_role_statements(resources.get("Resources", {})).get(row["principal"], [])
                held = [set(statement_actions(item)) for item in statements if item.get("Sid") == sid]
                if statements and held != [set(row["operations"])]:
                    findings.append(f"{path.stem}:{template}#{row['principal']}: Sid {sid} holds {held}, "
                                    f"not the row's {sorted(row['operations'])}")
    return findings


def test_kms_matrix_consumer_rows_derive_their_operations_from_the_requirements():
    assert matrix_row_findings(_templates()) == []


def test_live_check_actions_resource_types_are_the_requirements_deploy_permissions():
    """#292's live-check-actions.yaml is one instance of this module: its resource_types must not drift from it."""
    body = yaml.safe_load((INFRA / "iam-catalog/live-check-actions.yaml").read_text(encoding="utf-8"))
    keys = pm.key_table()
    drift = {kind: sorted(set(actions) ^ {a for h in pm.HANDLERS for a in (*pm.deploy_time(kind).deploy.get(h, ()),
                                                                        *keys.get(kind, pm.KeyActions()).registry.get(h, ()))})
             for kind, actions in body["resource_types"].items()}
    assert {kind: diff for kind, diff in drift.items() if diff} == {}


def test_refresh_reports_drift_and_writes_only_registry_and_deploy_with_key_actions_to_the_kms_module(tmp_path):
    folder = tmp_path / "deploy-time"
    folder.mkdir()
    (folder / "action-names.yaml").write_text("names: {}\n")
    (folder / "AWS.S3Vectors.Index.yaml").write_text(
        "type: AWS::S3Vectors::Index\ndoc: https://docs.aws.amazon.com/x.html\n"
        f"registry: {{schema_sha256: '{'0' * 64}', time_created: t, fetched: f}}\ndeploy: {{create: ['s3vectors:CreateIndex']}}\n"
        "overlay: [{handlers: [create], actions: ['s3vectors:ListTagsForResource'], evidence: e}]\n")
    keys = tmp_path / "keys.yaml"
    keys.write_text("# header\ntypes: {}\n")
    described = tmp_path / "dt"
    described.mkdir()
    schema = {"handlers": {"create": {"permissions": ["s3vectors:CreateIndex", "s3vectors:GetIndex", "kms:Decrypt"]}}}
    (described / "AWS.S3Vectors.Index.json").write_text(json.dumps({"Schema": json.dumps(schema), "TimeCreated": "t"}))
    assert pm.refresh(folder, keys, describe_dir=described, today="2026-11-11") == [
        "AWS::S3Vectors::Index create +kms:Decrypt", "AWS::S3Vectors::Index create +s3vectors:GetIndex"]
    pm.refresh(folder, keys, describe_dir=described, write=True, today="2026-11-11")
    body = yaml.safe_load((folder / "AWS.S3Vectors.Index.yaml").read_text())
    assert body["deploy"] == {"create": ["s3vectors:CreateIndex", "s3vectors:GetIndex"]}
    assert body["overlay"][0]["actions"] == ["s3vectors:ListTagsForResource"]
    assert keys.read_text().startswith("# header\n")
    assert yaml.safe_load(keys.read_text())["types"] == {"AWS::S3Vectors::Index": {"registry": {"create": ["kms:Decrypt"]}}}
    assert pm.refresh(folder, keys, describe_dir=described, today="2026-11-11") == []


# --- one owner per permission (owner decision 2026-11-11) -----------------------------------------------------------

ACTION = re.compile(r"^[a-z0-9-]+:[A-Za-z*][A-Za-z0-9*]*$")  # service:Action (condition keys have more colons)
IAM_FIELDS = {"deploy", "overlay", "runtime", "runtime_evidence", "registry", "actions", "iam"}


def _scalars(value):
    if isinstance(value, dict):
        for key, item in value.items():
            yield str(key)
            yield from _scalars(item)
    elif isinstance(value, list):
        for item in value:
            yield from _scalars(item)
    else:
        yield str(value)


def iam_actions_outside_the_iam_module(folder: Path = rr.FOLDER) -> list[str]:
    """Every IAM action, and every permission field, in the resource-requirements files (none may hold one)."""
    found = []
    for path in sorted(folder.iterdir()):
        if path.name == "README.md":
            continue
        if path.suffix != ".yaml":
            found.append(f"{path.name}: not a requirements file")
            continue
        body = yaml.safe_load(path.read_text(encoding="utf-8"))
        found += [f"{path.name}: field {key}" for key in sorted(set(body) & IAM_FIELDS)]
        found += [f"{path.name}: {item}" for item in _scalars(body) if ACTION.match(item)]
    return found


def test_no_iam_action_list_appears_outside_the_iam_module(tmp_path):
    """The IAM module owns every permission requirement; key actions are the KMS module's only. The single-owner
    registry (apps/console/infra/config/value-owners.yaml) registers both owners: deploy-time-permission-actions and
    resource-type-key-actions (tests/unit/test_value_owners.py)."""
    assert iam_actions_outside_the_iam_module() == []
    for name in ("action-names.yaml",):
        assert not (rr.FOLDER / name).exists() and (pm.IAM_FOLDER / name).is_file()
    assert not (set(rr.Requirements.model_fields) & IAM_FIELDS)
    # A list put back into resource-requirements fails, and so does a key action in the IAM module.
    (tmp_path / "AWS.S3.Bucket.yaml").write_text("type: AWS::S3::Bucket\nnotes: ['s3:CreateBucket']\n")
    (tmp_path / "AWS.SQS.Queue.yaml").write_text("type: AWS::SQS::Queue\ndeploy: {}\n")
    assert iam_actions_outside_the_iam_module(tmp_path) == ["AWS.S3.Bucket.yaml: s3:CreateBucket",
                                                            "AWS.SQS.Queue.yaml: field deploy"]
    with pytest.raises(ValueError, match="key actions"):
        pm.deploy_time("AWS::Example::Thing", _key_file(tmp_path))
    every_iam_file = sorted(pm.IAM_FOLDER.glob("AWS.*.yaml"))
    assert every_iam_file and all(pm.deploy_time(path.stem.replace(".", "::")).doc for path in every_iam_file)
    assert pm.key_table()  # loads: only kms actions


def _key_file(folder: Path) -> Path:
    (folder / "AWS.Example.Thing.yaml").write_text(
        "type: AWS::Example::Thing\ndoc: https://docs.aws.amazon.com/x.html\n"
        f"registry: {{schema_sha256: '{'0' * 64}', time_created: t, fetched: f}}\ndeploy: {{create: ['kms:Decrypt']}}\n")
    return folder


def _demo_gateway() -> dict[str, Any]:
    """The AIGP demo Gateway's resolved ProtocolType: shared-services.yaml with demo.toml's [gateway.foundation]."""
    template = _templates()["shared-services"]
    values = tomllib.loads((INFRA / "config/demo.toml").read_text(encoding="utf-8"))["gateway"]["foundation"]
    protocol = values.get("GatewayProtocolType", template["Parameters"]["GatewayProtocolType"]["Default"])
    condition = template["Conditions"]["GatewayProtocolMcp"]["Fn::Equals"]
    assert condition == [{"Ref": "GatewayProtocolType"}, "MCP"]
    chosen = template["Resources"]["Gateway"]["Properties"]["ProtocolType"]["Fn::If"]
    value = chosen[1] if protocol == "MCP" else chosen[2]
    return {} if value == {"Ref": "AWS::NoValue"} else {"ProtocolType": value}


def _http_targets() -> list[dict[str, Any]]:
    """Every GatewayTarget with an Http configuration in the templates, plus a Runtime target's shape so the gate
    never passes on zero targets."""
    bodies = list(_templates().values())
    found = [item["Properties"] for body in bodies for item in (body.get("Resources") or {}).values()
             if isinstance(item, dict) and item.get("Type") == "AWS::BedrockAgentCore::GatewayTarget"
             and "Http" in item["Properties"].get("TargetConfiguration", {})]
    return found or [{"TargetConfiguration": {"Http": {"AgentcoreRuntime": {"Arn": "runtime"}}}}]


def test_http_gateway_targets_need_a_gateway_without_the_mcp_protocol_type_and_a_gateway_only_runtime():
    require_live_files()
    target, gateway_type, runtime_type = ("AWS::BedrockAgentCore::GatewayTarget", "AWS::BedrockAgentCore::Gateway",
                                          "AWS::BedrockAgentCore::Runtime")
    protocol, workload, passthrough = rr.get(target).compatibility
    assert passthrough.own_forbids == {"CredentialProviderConfigurations.0.CredentialProviderType": "JWT_PASSTHROUGH"}
    assert protocol.forbids == {"ProtocolType": "MCP"} and "gateway-target-http-runtime.html" in protocol.evidence
    assert workload.requires == ("AuthorizerConfiguration.CustomJWTAuthorizer.AllowedWorkloadConfiguration",)
    gateway = _demo_gateway()
    assert gateway == {}  # demo: no protocol type
    runtime = _templates()["use-case-dedicated-services"]["Resources"]["Runtime"]["Properties"]
    hosting = runtime["AuthorizerConfiguration"]["CustomJWTAuthorizer"]["AllowedWorkloadConfiguration"]
    # Without the record's allowed list the one entry is the use case's Gateway; the list holds at most 10 (the limit).
    assert hosting["HostingEnvironments"][0]["Arn"]["Fn::If"][2]["Fn::Sub"].endswith(":gateway/${GatewayIdentifier}")
    assert len(hosting["HostingEnvironments"]) == 10
    referenced = {gateway_type: gateway, runtime_type: runtime}
    for properties in _http_targets():
        assert rr.compatibility_errors(target, properties, referenced) == []
    # The attempt-6 Gateway (ProtocolType MCP) fails, and so does a Runtime callers can reach around the Gateway.
    http = _http_targets()[0]
    assert len(rr.compatibility_errors(target, http, {**referenced, gateway_type: {"ProtocolType": "MCP"}})) == 1
    assert len(rr.compatibility_errors(target, http, {gateway_type: {}, runtime_type: {}})) == 1
    assert rr.compatibility_errors(target, http, {}) != []  # an unknown referenced resource fails closed
    assert rr.compatibility_errors(target, {"TargetConfiguration": {"Mcp": {}}}, {}) == []
    # demo 2026-11-12: JWT_PASSTHROUGH to a Gateway-only Runtime carries no workload identity chain (401); OAUTH passes.
    forwarded = {**http, "CredentialProviderConfigurations": [{"CredentialProviderType": "JWT_PASSTHROUGH"}]}
    (error,) = rr.compatibility_errors(target, forwarded, referenced)
    assert "JWT_PASSTHROUGH" in error and "Transaction token required" in error
    assert rr.compatibility_errors(target, forwarded, {**referenced, runtime_type: {
        "AuthorizerConfiguration": {"CustomJWTAuthorizer": {}}}}) != []  # the requires rule still fails it


# --- run-time permissions (the IAM module's run_time_permissions, owner decision 2026-11-11) ------------------------

# A neutral use case's own resources (aigp starts with no use case), so the gate never passes on zero use-case
# targets: a search_docs Lambda target and a Runtime target.
USE_CASE_FIXTURE = {"Resources": {
    "SearchDocsFunction": {"Type": "AWS::Lambda::Function", "Properties": {}},
    "SearchDocsGatewayInvoke": {"Type": "AWS::Lambda::Permission", "Properties": {}},
    "SearchDocsRole": {"Type": "AWS::IAM::Role", "Properties": {}},
    "SearchDocsTarget": {"Type": "AWS::BedrockAgentCore::GatewayTarget", "Properties": {
        "CredentialProviderConfigurations": [{"CredentialProviderType": "GATEWAY_IAM_ROLE"}],
        "TargetConfiguration": {"Mcp": {"Lambda": {"LambdaArn": {"Fn::GetAtt": ["SearchDocsFunction", "Arn"]}}}}}},
    "RuntimeTarget": {"Type": "AWS::BedrockAgentCore::GatewayTarget", "Properties": {
        "CredentialProviderConfigurations": [{"CredentialProviderType": "JWT_PASSTHROUGH"}],
        "TargetConfiguration": {"Http": {"AgentcoreRuntime": {"Arn": {"Fn::GetAtt": ["Runtime", "AgentRuntimeArn"]}}}}}}}}


def kit_resources() -> list[tuple[str, dict[str, Any]]]:
    """(type, raw properties) of every resource a use case deploys: AIGP's use-case template plus a neutral use
    case's own resources (USE_CASE_FIXTURE)."""
    bodies = [_templates()["use-case-dedicated-services"], USE_CASE_FIXTURE]
    return [(item["Type"], item.get("Properties") or {}) for body in bodies
            for item in (body.get("Resources") or {}).values() if isinstance(item, dict)]


def demo_resources() -> list[tuple[str, dict[str, Any]]]:
    """(type, raw properties) of every resource the demo stack steps deploy (config/demo.toml), plus a use case's."""
    steps = tomllib.loads((INFRA / "config/demo.toml").read_text(encoding="utf-8"))["stack_steps"].values()
    bodies = [_load_cloudformation(path) for path in sorted({ROOT / step["template"] for step in steps})]
    return [*kit_resources(), *((item["Type"], item.get("Properties") or {}) for body in bodies
                                for item in (body.get("Resources") or {}).values() if isinstance(item, dict))]


def run_time_findings(templates: dict[str, dict[str, Any]], catalog: dict[str, Any],
                      resources: list[tuple[str, dict[str, Any]]], permissions=None) -> list[str]:
    """Every type the kit uses has an AWS permission page entry; every catalog role that is a type's run-time role
    (``runtime_for``) maps every requirement those entries give the configurations the kit uses (per Gateway target
    kind and credential type) and its template grants their actions. ``only_when`` entries are never demanded."""
    permissions = load_run_time_permissions(AIGP) if permissions is None else permissions
    aigp = yaml.safe_load(AIGP.read_text(encoding="utf-8"))
    actions = {item["ref"]: item["actions"] for item in [*aigp["requirements"], *catalog.get("requirements", [])]}
    documented = {item.resource_type for item in permissions}
    findings = {f"no-run-time-permission-docs:{kind}" for kind, _ in resources if kind not in documented}
    for role in catalog["roles"]:
        template, _, logical_id = role["definition_source"].rpartition("#Resources.")
        statements = cloudformation_role_statements(templates[Path(template).stem].get("Resources", {})).get(logical_id, [])
        granted = _granted(statements)
        for kind in role.get("runtime_for", []):
            for item in permissions:
                if item.resource_type != kind or item.requirement is None:
                    continue
                if not any(applies(item, properties) for found, properties in resources if found == kind):
                    continue
                if item.requirement not in role["requirements"]:
                    findings.add(f"run-time-requirement-not-mapped:{role['id']}:{item.requirement}:{kind}")
                findings |= {f"run-time-not-granted:{role['id']}:{action}:{kind}"
                             for action in item.actions or actions[item.requirement] if not _covered(action, granted)}
    return sorted(findings)


def test_every_demo_template_and_kit_type_has_permission_docs_and_each_run_time_role_holds_what_they_name():
    require_live_files()
    resources = demo_resources()
    assert {"AWS::BedrockAgentCore::GatewayRateLimit", "AWS::BedrockAgentCore::Gateway", "AWS::AppConfig::Extension",
            "AWS::Bedrock::KnowledgeBase"} <= {kind for kind, _ in resources}
    assert run_time_findings(_templates(), _catalog(), resources) == []


def test_the_attempt_7_gateway_role_is_flagged_and_the_fix_closes_it():
    """demo hook-up attempt 7: the Gateway role had no requirement for its Lambda targets (CreateGatewayTarget refused
    the kit's SearchDocsTarget). With the attempt-7 catalog entry the gate names it before any deploy."""
    catalog = _catalog()
    (role,) = [item for item in catalog["roles"] if item["id"] == "shared-gateway-execution-role.GatewayExecutionRole"]
    attempt_7 = {**role, "requirements": [ref for ref in role["requirements"]
                                          if ref not in {"aigp.gateway.target-lambda-invoke", "aigp.gateway.invoke"}]}
    before = {**catalog, "roles": [attempt_7 if item is role else item for item in catalog["roles"]]}
    findings = run_time_findings(_templates(), before, kit_resources())
    assert "run-time-requirement-not-mapped:shared-gateway-execution-role.GatewayExecutionRole:" \
           "aigp.gateway.target-lambda-invoke:AWS::BedrockAgentCore::GatewayTarget" in findings
    # A target kind the kit starts to use (an API-key MCP server) fails until the role maps its token-vault requirement.
    api_key = ("AWS::BedrockAgentCore::GatewayTarget", {"CredentialProviderConfigurations": [
        {"CredentialProviderType": "API_KEY"}], "TargetConfiguration": {"Mcp": {"McpServer": {"Endpoint": "e"}}}})
    assert any("aigp.gateway.target-api-key-outbound" in item
               for item in run_time_findings(_templates(), catalog, [*kit_resources(), api_key]))
    # A temporal policy's need is recorded and never demanded; a type without a page entry fails.
    temporal = [item for item in load_run_time_permissions(AIGP) if item.only_when == "temporal-policy"]
    assert [item.requirement for item in temporal] == ["aigp.gateway.temporal-policy-session"]
    assert "no-run-time-permission-docs:AWS::Example::Thing" in run_time_findings(
        _templates(), catalog, [("AWS::Example::Thing", {})])


def test_the_probe_kit_gateway_targets_are_documented_per_kind():
    """Mcp.Lambda (lambda:InvokeFunction), GATEWAY_IAM_ROLE (InvokeGateway), Inference (#286's model routes) and
    Http.AgentcoreRuntime with JWT passthrough (no Gateway-role action), each on its AWS page."""
    permissions = [item for item in load_run_time_permissions(AIGP)
                   if item.resource_type == "AWS::BedrockAgentCore::GatewayTarget"]
    by = {(item.when, item.credential, item.only_when): item for item in permissions}
    assert by[("TargetConfiguration.Mcp.Lambda", None, None)].requirement == "aigp.gateway.target-lambda-invoke"
    assert by[(None, "GATEWAY_IAM_ROLE", None)].requirement == "aigp.gateway.invoke"
    assert by[("TargetConfiguration.Inference", None, None)].requirement in {
        "aigp.gateway.target-model-invoke", "aigp.gateway.target-model-discovery"}
    assert by[("TargetConfiguration.Http.AgentcoreRuntime", "JWT_PASSTHROUGH", None)].requirement is None
    assert all(item.doc.startswith("https://docs.aws.amazon.com/bedrock-agentcore/") for item in permissions)


def test_research_lists_each_permission_page_once_without_aws_credentials():
    pages = {"suggestions": [{"textExcerptSuggestion": {"title": "Set up permissions for AgentCore Gateway",
                                                        "link": "https://docs.aws.amazon.com/a.html"}},
                             {"textExcerptSuggestion": {"title": "Outbound", "link": "https://docs.aws.amazon.com/b.html"}}]}
    queries = []
    lines = pm.research("AWS::BedrockAgentCore::GatewayTarget", search=lambda query: queries.append(query) or pages)
    assert lines == ["Set up permissions for AgentCore Gateway | https://docs.aws.amazon.com/a.html",
                     "Outbound | https://docs.aws.amazon.com/b.html"]
    assert queries[0] == "AWS::BedrockAgentCore::GatewayTarget IAM permissions" and len(queries) == 3
