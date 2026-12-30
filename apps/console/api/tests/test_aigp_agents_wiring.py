"""G6a wiring for the AIGP agents (X-6b, X-12) and native registry approval (CTL-4).

An offline IAM simulation of the rendered console.yaml policies, plus the SSM settings path that keeps
these values out of the 4 KB API Lambda environment.
"""
import json
import re
from fnmatch import fnmatchcase
from pathlib import Path

import pytest

from aigp_console_api.aigp_agents.config import agent_ids, load_agent, load_profile
from aigp_console_api.hosted_settings import SETTINGS, apply_hosted_settings, parameter_name
from apps.console.infra.tools import host as hosting

ROOT = Path(__file__).resolve().parents[4]
TEMPLATE = hosting.load_planned_template()  # the Console API role's policies rendered from the catalog (T3.1)
ACCOUNT, REGION, STACK = "123456789012", "us-west-2", "aigp-demo-console"
PRIMARY, FALLBACK = "us.anthropic.claude-haiku-5-5", "us.anthropic.claude-opus-5-5"
PROFILE = f"arn:aws:bedrock:{REGION}:{ACCOUNT}:inference-profile/{PRIMARY}"
FALLBACK_PROFILE = f"arn:aws:bedrock:{REGION}:{ACCOUNT}:inference-profile/{FALLBACK}"
REGISTRY = f"arn:aws:agent-registry:{REGION}:{ACCOUNT}:registry/devregistry01"
TEST_REGISTRY = f"arn:aws:agent-registry:{REGION}:{ACCOUNT}:registry/testregistry"
REGISTRY_KEY = f"arn:aws:kms:{REGION}:{ACCOUNT}:key/0b3a7c2e-1111-4222-8333-944455556666"
CONFIGURED = {
    "AigpAgentsPrimaryModelId": PRIMARY, "AigpAgentsFallbackModelId": FALLBACK,
    "AigpAgentsGatewayUrl": "https://aigp-demo-gw-abc123.gateway.bedrock-agentcore.us-west-2.amazonaws.com/mcp",
    "AigpAgentsGuardrailId": "hubguard01", "AigpAgentsGuardrailVersion": "3",
    "AigpSecurityAgentSpaceId": "space-1", "AigpDevOpsAgentSpaceId": "ops-1", "AigpDevOpsAgentRegion": "us-east-1",
    "StageRegistryArns": [REGISTRY, TEST_REGISTRY],
    "StageRegistryKeyArn": REGISTRY_KEY,
}
POLICIES = ("AigpAgentsReadOnlyPolicy", "AigpAgentsCatalogLookupsManagedPolicy", "AigpAgentsGatewayPolicy",
            "AgentRegistryRecordsManagedPolicy", "CatalogKeyLookupPolicy")
# The live aigp-demo-console keys (read from the register): the hook-up kit key and the Control bundle key.
STACK_KEYS = {"ConsoleCandidateKey": f"arn:aws:kms:{REGION}:{ACCOUNT}:key/aa5234a0-cfd0-4f58-b180-50e4a00dd2ed",
              "ControlBundleSigningKey": f"arn:aws:kms:{REGION}:{ACCOUNT}:key/580f1927-88da-4807-b1d8-e2a62db123ab",
              "ConsoleKey": f"arn:aws:kms:{REGION}:{ACCOUNT}:key/0c0e0000-0000-4000-8000-000000000001"}
# The live state table name (aigp-demo-console, read 2026-11-10); other stack resources render as stand-in ARNs.
STATE_TABLE = "aigp-demo-console-ConsoleStateTable-CBOK7TECT7Q"
STACK_ARNS = {**STACK_KEYS, "ConsoleStateTable": f"arn:aws:dynamodb:{REGION}:{ACCOUNT}:table/{STATE_TABLE}"}


