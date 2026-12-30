"""IAM size limits per role, before a deploy finds them (demo 15 Nov: the Console API role's inline policies passed
10,240 bytes and the Console update rolled back). The size rule has one owner, deploy_preflight.policy_size_failures,
which the deploy preflight also runs with the real parameters; here every template runs with its defaults."""
from __future__ import annotations

from pathlib import Path

import pytest

from apps.console.infra.tools import deploy_preflight as preflight
from apps.console.infra.tools import host as hosting
from tests.support.live_values import require_live_files

ROOT = Path(__file__).resolve().parents[2]


TEMPLATES = sorted((ROOT / "apps/console/infra/templates").glob("*.yaml"))


def failures(template: dict, stack: str, parameters: dict | None = None):
    env = preflight.environment(template, parameters or {}, account="111122223333", region="us-west-2", stack=stack)
    return preflight.policy_size_failures(template, env)


ARN = "arn:aws:bedrock-agentcore:us-west-2:111122223333:"
# demo's Console switches (which optional parameters demo sets, 15 Nov), with placeholder values: the policy engine, the stage registries
# and the agent models are on; the agents Gateway and the AVP policy store are off.
NP_CONSOLE = {"GatewayPolicyEngineArn": ARN + "policy-engine/engine_a-abcdefghij",
              "GatewayPolicyEngineKeyArn": "arn:aws:kms:us-west-2:111122223333:key/11111111-2222-4333-8444-555555555555",
              "StageRegistryArns": ",".join(f"arn:aws:agent-registry:us-west-2:111122223333:registry/registry-{n}"
                                            for n in range(3)),
              "StageRegistryKeyArn": "arn:aws:kms:us-west-2:111122223333:key/0b3a7c2e-1111-4222-8333-944455556666",
              "AigpAgentsPrimaryModelId": "us.model-primary-v1", "AigpAgentsFallbackModelId":
              "us.model-fallback-v1", "AssistantModelRegion": "us-west-2"}


@pytest.mark.parametrize("path", TEMPLATES, ids=lambda path: path.name)
def test_every_role_fits_the_iam_size_limits(path):
    template = hosting.load_planned_template(path, "demo") or {}
    assert [item.message for item in failures(template, f"aigp-demo-{path.stem}")] == []


def test_the_console_roles_fit_with_demo_tomls_parameters():
    require_live_files()
    # #693, #714: NP_CONSOLE is a hand-kept subset of demo's switches, so a grant on a parameter it lacks passed here and
    # failed the deploy preflight. These are the parameters host.py up derives from demo.toml, outputs as placeholders.
    config = hosting.environment_config("demo")
    sources = [source for value in config.get("platform_from_outputs", {}).values()
               for source in (value if isinstance(value, list) else [value])]
    outputs = {}
    for source in sources:
        stack, key = source.split("/", 1)
        value = "a1b2c3d" if key.endswith("Id") else f"arn:aws:states:us-west-2:123456789012:{stack}-{key}"  # AppConfig IDs are 7
        outputs.setdefault(stack, []).append({"OutputKey": key, "OutputValue": value})
    parameters = {**NP_CONSOLE, **config["identity"], **hosting.pool_identity("us-west-2_AbCdEfGhI"),
                  **hosting.platform_values(config),
                  **hosting.platform_from_outputs(config, lambda stack: {"Outputs": outputs[stack]})}
    assert [item.message for item in failures(hosting.load_planned_template(), "aigp-demo-console", parameters)] == []


@pytest.mark.parametrize("path", TEMPLATES, ids=lambda path: path.name)
def test_every_lambda_environment_fits_lambdas_limit(path):
    require_live_files("apps/console/infra/config/demo.toml",
                       "apps/console/infra/iam-catalog/calibration/companions.json",
                       "apps/console/infra/iam-catalog/calibration/runtime_roles.json")
    # Only a known size past the limit blocks; values only the deploy decides are reported, never guessed (T2.4).
    template = hosting.load_planned_template(path, "demo") or {}
    env = preflight.environment(template, {}, account="111122223333", region="us-west-2", stack=f"aigp-demo-{path.stem}")
    blocking, _ = preflight.route(preflight.lambda_environment_failures(template, env), preflight.modes())
    assert [item.message for item in blocking] == []


def test_a_template_that_adds_one_variable_past_4_kb_fails_in_the_gate():
    template = hosting.load_planned_template()
    resources = dict(template["Resources"])
    function = resources["ConsoleApiFunction"]
    variables = {**function["Properties"]["Environment"]["Variables"], "AIGP_PADDING": "x" * 4096}
    resources["ConsoleApiFunction"] = {**function, "Properties": {**function["Properties"],
                                                                  "Environment": {"Variables": variables}}}
    env = preflight.environment(template, NP_CONSOLE, account="111122223333", region="us-west-2", stack="aigp-demo-console")
    found = preflight.lambda_environment_failures({**template, "Resources": resources}, env)
    assert [(item.kind, item.resource) for item in found] == [("quota", "ConsoleApiFunction")]
    assert "4096" in found[0].message
