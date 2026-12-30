"""Owner-schema configuration, reviewed intent and scoped identity read ports.

These records are certification inputs. Persisting them does not mutate an IdP,
Gateway or external policy engine; the adopter still owns provider application.
"""
from __future__ import annotations

import importlib
import json
import os

from fastapi import HTTPException
from pydantic import BaseModel, TypeAdapter

from aigp.core.capabilities import CAPABILITIES
from aigp_console_api import enterprise
from aigp_console_api.auth import _claim_values, _json_mapping, development_auth
from aigp_console_api.contracts import utc_now
from aigp_console_api.control_configuration_contracts import (
    ControlConfigurationEntry,
    ControlConfigurationField,
    ControlConfigurationProjection,
    ControlConfigurationRecord,
    IdentityConfiguration,
    IdentityDirectoryGroup,
)
from aigp_console_api.services import _digest

# Canonical SDK owners, rather than a second set of Console configuration rules.
OWNER_SCHEMAS = {
    "core": ("Core composition", "aigp.core.control_profiles", "ControlProfileManifest", None),
    "config": ("Configuration", "aigp.shared.config.features", "PlatformFeatureSettings", None),
    "aws": ("Cloud adapter", "aigp.shared.config.base", "AwsEnvironment", None),
    "identity": ("Identity", "aigp.shared.identity.config", "BaseOidcAuthConfig", "identity_profile_ref"),
    "gateway": ("Gateway", "aigp.control_plane.gateway.config", "BaseGatewayConfig", None),
    "registry": ("Registry", "aigp.control_plane.registry.config", "BaseRegistryConfig", None),
    "routing": ("Routing", "aigp.control_plane.routing.config", "BaseRoutingConfig", None),
    "contracts": ("Contracts", "aigp.shared.contracts.components.definitions", "ComponentContract", "contract_profile_refs"),
    "policies": ("Policies", "aigp.governance.policies.profiles.production", "ProductionPolicyProfile", "policy_profile_refs"),
    "guardrails": ("Guardrails", "aigp.shared.config", "BaseModelGuardrailConfig", "guardrail_profile_refs"),
    "context": ("Context", "aigp.shared.context.config", "BaseContextCompilationConfig", "context_profile_ref"),
    "finops": ("FinOps", "aigp.governance.finops.profiles.config", "BaseFinOpsConfig", "finops_profile_ref"),
    "hitl": ("Human review", "aigp.shared.config", "BaseHitlConfig", "hitl_profile_ref"),
    "observability": ("Observability", "aigp.shared.observability.config", "BaseObservabilityConfig", "observability_profile_ref"),
    "health": ("Health", "aigp.governance.health.config", "BaseHealthConfig", "health_profile_ref"),
    "ci": ("CI gates", "aigp_delivery.ci.config", "BaseCiConfig", "ci_profile_ref"),
    "cd": ("Promotion", "aigp_delivery.cd.profiles.config", "BaseCdConfig", "cd_profile_ref"),
    "deployment": ("Deployment", "aigp_delivery.deployment.config", "BaseDeploymentSecurityConfig", "deployment_profile_ref"),
    "prompts": ("Prompts", "aigp.shared.prompts.config", "BasePromptGovernanceConfig", None),
    "evaluation": ("Evaluations", "aigp.governance.evaluation.config", "BaseEvaluationConfig", None),
    "agentcore_runtime": ("Agent runtime", "aigp.execution.runtime.agentcore.configuration.models", "BaseAgentCoreRuntimeConfig", None),
    "inference": ("Model invocation", "aigp.execution.inference.config", "BaseInferenceConfig", None),
    "orchestration": ("Orchestration", "aigp.execution.orchestration.config", "BaseOrchestrationConfig", None),
    "durable": ("Durable execution", "aigp.execution.durable.config", "BaseDurableConfig", None),
    "memory": ("Memory", "aigp.execution.memory.config", "BaseMemoryConfig", None),
    "cache": ("Cache", "aigp.execution.cache.profiles.config", "BaseCachingConfig", None),
    "iam": ("Workload access", "aigp_delivery.iam.contracts.models", "RoleSpec", None),
    "testing": ("Certification probes", "aigp_testing.contracts.models", "ApplicationAdoptionManifest", None),
}
REQUIRED = {entry.name for entry in CAPABILITIES if entry.required}


def owner_model(capability):
    definition = OWNER_SCHEMAS.get(capability)
    if definition is None:
        raise HTTPException(404, "Control configuration capability is not available.")
    model = getattr(importlib.import_module(definition[1]), definition[2])
    return model if issubclass(model, BaseModel) else DataclassOwnerSchema(model)