def render(values, policies=POLICIES, role_policies=()):
    """Render the Console template's IAM policies with the given parameter values."""
    params = {name: str(spec.get("Default", "")) for name, spec in TEMPLATE["Parameters"].items()}
    params.update({"AWS::Partition": "aws", "AWS::Region": REGION, "AWS::AccountId": ACCOUNT,
                   "AWS::StackName": STACK, "AWS::URLSuffix": "amazonaws.com", **values})
    params["ConsoleApiRole"] = "ConsoleApiRole"

    def sub(text, extra=None):
        names = {**params, **(extra or {})}
        return re.sub(r"\$\{([^}]+)\}", lambda match: names[match[1]] if match[1] in names else attribute(*match[1].split(".")), text)

    def attribute(name, field):
        assert field == "Arn" and name in TEMPLATE["Resources"], name
        return STACK_ARNS.get(name, f"arn:aws:stand-in:{REGION}:{ACCOUNT}:{name}")

    def resolve(value):
        if isinstance(value, list):
            return [result for item in value if (result := resolve(item)) is not None]
        if not isinstance(value, dict):
            return value
        if set(value) == {"Ref"}:
            name = value["Ref"]
            if name == "AWS::NoValue":
                return None
            return params[name] if name in params or name not in TEMPLATE["Resources"] else attribute(name, "Arn")
        if set(value) == {"Fn::Sub"}:
            body = value["Fn::Sub"]
            return sub(body) if isinstance(body, str) else sub(body[0], {k: resolve(v) for k, v in body[1].items()})
        if set(value) == {"Fn::Equals"}:
            left, right = resolve(value["Fn::Equals"])
            return left == right
        if set(value) == {"Fn::And"}:
            return all(resolve(item) for item in value["Fn::And"])
        if set(value) == {"Fn::Not"}:
            return not resolve(value["Fn::Not"][0])
        if set(value) == {"Fn::Split"}:
            delimiter, text = resolve(value["Fn::Split"])
            return text.split(delimiter)
        if set(value) == {"Fn::GetAtt"}:
            return attribute(*value["Fn::GetAtt"])
        if set(value) == {"Fn::Join"}:
            delimiter, items = value["Fn::Join"]
            return delimiter.join(resolve(items))
        if set(value) == {"Fn::Select"}:
            index, items = resolve(value["Fn::Select"])
            return items[int(index)]
        if set(value) == {"Fn::If"}:
            name, yes, no = value["Fn::If"]
            return resolve(yes if resolve(TEMPLATE["Conditions"][name]) else no)
        return {key: resolve(item) for key, item in value.items()}

    statements = []
    for name in policies:
        resource = TEMPLATE["Resources"][name]
        if "Condition" in resource and not resolve(TEMPLATE["Conditions"][resource["Condition"]]):
            continue
        assert resource["Properties"]["Roles"] == [{"Ref": "ConsoleApiRole"}]
        statements += resolve(resource["Properties"]["PolicyDocument"]["Statement"])
    for item in TEMPLATE["Resources"]["ConsoleApiRole"]["Properties"]["Policies"]:
        raw = item["Fn::If"][1] if "Fn::If" in item else item
        if raw["PolicyName"] in role_policies and (policy := resolve(item)) is not None:
            statements += policy["PolicyDocument"]["Statement"]
    return statements, resolve(TEMPLATE["Resources"]["AigpAgentsSettings"]["Properties"])


def as_list(value):
    """Wrap a single value in a list."""
    return value if isinstance(value, list) else [value]


def _matches(operator, value, expected):
    if operator in {"StringEquals", "ArnEquals"}:
        return value in expected
    if operator in {"StringLike", "ArnLike"}:
        return any(fnmatchcase(value, item) for item in expected)
    raise AssertionError(f"no evaluator for condition operator {operator}")  # fail closed on a new operator


def _condition_holds(operator, key, expected, context):
    """IAM condition semantics for the operators our templates use; a missing key fails all but ForAllValues/Null."""
    expected, present = [str(item) for item in as_list(expected)], key in context
    if operator == "Null":
        return expected == [str(not present).lower()]
    qualifier, _, base = operator.rpartition(":")
    values = as_list(context.get(key, []))
    if qualifier == "ForAllValues":  # vacuously true on a missing key: pair it with Null false
        return all(_matches(base, value, expected) for value in values)
    assert not qualifier, f"no evaluator for condition qualifier {qualifier}"
    return present and len(values) == 1 and _matches(base, values[0], expected)


