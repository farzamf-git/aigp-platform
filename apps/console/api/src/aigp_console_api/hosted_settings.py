"""Hosted Console API settings kept outside the 4 KB Lambda environment (X-6b, X-12, CTL-4, CTL-5, CTL-9, OBS-1, CON-1, BLD-3, EXE-1).

console.yaml writes them to one SSM parameter per stack; the API reads it once at start and fills
only unset variables, so a declared environment variable still overrides it. Fail closed: a hosted
API that cannot read or parse the parameter does not start.
"""
from __future__ import annotations

import json
import os

SETTINGS = frozenset({
    "AIGP_AGENTS_GATEWAY_URL", "AIGP_AGENTS_GUARDRAIL_ID", "AIGP_AGENTS_GUARDRAIL_VERSION",
    "AIGP_SECURITY_AGENT_SPACE_ID", "AIGP_DEVOPS_AGENT_SPACE_ID",
    "AIGP_DEVOPS_AGENT_REGION", "AIGP_AGENT_REGISTRY_ARNS", "AIGP_POLICY_ENGINE_MODE", "AIGP_GUARDRAILS", "AIGP_OBSERVER_DASHBOARDS",  # CTL-5, CTL-9, OBS-1
    "AIGP_CONSOLE_DEMO_USE_CASE",  # 12 Dec: the use case the Control delete route refuses
    "AIGP_OBSERVER_CONVERSATION_LOG_PREFIXES",  # DR16 conversation view
    # #846/#849 ObserverConfig deep links (host.observer_parameters fills them from ObserverConfig's defaults)
    "AIGP_OBSERVER_CONSOLE_URL_TEMPLATE", "AIGP_OBSERVER_AGENTCORE_SESSION_FRAGMENT", "AIGP_OBSERVER_RUNTIME_ENDPOINT",
    "AIGP_BUILD_SOURCE_BUCKET",  # #830 Build package view: the one source bucket it reads
    "AIGP_PROVISIONING_STATE_MACHINE_ARN",  # T8.13
    "AIGP_CONSOLE_CATALOG_KEY_ARNS",  # KMS-4: the platform key, the only key a catalog may name
    "AIGP_GATEWAY_OVERRIDES_SCHEMA",  # v2 once every interceptor reads budget caps (console.yaml GatewayOverridesSchema)
    # DR24 A1: the approved-configuration pin profile (platform_onboarding.pinned_values; the pause forbid path).
    "AIGP_CONSOLE_ONBOARDING_CONFIGURATION_APPLICATION", "AIGP_CONSOLE_ONBOARDING_CONFIGURATION_ENVIRONMENT",
    "AIGP_CONSOLE_ONBOARDING_CONFIGURATION_PROFILE",
    # 2.G Execute live reads (live_read_routes.py)
    "AIGP_COST_ALLOCATION_TAG", "AIGP_RATE_USAGE_NAMESPACE", "AIGP_RATE_USAGE_DIMENSION",
    "AIGP_SETTINGS_APPCONFIG",  # P5 native settings renderer and runner (P4 wires them)
    "AIGP_GATEWAY_ACTIVE_PARAMETER",  # the active Gateway and engine record (gateway_binding.py)
    "AIGP_MODEL_ROUTES",  # hub model routes (native_model_routes.py), the routes stack's ModelRoutesConfig
})
# T10.4: read from the verified hub head now; a parameter from before the next Console up may still hold them (ignored).
RETIRED_SETTINGS = frozenset({"AIGP_AGENTS_EVALUATIONS", "AIGP_IAM_ANALYSIS", "AIGP_ONBOARDING_WINDOW_HOURS",
                              "AIGP_CONSOLE_REVIEWER_POOLS",  # 18 Dec: no human-review decision reads the pools since #947
                              "AIGP_CICD_PIPELINE_URL",  # 25 Dec: the CI/CD steps read had no caller
                              # 26 Dec: the hook-up flow is gone
                              "AIGP_HOOKUP_STATE_MACHINE_ARN", "AIGP_HOOKUP_APPROVAL_TABLE", "AIGP_HOOKUP_KIT_KEY_ARN",
                              "AIGP_HOOKUP_KEYS_BY_ARTIFACT_TYPE", "AIGP_HOOKUP_TASK_FUNCTION",
                              # 26 Dec: no reader
                              "AIGP_PROVISIONING_TASK_FUNCTION", "AIGP_GATEWAY_OPERATOR_STATE_MACHINE_ARN",
                              # 29 Dec: the Gateway and engine come from the active record (gateway_binding.py)
                              "AIGP_HUB_GATEWAY_ID", "AIGP_GATEWAY_ARN", "AIGP_POLICY_ENGINE"})
# Stored as a JSON object, not a string: CloudFormation !Sub cannot escape JSON into a JSON string.
JSON_SETTINGS = frozenset({"AIGP_SETTINGS_APPCONFIG", "AIGP_MODEL_ROUTES"})
API_SUFFIX = "-api"  # console.yaml names the API function "${AWS::StackName}-api"


def parameter_name(function_name: str) -> str:
    """The SSM parameter of the function's helper-agent settings."""
    return f"/aigp/console/{function_name.removesuffix(API_SUFFIX)}/agents"


def apply_hosted_settings(environ=None, client=None, *, function_name: str | None = None) -> None:
    """Load the hosted helper-agent settings into the environment of the API function. ``function_name``: the API
    function whose settings another Console function reads (the automatic-pause trigger)."""
    environ = os.environ if environ is None else environ
    function = function_name or environ.get("AWS_LAMBDA_FUNCTION_NAME", "")
    if not function.endswith(API_SUFFIX) or not environ.get("AIGP_CONSOLE_STATE_TABLE"):
        return  # local development and the other Console functions read no agent settings
    name = parameter_name(function)
    if client is None:
        import boto3

        from aigp.shared.aws import sdk_config

        client = boto3.client("ssm", region_name=environ["AWS_REGION"],
                              config=sdk_config(connect_timeout=3, read_timeout=5, max_attempts=2))
    values = json.loads(client.get_parameter(Name=name)["Parameter"]["Value"])
    if isinstance(values, dict):
        values = {key: value for key, value in values.items() if key not in RETIRED_SETTINGS}
    if not isinstance(values, dict) or set(values) != SETTINGS or not all(
            isinstance(v, str) or (k in JSON_SETTINGS and isinstance(v, dict)) for k, v in values.items()):
        raise RuntimeError(f"{name} must hold exactly {sorted(SETTINGS)} as strings ({sorted(JSON_SETTINGS)} as objects)")
    for key, value in values.items():
        if value:
            environ.setdefault(key, value if isinstance(value, str) else json.dumps(value, separators=(",", ":")))


__all__ = ["SETTINGS", "apply_hosted_settings", "parameter_name"]