class DataclassOwnerSchema:
    """Use the owner's existing dataclass checks without a duplicate schema."""
    def __init__(self, model):
        self.adapter = TypeAdapter(model)
        self.__name__ = model.__name__
        self.__module__ = model.__module__

    def model_json_schema(self):
        return self.adapter.json_schema()

    def model_validate(self, value):
        adapter = self.adapter
        schema = adapter.json_schema()
        if not isinstance(value, dict) or set(value) - set(schema.get("properties", {})):
            raise ValueError("Configuration fields must match the owner's declared contract")
        validated = adapter.validate_python(value)
        class Result:
            def model_dump(self, *, mode):
                return adapter.dump_python(validated, mode=mode)
        return Result()


def canonical_owner_configuration(model, configuration):
    """Preserve ordered inputs and canonically order owner-declared sets.

    SDK frozensets serialize as arrays whose order can differ between Lambda
    processes. JSON Schema identifies those unordered fields with uniqueItems.
    """
    schema = model.model_json_schema()
    definitions = schema.get("$defs", {})

    def normalize(value, definition):
        if "$ref" in definition:
            definition = definitions.get(definition["$ref"].rsplit("/", 1)[-1], {})
        if "anyOf" in definition:
            candidates = [item for item in definition["anyOf"] if item.get("type") != "null"]
            if len(candidates) == 1:
                return normalize(value, candidates[0])
        if isinstance(value, dict):
            properties = definition.get("properties", {})
            extra = definition.get("additionalProperties", {})
            return {key: normalize(child, properties.get(key, extra if isinstance(extra, dict) else {}))
                    for key, child in value.items()}
        if isinstance(value, list):
            normalized = [normalize(child, definition.get("items", {})) for child in value]
            if definition.get("uniqueItems"):
                normalized.sort(key=lambda child: json.dumps(child, sort_keys=True, separators=(",", ":"), allow_nan=False))
            return normalized
        return value

    return normalize(model.model_validate(configuration).model_dump(mode="json"), schema)


def configuration_key(application_ref, capability):
    return "control-configuration:" + _digest({"application_ref": application_ref, "capability": capability}).removeprefix("sha256:")


def configuration_records(state, application_ref):
    return tuple(sorted((record for record in state.control_configurations.values()
                         if record.application_ref == application_ref), key=lambda row: row.capability))


def configuration_digest(state, application_ref):
    records = configuration_records(state, application_ref)
    return _digest({record.capability: record.digest for record in records}) if records else None


def certification_configuration(state, application_ref):
    records = configuration_records(state, application_ref)
    if not records:
        return {}
    return {
        "owner_configuration_digest": configuration_digest(state, application_ref),
        "owner_configurations": {record.capability: record.model_dump(mode="json") for record in records},
        "owner_configuration_effect": "Reviewed configuration intent; adopter must apply and verify provider effects.",
    }


def validate_certification_configuration(snapshot, expected_digest, application_ref):
    """Verify the complete immutable owner intent before signing or executing."""
    if not isinstance(snapshot, dict) or not snapshot:
        raise ValueError("Owner configuration snapshot must contain its reviewed records")
    digests = {}
    for capability, value in snapshot.items():
        record = ControlConfigurationRecord.model_validate(value)
        if record.application_ref != application_ref or record.capability != capability:
            raise ValueError("Owner configuration record binds another scope or capability")
        reject_secret_values(record.configuration)
        validated = canonical_owner_configuration(owner_model(capability), record.configuration)
        digest = _digest({"application_ref": application_ref, "capability": capability, "configuration": validated})
        if validated != record.configuration or digest != record.digest:
            raise ValueError("Owner configuration snapshot differs from its canonical schema digest")
        digests[capability] = digest
    if _digest(digests) != expected_digest:
        raise ValueError("Owner configuration snapshot digest differs from the reviewed certification input")
    return snapshot