def allowed(statements, action, resource, context=None):
    """Identity-policy evaluation of Allow statements with their conditions; an unconditional Deny that matches wins."""
    context = context or {}
    denied = [item for item in statements if item["Effect"] == "Deny"]
    assert all("Condition" not in item for item in denied)
    if any(fnmatchcase(action, a) and fnmatchcase(resource, r) for item in denied
           for a in as_list(item["Action"]) for r in as_list(item["Resource"])):
        return False
    for statement in (item for item in statements if item["Effect"] == "Allow"):
        assert "NotAction" not in statement and "NotResource" not in statement
        if not any(fnmatchcase(action, item) for item in as_list(statement["Action"])):
            continue
        if not any(fnmatchcase(resource, item) for item in as_list(statement["Resource"])):
            continue
        if all(_condition_holds(operator, key, expected, context)
               for operator, block in statement.get("Condition", {}).items() for key, expected in block.items()):
            return True
    return False


@pytest.fixture(scope="module")
def configured():
    return render(CONFIGURED)[0]


def test_agent_runner_reaches_its_models_guardrail_and_preview_spaces_only(configured):
    assert allowed(configured, "bedrock:InvokeModel", PROFILE)
    assert allowed(configured, "bedrock:InvokeModel", FALLBACK_PROFILE)
    model = "arn:aws:bedrock:us-east-2::foundation-model/anthropic.claude-haiku-5-5"
    assert allowed(configured, "bedrock:InvokeModel", model, {"bedrock:InferenceProfileArn": PROFILE})
    assert not allowed(configured, "bedrock:InvokeModel", model)  # never directly, only through a profile
    other = f"arn:aws:bedrock:{REGION}:{ACCOUNT}:inference-profile/us.other.model"
    assert not allowed(configured, "bedrock:InvokeModel", other)
    assert not allowed(configured, "bedrock:InvokeModel", model, {"bedrock:InferenceProfileArn": other})
    guardrail = f"arn:aws:bedrock:{REGION}:{ACCOUNT}:guardrail/"
    assert allowed(configured, "bedrock:ApplyGuardrail", guardrail + "hubguard01")
    assert not allowed(configured, "bedrock:ApplyGuardrail", guardrail + "other")
    assert allowed(configured, "bedrock-agentcore:InvokeGateway",
                   f"arn:aws:bedrock-agentcore:{REGION}:{ACCOUNT}:gateway/aigp-demo-gw-abc123")
    assert not allowed(configured, "bedrock-agentcore:InvokeGateway",
                       f"arn:aws:bedrock-agentcore:{REGION}:{ACCOUNT}:gateway/eaip-shared-gateway")
    assert allowed(configured, "securityagent:ListFindings", f"arn:aws:securityagent:us-east-1:{ACCOUNT}:agent-space/space-1")
    assert not allowed(configured, "securityagent:ListFindings", f"arn:aws:securityagent:{REGION}:{ACCOUNT}:agent-space/space-1")
    assert not allowed(configured, "securityagent:StartCodeReviewJob", f"arn:aws:securityagent:us-east-1:{ACCOUNT}:agent-space/space-1")
    assert allowed(configured, "aidevops:ListRecommendations", f"arn:aws:aidevops:us-east-1:{ACCOUNT}:agentspace/ops-1")
    assert not allowed(configured, "aidevops:ListRecommendations", f"arn:aws:aidevops:us-east-1:{ACCOUNT}:agentspace/ops-2")


def test_registry_approval_and_hub_record_edits_stay_in_the_stage_registries(configured):
    record = REGISTRY + "/record/rec-1"
    # Every call AgentRegistryReleases makes: get_record and update_status, in each stage registry, and the
    # registries' own aigp:stage tags (ListTagsForResource on the registries, not their records).
    for registry in (REGISTRY, TEST_REGISTRY):
        for action in ("GetRegistryRecord", "UpdateRegistryRecordStatus"):
            assert allowed(configured, f"agent-registry:{action}", registry + "/record/rec-1"), action
        assert allowed(configured, "agent-registry:ListTagsForResource", registry)
    assert not allowed(configured, "agent-registry:ListTagsForResource", record)
    other = f"arn:aws:agent-registry:{REGION}:{ACCOUNT}:registry/someone-else"
    assert not allowed(configured, "agent-registry:UpdateRegistryRecordStatus", other + "/record/rec-1")
    # Control > Catalogue hub records (owner 28 Dec): the Console edits, submits and removes records in the stage
    # registries only (hub_records.py refuses a record that is not the hub scope; test_hub_records.py). A use
    # case's records stay two-person: Build submits them, and this role only approves.
    for action in ("UpdateRegistryRecord", "SubmitRegistryRecordForApproval", "DeleteRegistryRecord"):
        assert allowed(configured, f"agent-registry:{action}", record), action
        assert not allowed(configured, f"agent-registry:{action}", other + "/record/rec-1"), action
    for action in ("DeleteRegistry", "CreateRegistry", "UpdateRegistry"):
        assert not allowed(configured, f"agent-registry:{action}", REGISTRY), action
    # demo 16 Nov: the registries forward the caller to KMS (FAS), so the reads and the status update need the key,
    # only through the Agent Registry and only under a stage registry's encryption context.
    via = {"kms:ViaService": f"agent-registry.{REGION}.amazonaws.com"}
    for action in ("kms:Decrypt", "kms:GenerateDataKey"):
        for registry in (REGISTRY, TEST_REGISTRY):
            context = via | {"kms:EncryptionContext:aws:agent-registry:registry-arn": registry}
            assert allowed(configured, action, REGISTRY_KEY, context), action
        assert not allowed(configured, action, REGISTRY_KEY, {"kms:EncryptionContext:aws:agent-registry:registry-arn": REGISTRY})
        assert not allowed(configured, action, REGISTRY_KEY, via | {"kms:EncryptionContext:aws:agent-registry:registry-arn": other})
        assert not allowed(configured, f"agent-registry:{action}", REGISTRY)


def test_registry_search_reads_the_stage_registries_only(configured):
    # Every call AgentCoreRegistryAdapter.search makes for the registry_search agent (DR40).
    other = f"arn:aws:agent-registry:{REGION}:{ACCOUNT}:registry/someone-else"
    for action in ("SearchDiscoverableRegistryRecords", "ListDiscoverableRegistryRecords"):
        for registry in (REGISTRY, TEST_REGISTRY):
            assert allowed(configured, f"agent-registry:{action}", registry), action
        assert not allowed(configured, f"agent-registry:{action}", other), action
    for registry in (REGISTRY, TEST_REGISTRY):
        assert allowed(configured, "agent-registry:GetDiscoverableRegistryRecord", registry + "/record/rec-1")
    assert not allowed(configured, "agent-registry:GetDiscoverableRegistryRecord", other + "/record/rec-1")


@pytest.mark.parametrize(("action", "resource"), [
    ("bedrock:GetFoundationModel", "arn:aws:bedrock:us-east-1::foundation-model/anthropic.claude-haiku-5-5"),
    ("bedrock:GetInferenceProfile", PROFILE),
    ("bedrock:ListTagsForResource", PROFILE),
    ("lambda:GetFunctionConfiguration", f"arn:aws:lambda:{REGION}:{ACCOUNT}:function:interceptor"),
    ("lambda:GetFunctionConcurrency", f"arn:aws:lambda:{REGION}:{ACCOUNT}:function:interceptor"),
    ("logs:DescribeLogGroups", "*"),
    ("cloudtrail:GetTrail", f"arn:aws:cloudtrail:{REGION}:{ACCOUNT}:trail/org"),
    ("cognito-idp:DescribeUserPool", f"arn:aws:cognito-idp:{REGION}:{ACCOUNT}:userpool/us-west-2_abc"),
])
def test_catalog_lookups_read_in_this_account_only(action, resource):
    statements = render({})[0]
    assert allowed(statements, action, resource)
    if ACCOUNT in resource:
        assert not allowed(statements, action, resource.replace(ACCOUNT, "999999999999"))