def identity_configuration(application_ref, *, directory=False, provider=None, environment_ref=None):
    groups = _json_mapping("AIGP_CONSOLE_GROUP_SCOPES")
    actions = _json_mapping("AIGP_CONSOLE_ROLE_ACTIONS")
    visible_groups = tuple(IdentityDirectoryGroup(group_ref=group,
        actions=tuple(str(action) for action in actions.get(group, ())),
        # Other application grants do not become directory visibility.
        scope_refs=tuple(scope for scope in scopes if scope in {application_ref, environment_ref}))
        for group, scopes in sorted(groups.items()) if application_ref in scopes)
    configured = not development_auth()
    configuration = IdentityConfiguration(
        provider_kind=os.getenv("AIGP_CONSOLE_IDENTITY_PROVIDER", "generic_oidc") if configured else "development",
        issuer=os.getenv("AIGP_CONSOLE_JWT_ISSUER"), client_ids=_claim_values(os.getenv("AIGP_CONSOLE_JWT_AUDIENCE", "")),
        required_oauth_scope=os.getenv("AIGP_CONSOLE_REQUIRED_OAUTH_SCOPE"),
        scope_claim=os.getenv("AIGP_CONSOLE_SCOPE_CLAIM", "aigp:scope_refs"),
        security_domain_ref=os.getenv("AIGP_CONSOLE_SECURITY_DOMAIN"), groups=visible_groups,
        directory_status="not-configured", directory_reason="Verified authentication and group grants are configured independently of directory reads.",
        source="console-authentication-configuration",
    )
    enabled = os.getenv("AIGP_CONSOLE_IDENTITY_DIRECTORY_ENABLED") == "true"
    if not directory or not (provider or enabled):
        return configuration
    try:
        if provider is None:
            if configuration.provider_kind == "cognito":
                from aigp_console_api.providers.aws.identity_directory import (
                    CognitoIdentityDirectory,
                )
                provider = CognitoIdentityDirectory()
            else:
                return configuration
        result = provider.query(application_ref=application_ref, configuration=configuration)
        result = IdentityConfiguration.model_validate(result.model_dump(mode="json") if hasattr(result, "model_dump") else result)
        # An adapter cannot broaden the authorized issuer, clients, grants or groups.
        if (result.issuer, result.client_ids, result.provider_kind) != (configuration.issuer, configuration.client_ids, configuration.provider_kind):
            raise ValueError("Directory adapter changed the verified identity binding")
        expected_groups = {group.group_ref: group for group in visible_groups}
        if set(expected_groups) != {group.group_ref for group in result.groups}:
            raise ValueError("Directory adapter broadened group visibility")
        for group in result.groups:
            expected = expected_groups[group.group_ref]
            if (group.actions, group.scope_refs) != (expected.actions, expected.scope_refs):
                raise ValueError("Directory adapter changed Console grants")
        if result.observed_at is None or result.observed_at > utc_now():
            raise ValueError("Directory adapter must report a real observation time")
        return result
    except Exception:
        return configuration.model_copy(update={"directory_status": "unavailable",
            "directory_reason": "The configured identity directory could not be read. Authentication configuration remains authoritative; membership was not inferred."})


def projection(state, application_ref, *, directory=False):
    baseline = enterprise.governance(state, application_ref)
    entries = []
    for capability, (label, module, name, field) in OWNER_SCHEMAS.items():
        model = owner_model(capability)
        schema = model.model_json_schema()
        values = getattr(baseline.controls, field) if field else ()
        refs = values if isinstance(values, tuple) else (values,) if values else ()
        if not field:
            refs = tuple(item.resource_ref for item in state.configured_resources.values()
                         if item.application_ref == application_ref and item.capability == capability)
        record = state.control_configurations.get(configuration_key(application_ref, capability))
        fields = []
        for key, definition in schema.get("properties", {}).items():
            candidates = definition.get("anyOf", [definition])
            non_null = next((item for item in candidates if item.get("type") != "null"), definition)
            enum = non_null.get("enum", schema.get("$defs", {}).get(non_null.get("$ref", "").rsplit("/", 1)[-1], {}).get("enum", []))
            fields.append(ControlConfigurationField(name=key, label=definition.get("title", key.replace("_", " ").title()),
                required=key in schema.get("required", []), type=non_null.get("type", "object" if "$ref" in non_null else "value"),
                description=definition.get("description") or f"{name}.{key} — validated by the {label} owner schema.",
                enum_values=tuple(str(value) for value in enum), default_value=definition.get("default")))
        source_distribution = "delivery" if module.startswith("aigp_delivery") else "testing" if module.startswith("aigp_testing") else "runtime"
        source_path = f"sdk/{source_distribution}/src/" + model.__module__.replace(".", "/") + ".py"
        entries.append(ControlConfigurationEntry(capability=capability, label=label, profile_refs=refs,
            source_path=source_path, schema_name=name, configuration_schema=schema, fields=tuple(fields),
            configuration=record.configuration if record else None, version=record.version if record else 0,
            digest=record.digest if record else None, status="configured" if record else "binding-only" if refs else "not-configured",
            apply_status="recorded-for-certification" if record else "not-applied", required=capability in REQUIRED))
    identity = identity_configuration(application_ref, directory=True,
        environment_ref=state.scopes.get(application_ref).environment if state.scopes.get(application_ref) else None) if directory else IdentityConfiguration(
            provider_kind="restricted", scope_claim="not-disclosed", directory_status="not-configured",
            directory_reason="Identity provider configuration, group grants and directory membership require scoped Control read access.",
            source="console-access-boundary")
    return ControlConfigurationProjection(application_ref=application_ref, governance_digest=baseline.digest,
        configuration_digest=configuration_digest(state, application_ref), entries=tuple(entries),
        identity=identity)


def reject_secret_values(value):
    if isinstance(value, dict):
        for key, child in value.items():
            if key.lower() in {"password", "client_secret", "api_key", "access_token", "refresh_token", "private_key", "secret"} and child is not None:
                raise HTTPException(422, "Configuration must use secret references; credential values cannot be stored.")
            reject_secret_values(child)
    elif isinstance(value, list):
        for child in value:
            reject_secret_values(child)