def test_catalog_key_lookups_describe_only_the_platform_key():
    key = f"arn:aws:kms:{REGION}:{ACCOUNT}:key/00000000-0000-0000-0000-000000000001"
    engine = f"arn:aws:bedrock-agentcore:{REGION}:{ACCOUNT}:policy-engine/aigp_demo_routes-abc"
    statements = render({"GatewayPolicyEngineArn": engine, "PlatformKeyArn": key},
                        policies=(*POLICIES, "GatewayPolicyPublisherPolicy", "GatewayPolicyPublisherManagedPolicy"))[0]
    assert allowed(statements, "kms:DescribeKey", key)
    assert not allowed(statements, "kms:DescribeKey", key.replace("0001", "0002"))
    # W5b: the platform key (PlatformKeyArn, gw-key stack) is granted without the engine.
    assert allowed(render({"PlatformKeyArn": key})[0], "kms:DescribeKey", key)
    # Without the key and the engine both policies (HasPlatformKey, HasGatewayPolicyEngine) are absent: no DescribeKey.
    assert TEMPLATE["Resources"]["CatalogKeyLookupPolicy"]["Condition"] == "HasPlatformKey"
    assert TEMPLATE["Resources"]["GatewayPolicyPublisherPolicy"]["Condition"] == "HasGatewayPolicyEngine"
    assert not any("kms:DescribeKey" in as_list(item["Action"]) for item in render({})[0])


def test_catalog_key_set_is_the_platform_key_plus_any_key_tagged_as_a_use_case_key():
    """KMS-4, T8.11: a use case's key may be described by its tags (aigp:component = use-case-key with an
    aigp:use-case-ref), so a new use case needs no Console deploy; an untagged key is not granted."""
    key = f"arn:aws:kms:{REGION}:{ACCOUNT}:key/00000000-0000-0000-0000-000000000001"
    use_case_key = f"arn:aws:kms:{REGION}:{ACCOUNT}:key/00000000-0000-0000-0000-000000000003"
    engine = f"arn:aws:bedrock-agentcore:{REGION}:{ACCOUNT}:policy-engine/aigp_demo_routes-abc"
    statements, properties = render({"GatewayPolicyEngineArn": engine, "PlatformKeyArn": key},
                                    policies=(*POLICIES, "GatewayPolicyPublisherPolicy", "GatewayPolicyPublisherManagedPolicy"))
    tagged = {"aws:ResourceTag/aigp:component": "use-case-key", "aws:ResourceTag/aigp:use-case-ref": "use-case:second"}
    assert allowed(statements, "kms:DescribeKey", use_case_key, tagged) and allowed(statements, "kms:DescribeKey", key)
    assert not allowed(statements, "kms:DescribeKey", use_case_key, {"aws:ResourceTag/aigp:component": "use-case-key"})
    assert not allowed(statements, "kms:DescribeKey", key.replace("0001", "0002"))
    # T8.5b: the hosted setting names the platform key; the use case's key comes from its registry record.
    assert json.loads(properties["Value"])["AIGP_CONSOLE_CATALOG_KEY_ARNS"] == key


def test_unconfigured_stack_grants_no_model_preview_gateway_or_registry_access():
    statements, _ = render({})
    actions = {action for statement in statements for action in as_list(statement["Action"])}
    assert not actions & {"bedrock:InvokeModel", "bedrock:ApplyGuardrail", "bedrock-agentcore:InvokeGateway",
                          "securityagent:ListFindings", "aidevops:ListRecommendations"}
    assert not any(action.startswith("agent-registry:") for action in actions)


def test_no_policy_grants_writes_outside_the_registry_lifecycle(configured):
    for statement in configured:
        for action in as_list(statement["Action"]):
            service, _, name = action.partition(":")
            assert "*" not in action
            registry_key = statement.get("Condition", {}).get("StringEquals", {}).get("kms:ViaService", "").startswith("agent-registry.")
            assert service == "agent-registry" or (registry_key and action in {"kms:Decrypt", "kms:GenerateDataKey"}) or re.match(r"(Get|Describe|List|InvokeModel$|ApplyGuardrail$|InvokeGateway$)", name), action


def test_settings_parameter_carries_exactly_the_hosted_settings():
    _, properties = render(CONFIGURED)
    assert properties["Type"] == "String" and properties["Name"] == parameter_name(f"{STACK}-api")
    values = json.loads(properties["Value"])
    assert set(values) == SETTINGS
    assert values["AIGP_AGENT_REGISTRY_ARNS"] == f"{REGISTRY},{TEST_REGISTRY}"
    assert "AIGP_AGENTS_EVALUATIONS" not in values  # T10.4: the runner reads it from the verified hub head
    api = TEMPLATE["Resources"]["ConsoleApiFunction"]["Properties"]["Environment"]["Variables"]
    assert not SETTINGS & set(api)  # the API Lambda environment stays within 4 KB


def test_host_grants_the_model_profile_every_agent_uses():
    values = hosting.agent_model_parameters(TEMPLATE)
    profiles = {load_agent(name).model_profile for name in agent_ids()} - {None}
    assert profiles == {"assistive"}
    profile = load_profile("assistive")
    assert values == {"AigpAgentsPrimaryModelId": profile.primary, "AigpAgentsFallbackModelId": profile.fallback}


class FakeSsm:
    """Fake SSM client returning one value or raising it."""
    def __init__(self, value):
        self.value, self.names = value, []

    def get_parameter(self, Name):
        """Record the name and return the value, or raise it."""
        self.names.append(Name)
        if isinstance(self.value, Exception):
            raise self.value
        return {"Parameter": {"Value": self.value}}


def hosted(**extra):
    """The Lambda environment of the hosted Console API, with extra variables."""
    return {"AWS_LAMBDA_FUNCTION_NAME": f"{STACK}-api", "AIGP_CONSOLE_STATE_TABLE": "t", "AWS_REGION": REGION, **extra}


def test_hosted_api_fills_unset_settings_and_keeps_declared_overrides():
    values = dict.fromkeys(SETTINGS, "") | {"AIGP_AGENTS_EVALUATIONS": "on", "AIGP_AGENT_REGISTRY_ARNS": REGISTRY}
    environ, client = hosted(AIGP_AGENTS_EVALUATIONS="off"), FakeSsm(json.dumps(values))
    apply_hosted_settings(environ, client)
    assert client.names == [f"/aigp/console/{STACK}/agents"]
    assert environ["AIGP_AGENTS_EVALUATIONS"] == "off" and environ["AIGP_AGENT_REGISTRY_ARNS"] == REGISTRY
    assert "AIGP_AGENTS_GATEWAY_URL" not in environ  # empty means unset: the runner calls Bedrock Runtime


@pytest.mark.parametrize("environ", [{}, {"AWS_LAMBDA_FUNCTION_NAME": f"{STACK}-worker", "AIGP_CONSOLE_STATE_TABLE": "t"},
                                     {"AWS_LAMBDA_FUNCTION_NAME": f"{STACK}-api"}])
def test_local_and_other_functions_read_no_settings(environ):
    client = FakeSsm(RuntimeError("must not be called"))
    apply_hosted_settings(environ, client)
    assert client.names == []


@pytest.mark.parametrize("value", [RuntimeError("AccessDenied"), "not json", json.dumps({"AIGP_AGENTS_EVALUATIONS": "on"}),
                                   json.dumps(dict.fromkeys(SETTINGS, 1))])
def test_hosted_api_fails_closed_on_unreadable_or_malformed_settings(value):
    with pytest.raises((RuntimeError, ValueError)):
        apply_hosted_settings(hosted(), FakeSsm(value))


def test_json_settings_ride_as_a_json_object_and_the_retired_reviewer_pools_are_ignored():
    values = dict.fromkeys(SETTINGS, "") | {"AIGP_SETTINGS_APPCONFIG": {"control-bundle": "k"}}
    environ = hosted()
    # A parameter written before the next Console up may still hold the pools (removed 18 Dec).
    apply_hosted_settings(environ, FakeSsm(json.dumps(values | {"AIGP_CONSOLE_REVIEWER_POOLS": {"application:reference": []}})))
    assert json.loads(environ["AIGP_SETTINGS_APPCONFIG"]) == {"control-bundle": "k"}
    assert "AIGP_CONSOLE_REVIEWER_POOLS" not in environ
    with pytest.raises(RuntimeError):
        apply_hosted_settings(hosted(), FakeSsm(json.dumps(values | {"AIGP_OBSERVER_DASHBOARDS": {}})))

