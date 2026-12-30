"""demo live batch 1, runbook step 15: a use case's settings bundle (2.K removed the kit's hook-up request).

The use case is data (demo.toml ``[[use_cases]]``, use_cases.py): its kit checkout, its scopes and its bundle generator
name come from its record, matched by the kit manifest's ``use_case_ref`` (or ``--use-case``); nothing here names one.
``platform-guard`` (offline) writes the platform's ``common.guard`` into a kit checkout, which never commits a copy.
``probe_kit.py`` is the compatibility entry point the runbooks call (the same commands and arguments).

``hub-publish`` publishes the next hub version through the Console API as the owner, built from the hub control-set
head's values (the edition: its ``deployment.edition.*`` fields, the only owner; PolicyEngineMode ENFORCE is only flagged when wiring enforce_readiness fails: report-only, the blocking version
is prod R28): it
writes the three scope records the API authorizes against (``hub:demo``, the use case's application and the approved
client's routing scope, create-only;
``scopes`` writes only them), reads the owner's ``console-admin`` access
token from a hidden prompt (never stored: the demo Console client allows only the hosted-UI code flow to the CloudFront
callback, and SRP tokens lack the ``aigp-demo/console`` scope), then sends ``POST /v1/control/drafts`` and
``POST /v1/control/drafts/<ref>/catalog`` with the rules and hub catalog from the hub control-set head (its version and digest go into the edition) and the tagged
inference profiles, and prints the published head. ``use-case-bundle`` reads the published Control head (the Console state table, the authoritative pointer), verifies
the bundle with its existing signing key (KMS ``Verify``) and writes the digest-pinned settings bundle the Runtime
image carries (``<kit checkout>/build/bundle`` and ``bundle.expected.json``): the primary catalog route and, only
when the verified head's edition allows a forced model failure (``ModelFaultInjection``), the hub's fallback drill alias.
The agent calls only its primary; the Gateway applies the fallback (native GatewayRule). The image digest pins it, and
the signed kit pins the image digest. The executor deploys the kit by hand (owner option B, 2.K): no Console
hook-up request is written. ``register-aigp-agents`` creates and submits the AWS Agent Registry records for AIGP's own agents (CUSTOM records, publisher ``aigp-platform``).
Every stage takes the use case's one key (``UseCaseKeyArn``, the key stack's output in the register);
``hub-publish`` lists only the platform key, and the hook-up key rule approves the use case's key from its approved
record and tags (T8.16). No key is created. Runs only as ``aigp-demo-live-check``; every check fails closed. Each command records what it made
(bundle heads, signed artifacts, the requested attempt) in the register (``live_state.py``).
"""

from __future__ import annotations

import argparse
import base64
import functools
import getpass
import hashlib
import json
import re
import subprocess
import sys
import time
import tomllib
import uuid
from datetime import UTC, datetime
from pathlib import Path

import boto3
import yaml
from botocore.exceptions import ClientError

from aigp.core.control_bundle import (
    BudgetRule,
    ControlBundle,
    EditionSwitches,
    KeysStorageRules,
    ModelRequestLimits,
)
from aigp.core.control_bundle_signing import (
    CATALOG_FILENAME,
    CONFIGURATION_FILENAME,
    CONTROL_BUNDLE_PAYLOAD_TYPE,
    POLICIES_FILENAME,
    read_control_bundle,
)
from aigp.core.control_catalog import (
    CiCdBaseline,
    ControlCatalog,
    FallbackDrill,
    GatewayFallback,
    GuardrailDefinition,
    ModelRoute,
)
from aigp.core.control_profiles import ControlProfileManifest
from aigp.shared.aws import RetryMode, sdk_config
from aigp.shared.config import CompiledBindingSubject, CompiledBundleExpectation
from aigp.shared.config.canonical import (
    CANONICALIZATION_VERSION,
    canonical_bytes,
    content_digest,
)
from aigp.shared.config.signed import SignedEnvelope
from aigp.shared.identity.propagation import ENVELOPE_HEADERS
from aigp_console_api import catalog_validation
from aigp_console_api.build_review import IamAnalysisReport
from aigp_console_api.contracts import ScopeRef
from aigp_console_api.control_bundle_routes import CatalogActivationRequest
from aigp_console_api.control_bundles import (
    HEAD_KIND,
    OBJECT_PREFIX,
    ControlBundleHead,
)
from aigp_console_api.gateway_binding import GatewayRecord
from aigp_console_api.onboarding.use_case_binding import (
    BUILD_USE_CASE_KEY_PATTERN,
    KmsSignatureVerifier,
)
from aigp_console_api.providers.aws.state import DynamoModelMap
from aigp_delivery.deployment.hookup_kit import (
    REGISTRY_RECORD_IDS,
    KitManifest,
    KitRefused,
    RegistryRecordRef,
    load_template,
)

if not __package__:  # run as a script (python apps/console/infra/tools/<tool>.py): import the package from the root
    sys.path.insert(0, str(Path(__file__).resolve().parents[4]))


ROOT = Path(__file__).resolve().parents[4]
# The kit names its image repository only; the account, the image tag and the repository ARN come from the
# environment data and the live-state register (live_state.py), never from the kit.
# The GatewayRule inputs come from the published hub catalog (policy as data) and the register (priorities).
FALLBACK_PARAMETERS = ("ModelAlias", "ModelRulePriority", "FallbackStatusCodes", "FallbackErrors", "FallbackFirstByteTimeoutMs",
                       "FallbackCircuitBreaker", "DrillModelAlias", "DrillUnservableModel", "DrillRulePriority",
                       "DrillStatusCodes", "DrillErrors", "DrillCircuitBreaker", "DrillFirstByteTimeoutMs")
# Control policy from the published bundle and hub catalog (the hub owns it; the kit and its template name neither).
CONTROL_PARAMETERS = ("MemoryExpiryDays", "GuardrailPromptAttackStrength", "GuardrailContentFilterStrength")
# The models: the hub catalog's primary route and its fallback (hub_models; with_model_fallback fills them).
HUB_MODEL_PARAMETERS = ("PrimaryModelId", "SecondaryModelId")
# The tag policy's kit tags (apps/console/infra/guard/tag-policy.json kit.parameters): the environment and the stage.
TAG_PARAMETERS = ("AigpEnvironment", "AigpStage")
REGISTERED_PARAMETERS = ("RuntimeImageUri", "RuntimeRepositoryArn", "UseCaseKeyArn", *FALLBACK_PARAMETERS,
                         *CONTROL_PARAMETERS, *HUB_MODEL_PARAMETERS, *TAG_PARAMETERS)
TEMPLATE = "template:agent-settings"  # settings only; no generated wiring code
CLIENT_CONFIG = sdk_config(connect_timeout=5, read_timeout=30, mode=RetryMode.STANDARD, total_max_attempts=3)


class StepRefused(RuntimeError):
    """A step 15 input is missing or does not match; nothing is written or uploaded."""


class NoControlHead(StepRefused):
    """The scope has no published Control bundle yet."""


class FallbackDrillRefused(StepRefused):
    """A fallback drill under a hardening profile that refuses a forced model failure (production)."""


class ModelLimitRefused(StepRefused, catalog_validation.ModelLimitRefused):
    """A hub names a model without limits in model-limits.yaml, or its model_request.max_tokens is outside them."""


MODEL_LIMITS = catalog_validation.MODEL_LIMITS_FILE


def require_model_limits(data: dict, limits_file: Path = MODEL_LIMITS) -> None:
    """DR32 on the hub file before any read or write: the Console's one check (catalog_validation), so the API
    refuses the same hub sent to it directly."""
    try:
        # The hub's models: control-set fields models.primary and models.fallback (hub document primary, fallback).
        catalog_validation.require_model_limits([data[name] for name in ("primary", "fallback") if name in data],
                                                (data.get("model_request") or {}).get("max_tokens"), limits_file)
    except catalog_validation.ModelLimitRefused as error:
        raise ModelLimitRefused(str(error)) from error


def fault_injection_on(edition) -> bool:
    """The edition allows a forced model failure (hub control set deployment.edition.model_fault_injection; demo: on,
    production: off). No edition or no value means off (fail closed)."""
    return edition is not None and edition.parameters.get("ModelFaultInjection") == "on"


def require_live_check(session, environment_name: str) -> str:
    arn = session.client("sts", config=CLIENT_CONFIG).get_caller_identity()["Arn"]
    role = environment(environment_name)["live_runner"]["live_check_role"]  # the environment data owns the role name
    if f":assumed-role/{role}/" not in arn:
        raise StepRefused(f"step 15 runs only as {role}, not {arn}")
    return arn


def stack(session, name: str) -> dict:
    found = session.client("cloudformation", config=CLIENT_CONFIG).describe_stacks(StackName=name)["Stacks"][0]
    return {"Outputs": {item["OutputKey"]: item["OutputValue"] for item in found.get("Outputs") or ()},
            "Parameters": {item["ParameterKey"]: item.get("ParameterValue") for item in found.get("Parameters") or ()}}


def control_head(session, *, console_stack: str, scope_ref: str) -> tuple[dict, ControlBundleHead]:
    """The Console stack outputs and the scope's head row, signed by the Console's Control bundle key."""
    outputs = stack(session, console_stack)["Outputs"]
    table = session.resource("dynamodb", config=CLIENT_CONFIG).Table(outputs["ConsoleStateTableName"])
    head = DynamoModelMap(table, kind=HEAD_KIND, model=ControlBundleHead).get(scope_ref)
    if head is None:
        raise NoControlHead(f"{scope_ref} has no published Control bundle (publish hub v1 in the Console first)")
    if head.signing_key_arn != outputs["ControlBundleSigningKeyArn"]:
        raise StepRefused("the head names another key than the Console's Control bundle key")
    return outputs, head


def published_bundle(session, *, console_stack: str, scope_ref: str, live=None):
    """The head row, its verified bundle and the exact catalog bytes it pins."""
    outputs, head = control_head(session, console_stack=console_stack, scope_ref=scope_ref)
    s3 = session.client("s3", config=CLIENT_CONFIG)

    def read(pin) -> bytes:
        body = s3.get_object(Bucket=outputs["ControlBundleBucketName"], Key=pin.key, VersionId=pin.version_id)
        content = body["Body"].read()
        if hashlib.sha256(content).hexdigest() != pin.sha256:
            raise StepRefused(f"{pin.key} differs from its head pin")
        return content

    files = {CONFIGURATION_FILENAME: read(head.configuration)}
    if head.catalog:
        files[CATALOG_FILENAME] = read(head.catalog)
    if head.policies:
        files[POLICIES_FILENAME] = read(head.policies)
    kms = KmsSignatureVerifier(session.client("kms", config=CLIENT_CONFIG))
    bundle, catalog = read_control_bundle(read(head.envelope), files, expected=head.expectation,
                                          verifiers={head.signing_key_arn: kms})
    if (bundle.ref, bundle.digest) != (head.bundle_ref, head.bundle_digest) or catalog is None:
        raise StepRefused("the verified bundle differs from its head or has no hub catalog")
    if live is not None:
        live.record("bundle_heads", scope_ref, live_state().BundleHeadRecord, scope_ref=scope_ref,
                    version=bundle.version, bundle_ref=bundle.ref, bundle_digest=bundle.digest,
                    catalog_digest=content_digest(catalog), **dict(zip(("rules_digest", "rules_catalog_digest"),
                                                                       kit_content_digests(bundle, catalog))),
                    model_request=limits(bundle))
    return head, bundle, files[CATALOG_FILENAME]


def live_state():
    from apps.console.infra.tools import live_state

    return live_state


def use_cases():
    from apps.console.infra.tools import use_cases

    return use_cases


def host():
    from apps.console.infra.tools import host

    return host


def deploy_preflight():
    from apps.console.infra.tools import deploy_preflight

    return deploy_preflight


def environment(name: str) -> dict:
    """The environment data with its [[use_cases]] values derived (live_state.environment_config)."""
    return live_state().environment_config(name)


def use_case_record(config: dict, use_case_ref: str) -> dict:
    """The [[use_cases]] record of a kit's ``use_case_ref``; a kit no record names is refused."""
    try:
        return use_cases().find(config, use_case_ref)
    except ValueError as error:
        raise StepRefused(str(error)) from None


def kit_dir(args) -> Path:
    """``--kit-dir``, or the kit checkout of ``--use-case`` ([[use_cases]] record); one of them is needed."""
    if args.kit_dir is not None:
        return args.kit_dir
    if not args.use_case:
        raise StepRefused("name the kit: --use-case <id> (its [[use_cases]] checkout) or --kit-dir")
    return ROOT / use_case_record(environment(args.environment), args.use_case)["kit"]["dir"]


def live_register(name: str):
    """The environment's live-state register, next to its receipts (demo.toml [live_runner] receipts_dir)."""
    return live_state().Register.for_environment(name)


def load_manifest(kit_dir: Path, config: dict, image=None) -> tuple[KitManifest, str]:
    """The kit manifest with what the kit may not name filled in: the account and the tag policy's AigpEnvironment and
    AigpStage from the environment data and, with
    ``image`` (a live-state ImageRecord), the image URI, the repository ARN and package_digest."""
    raw = yaml.safe_load((kit_dir / "manifest.yaml").read_text(encoding="utf-8"))
    repository = raw.pop("runtime_repository", None)
    if not repository:
        raise StepRefused("the kit manifest names no runtime_repository")
    for stage in raw["stages"]:
        named = sorted({"account_id", *REGISTERED_PARAMETERS} & {*stage, *stage.get("parameters", {})})
        if named:
            raise StepRefused(f"the kit names {named} for stage {stage['name']}; they come from the register "
                              "or the Control bundle")
        if stage["region"] != config["region"]:
            raise StepRefused(f"stage {stage['name']} is in {stage['region']}, the environment in {config['region']}")
        stage["account_id"] = config["account"]
        if not config.get("environment"):
            raise StepRefused("the environment data names no environment (the aigp:environment tag)")
        stage.setdefault("parameters", {}).update(AigpEnvironment=config["environment"], AigpStage=stage["name"])
        if image is not None:
            if image.repository != repository:
                raise StepRefused(f"the image is in {image.repository}; the kit names {repository}")
            stage["parameters"].update(RuntimeImageUri=image.uri, RuntimeRepositoryArn=image.repository_arn)
    if image is not None:
        raw["package_digest"] = image.digest
    return KitManifest.model_validate(raw), repository


def _mcp_schema(node):
    """A CloudFormation ToolSchema InputSchema (Type, Properties, Required, ...) as MCP JSON Schema (lower case)."""
    if not isinstance(node, dict):
        return node
    out = {}
    for key, value in node.items():
        name = key[:1].lower() + key[1:]
        out[name] = ({prop: _mcp_schema(child) for prop, child in value.items()} if name == "properties"
                     else _mcp_schema(value) if isinstance(value, dict) else value)
    return out


def registry_control(session, config: dict):
    from aigp.control_plane.registry.providers.aws.control import (
        AgentRegistryControlPlane,
    )

    return AgentRegistryControlPlane(config["region"], client_factory=lambda service, region: session.client(
        service, region_name=region, config=CLIENT_CONFIG))


def kit_commit(checkout: Path) -> str:
    return subprocess.run(["git", "rev-parse", "HEAD"], cwd=checkout, capture_output=True, text=True,
                          check=True).stdout.strip()


# The record fields that are its content; source_revision is where it was built (promotion keeps the approved one).
RECORD_CONTENT = ("name", "recordType", "descriptors", "recordVersion", "description", "displayName", "customMetadata")


def _record_content(record: dict) -> dict:
    content = {key: record.get(key) for key in RECORD_CONTENT}
    content["customMetadata"] = {k: v for k, v in (record.get("customMetadata") or {}).items() if k != "source_revision"}
    card = (content["descriptors"] or {}).get("a2aAgentCard")
    if card and isinstance(card.get("dataSchemaVersion"), str):
        # GetRegistryRecord answers the A2A card version as major.minor ("0.3" for the "0.3.0" sent); only a trailing
        # ".0" is dropped, so any other version change is still a change.
        version = card["dataSchemaVersion"]
        content["descriptors"] = {**content["descriptors"], "a2aAgentCard": {
            **card, "dataSchemaVersion": version[:-2] if version.count(".") == 2 and version.endswith(".0") else version}}
    return content


def publish_kit_records(control, registry_id: str, manifests: dict) -> dict:
    """Create (or revise) and submit each record; the Control approver approves it, never Build. Returns the
    hook-up input ``registry_record_ids`` (hookup_kit.REGISTRY_RECORD_IDS): artifact ref -> RegistryRecordRef.
    An APPROVED record whose content is unchanged is not rewritten, so AWS keeps its approval (value-owners.yaml
    registries stage-registries update rule, T2.6)."""
    from aigp.control_plane.registry.registration.descriptors import (
        aws_create_record_params,
    )

    ids = {}
    for name, item in sorted(manifests.items()):
        listed = control.find_record(registry_id, name)
        record = control.get_record(registry_id, listed["recordId"]) if listed else {}
        unchanged = record.get("status") == "APPROVED" and \
            _record_content(record) == _record_content(aws_create_record_params(registry_id, item))
        record_id = listed["recordId"] if unchanged else control.publish(registry_id, item, submit=True)
        ids[name] = RegistryRecordRef(record_id=record_id, name=name, record_version=item.version).model_dump(mode="json")
    return ids


AIGP_PUBLISHER = "aigp-platform"


AIGP_AGENTS = ROOT / "apps/console/api/src/aigp_console_api/aigp_agents/agents"


def aigp_agent_manifests(settings: dict, source_revision: str, scope_ref: str) -> dict:
    """AIGP's own agents (aigp_agents/agents/*.toml, read as data: only the assistant adapter imports the agents) as
    CUSTOM records: they run in the Console API, not on a Runtime endpoint an A2A card could name. ``artifact_digest``
    is the agent file's sha256; the owner is its owner_package. Their scope is the platform's (the hub ``scope_ref``),
    in the same customMetadata ``use_case`` field a use case's records hold their use_case_ref in."""
    from aigp.control_plane.registry import CustomManifest, RegistrationRequirements
    from aigp.control_plane.registry.registration.manifests import DataClassification

    found = {}
    for path in sorted(AIGP_AGENTS.glob("*.toml")):
        agent = tomllib.loads(path.read_text(encoding="utf-8"))
        name = f"aigp.{agent['agent_id']}"
        found[name] = CustomManifest(
            name=name, display_name=agent["title"], description=f"AIGP {agent['title']} agent ({agent['status']}).",
            payload={"kind": "aigp-agent", "agent_id": agent["agent_id"], "status": agent["status"],
                     "model_profile": agent.get("model_profile"), "tools": agent.get("tools", []),
                     "prompt_version": agent.get("prompt", {}).get("version")},
            requirements=RegistrationRequirements(
                owner_ref=agent["owner_package"], owner_contact=settings["owner_contact"], use_case_ref=scope_ref,
                risk_tier=settings["risk_tier"], data_classification=DataClassification(settings["data_classification"]),
                keywords=("aigp", *agent.get("personas", ())), source_revision=source_revision,
                publisher=AIGP_PUBLISHER, artifact_digest="sha256:" + hashlib.sha256(path.read_bytes()).hexdigest()))
    return found


def register_aigp_agents(session, args) -> dict:
    """One-off: create and submit AIGP's own agent records in one stage's registry (the Control approver approves)."""
    require_live_check(session, args.environment)
    config = environment(args.environment)
    control = registry_control(session, config)
    registry_id = live_register(args.environment).stage_registry(args.stage).registry_id
    ids = publish_kit_records(control, registry_id, aigp_agent_manifests(
        config["agent_registry"]["aigp_agents"], kit_commit(ROOT), str(live_state().hub_value(config, "scope_ref"))))
    print(json.dumps({"stage": args.stage, REGISTRY_RECORD_IDS: ids}, sort_keys=True))
    return ids


def search_tool(kit_dir: Path, prefix: str) -> str:
    """The Gateway tool name of the kit's search_docs target: ``<target name>___<tool name>``."""
    target = load_template((kit_dir / "search-docs.yaml").read_text(encoding="utf-8"))["Resources"]["SearchDocsTarget"]
    name = target["Properties"]["Name"]["Fn::Sub"].replace("${ResourcePrefix}", prefix)
    (tool,) = target["Properties"]["TargetConfiguration"]["Mcp"]["Lambda"]["ToolSchema"]["InlinePayload"]
    return f"{name}___{tool['Name']}"


def fallback_route(catalog: ControlCatalog, primary: ModelRoute) -> ModelRoute | None:
    """The catalog route ``primary.fallback_profile_arn`` names (rule R4), or None when it names none."""
    if primary.fallback_profile_arn is None:
        return None
    found = [model for model in catalog.models if model.inference_profile_arn == primary.fallback_profile_arn]
    if len(found) != 1:
        raise StepRefused(f"the catalog holds {len(found)} routes for the fallback {primary.fallback_profile_arn}")
    return found[0]


def primary_route(catalog: ControlCatalog, model: str) -> ModelRoute:
    """The hub catalog route of the kit's primary model, with its catalog fallback and Gateway fallback chain."""
    routes = [route for route in catalog.models if route.model_id == model]
    if len(routes) != 1:
        raise StepRefused(f"the hub catalog holds {len(routes)} routes for {model}, not one")
    if routes[0].gateway_fallback is None or fallback_route(catalog, routes[0]) is None:
        raise StepRefused(f"the hub catalog route {model} has no Gateway fallback (publish the hub with model_fallback)")
    return routes[0]


def fallback_drill(catalog: ControlCatalog, route: ModelRoute, *, fault_injection: bool) -> FallbackDrill | None:
    """The route's fallback drill; a drill under a profile without fault injection is refused (fail closed)."""
    drills = [drill for drill in catalog.fallback_drills if drill.model_id == route.model_id]
    if drills and not fault_injection:
        raise FallbackDrillRefused(f"the hub catalog has a fallback drill for {route.model_id}, but this hardening "
                                   "profile refuses a forced model failure (production hubs carry no drill)")
    if len(drills) > 1:
        raise StepRefused(f"the hub catalog holds {len(drills)} fallback drills for {route.model_id}, not one")
    return drills[0] if drills else None


def _chain(prefix: str, chain: GatewayFallback) -> dict[str, str]:
    return {f"{prefix}StatusCodes": ",".join(chain.status_codes),
            f"{prefix}Errors": ",".join(error.value for error in chain.errors),
            f"{prefix}FirstByteTimeoutMs": str(chain.first_byte_timeout_ms),
            f"{prefix}CircuitBreaker": chain.circuit_breaker.value}


def hub_models(catalog: ControlCatalog) -> dict[str, str]:
    """The kit's two models (the hub owns them): the hub catalog's one route with a Gateway fallback (the primary)
    and the catalog fallback it names (rule R4, the secondary)."""
    primaries = [route for route in catalog.models if route.gateway_fallback is not None]
    if len(primaries) != 1:
        raise StepRefused(f"the hub catalog holds {len(primaries)} routes with a Gateway fallback, not one "
                          "(publish the hub with model_fallback)")
    secondary = fallback_route(catalog, primaries[0])
    if secondary is None:
        raise StepRefused(f"the hub catalog route {primaries[0].model_id} names no fallback route")
    return {"PrimaryModelId": primaries[0].model_id, "SecondaryModelId": secondary.model_id}


def stage_models(catalog: ControlCatalog, manifest: KitManifest, *, fault_injection: bool) -> dict[str, dict]:
    """Per stage (by ResourcePrefix, the Runtime's AIGP_RESOURCE_PREFIX): the stage-scoped alias the agent requests
    and, under a profile that allows a forced model failure, its drill alias. Both come from the hub catalog's
    model_alias_pattern, so no two stages' rules match the same model string."""
    found, route = {}, primary_route(catalog, hub_models(catalog)["PrimaryModelId"])
    for stage in manifest.stages:
        drill = fallback_drill(catalog, route, fault_injection=fault_injection)
        found[stage.parameters["ResourcePrefix"]] = {
            "model": catalog.model_alias(manifest.use_case_ref, stage.name, "primary", route.model_id),
            "drill": catalog.model_alias(manifest.use_case_ref, stage.name, "drill", route.model_id) if drill else None}
    return found


def rule_models(manifest: KitManifest) -> dict[str, str]:
    """Every model string a kit GatewayRule matches -> its stage; refuses two rules that match the same string."""
    found: dict[str, str] = {}
    for stage in manifest.stages:
        for name in ("ModelAlias", "DrillModelAlias"):
            value = stage.parameters.get(name)
            if value and value in found:
                raise StepRefused(f"{name} {value} of stage {stage.name} is also matched by stage {found[value]}")
            if value:
                found[value] = stage.name
    return found


def with_model_fallback(manifest: KitManifest, catalog: ControlCatalog, live, *, fault_injection: bool,
                        rules: tuple[dict, ...] = ()) -> KitManifest:
    """Every stage's models (``hub_models``) and GatewayRule inputs: its own model alias (and drill alias), the
    primary route's Gateway fallback chain and drill from the published hub catalog, and the rule priorities from
    the register. ``rules`` (the
    Gateway's rules: priority, description, matched models) refuses a priority or a model another rule holds."""
    aliases = stage_models(catalog, manifest, fault_injection=fault_injection)
    route, stages = primary_route(catalog, hub_models(catalog)["PrimaryModelId"]), []
    # The targets and rules call the tagged application profiles, never the system profile: the Gateway role invokes
    # models only through them (Z5). By ARN: Bedrock refuses an application profile's bare ID (demo, after #660).
    models = {"PrimaryModelId": route.inference_profile_arn,
              "SecondaryModelId": fallback_route(catalog, route).inference_profile_arn}
    for stage in manifest.stages:
        prefix = stage.parameters["ResourcePrefix"]
        values = {**models, "ModelAlias": aliases[prefix]["model"],
                  "ModelRulePriority": live.gateway_rule_priority(manifest.use_case_ref, stage.name, "model-fallback"),
                  **_chain("Fallback", route.gateway_fallback)}
        drill = fallback_drill(catalog, route, fault_injection=fault_injection)
        if drill is not None:
            values |= {"DrillModelAlias": aliases[prefix]["drill"], "DrillUnservableModel": drill.unservable_model,
                       "DrillRulePriority": live.gateway_rule_priority(manifest.use_case_ref, stage.name,
                                                                       "fallback-drill"),
                       **_chain("Drill", drill.trigger_on)}
        mine = {values["ModelAlias"], values.get("DrillModelAlias")}
        for rule in rules:
            if rule["description"].startswith(f"{prefix}:"):
                continue  # this stage's own rules (an UPDATE of the same stack)
            if rule["priority"] in {values["ModelRulePriority"], values.get("DrillRulePriority")}:
                raise StepRefused(f"priority {rule['priority']} (stage {stage.name}) is held on the Gateway by "
                                  f"another rule ({rule['description']!r})")
            if mine & set(rule["models"]):
                raise StepRefused(f"stage {stage.name}'s model alias is matched by another rule on the Gateway "
                                  f"({rule['description']!r})")
        stages.append({**stage.model_dump(mode="json"),
                       "parameters": {**stage.parameters, **{key: str(value) for key, value in values.items()}}})
    resolved = KitManifest.model_validate({**manifest.model_dump(mode="json"), "stages": stages})
    rule_models(resolved)
    return resolved


def use_case_files(bundle: ControlBundle, catalog: ControlCatalog, manifest: KitManifest, *, gateway_url: str,
                   tool: str, source_ref: str, sdk_ref: str, generator: str,
                   fault_injection: bool) -> tuple[dict[str, bytes], CompiledBundleExpectation]:
    """The onboarding agent's settings as a generated bundle (``AgentSettings`` reads ``settings``): per stage, the
    alias of the primary catalog route (the Gateway applies its fallback) and, only when the profile allows a forced
    model failure, the drill alias (``fault: primary_server_error`` requests it)."""
    stage = manifest.stages[0]
    model = hub_models(catalog)["PrimaryModelId"]
    routes = [arn for arn in bundle.catalog_arns if arn.endswith(f":inference-profile/{model}")]
    if len(routes) != 1:
        raise StepRefused(f"the bundle's catalog_arns hold {len(routes)} inference profiles for {model}, not one")
    primary = [route for route in catalog.models if route.source_profile_arn == routes[0]]
    if len(primary) != 1:
        raise StepRefused(f"the hub catalog holds {len(primary)} routes for {routes[0]}, not one")
    models = stage_models(catalog, manifest, fault_injection=fault_injection)
    subject = CompiledBindingSubject(
        application_ref=f"application:{manifest.package_ref}", environment=f"environment:{stage.name}",
        scope_ref=bundle.scope_ref, target_binding_ref=f"target:{manifest.stack_name}", source_subject_ref=source_ref,
        sdk_release_ref=sdk_ref, adopter_ref="adopter:build", compiler_revision=generator, compilation_ref=bundle.ref)
    # One bundle for every stage (one image dev -> test -> prod): the agent picks its stage's aliases by the
    # Runtime's AIGP_RESOURCE_PREFIX, and each alias reaches only that stage's GatewayRule.
    # The agent's request limits are Control's (the Gateway refuses anything past them), never its own defaults.
    if bundle.model_request is None:
        raise StepRefused(f"{bundle.ref} holds no model_request limits; publish a hub version with them first")
    settings = {"stage_models": models, "gateway_url": gateway_url, "region": stage.region, "search_tool": tool,
                "model_request": bundle.model_request.model_dump(mode="json")}
    files = {CONFIGURATION_FILENAME: canonical_bytes({
        "schema_version": "aigp.compiled-configuration.v1", **subject.model_dump(), "settings": settings,
        "runtime_binding_plan": {}, "secret_policies": []})}
    manifest_bytes = canonical_bytes({
        "schema_version": "aigp.generated-bundle.v1", "canonicalization_revision": CANONICALIZATION_VERSION,
        "generator_version": generator, "subject": subject, "wiring_template_ref": TEMPLATE,
        "files": [{"filename": name, "size_bytes": len(data), "digest": "sha256:" + hashlib.sha256(data).hexdigest()}
                  for name, data in files.items()]})
    files["bundle.manifest.json"] = manifest_bytes
    expectation = CompiledBundleExpectation(bundle_digest="sha256:" + hashlib.sha256(manifest_bytes).hexdigest(),
                                            subject=subject, generator_version=generator, wiring_template_ref=TEMPLATE)
    return files, expectation


def _sha256(data: bytes) -> str:
    return "sha256:" + hashlib.sha256(data).hexdigest()


def write_bundle(out: Path, files: dict[str, bytes], expected: bytes) -> None:
    """Write the bundle and its expectation, replacing this tool's own previous output: a file is replaced only when
    it is what the previous bundle.manifest.json (and bundle.expected.json, its digest) names, so a rerun needs no
    hand deletes while a hand-edited or unknown file still refuses."""
    bundle, expectation = out / "bundle", out / "bundle.expected.json"
    wanted = {bundle / name: data for name, data in files.items()} | {expectation: expected}
    previous = bundle / "bundle.manifest.json"
    own: dict[Path, str] = {}  # path -> the digest the previous run wrote; nothing is trusted unless both agree
    if previous.exists() and expectation.exists():
        old, old_expected = previous.read_bytes(), expectation.read_bytes()
        if json.loads(old_expected).get("bundle_digest") == _sha256(old):
            own = {bundle / item["filename"]: item["digest"] for item in json.loads(old).get("files", [])} | {
                previous: _sha256(old), expectation: _sha256(old_expected)}
    for path, data in wanted.items():
        if path.exists() and path.read_bytes() != data and own.get(path) != _sha256(path.read_bytes()):
            raise StepRefused(f"{path} already holds other content; remove it to rebuild")
    for path, data in wanted.items():
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(data)


def use_case_bundle(session, args) -> dict:
    require_live_check(session, args.environment)
    live = live_register(args.environment)
    _head, bundle, catalog = published_bundle(session, console_stack=args.console_stack, scope_ref=args.scope_ref,
                                              live=live)
    catalog = ControlCatalog.model_validate_json(catalog)
    args.kit_dir = kit_dir(args)
    config = environment(args.environment)
    manifest, _repository = load_manifest(args.kit_dir, config)
    checkout = args.kit_dir.parent
    commit = kit_commit(checkout)
    pins = tomllib.loads((checkout / "pyproject.toml").read_text(encoding="utf-8"))["tool"]["uv"]["sources"]
    files, expectation = use_case_files(
        bundle, catalog, manifest,
        # The active Gateway record (aigp_deploy writes it), never the foundation stack: a swap moves the URL.
        gateway_url=GatewayRecord.parse(session.client("ssm").get_parameter(
            Name=config["gateway"]["active_parameter"])["Parameter"]["Value"]).gateway_url,
        tool=search_tool(args.kit_dir, manifest.stages[0].parameters["ResourcePrefix"]),
        source_ref=f"source:{manifest.package_ref}@{commit}", sdk_ref=f"sdk:{pins['aigp-runtime']['rev']}",
        generator=use_case_record(config, manifest.use_case_ref)["generator"],
        # The verified head's edition decides (production: "off"): only then does the bundle carry the drill alias.
        fault_injection=fault_injection_on(bundle.edition))
    write_bundle(args.out, files, expectation.model_dump_json().encode())
    live.record("signed_artifacts", expectation.bundle_digest, live_state().SignedArtifactRecord,
                kind="use-case-bundle", digest=expectation.bundle_digest, bundle_digest=expectation.bundle_digest,
                control_bundle_ref=bundle.ref, control_bundle_digest=bundle.digest,
                control_catalog_digest=content_digest(catalog), **rules_fields(bundle, catalog),
                model_request=limits(bundle))
    receipt = {"bundle_digest": expectation.bundle_digest, "control_bundle_ref": bundle.ref,
               "control_bundle_digest": bundle.digest, "out": str(args.out)}
    print(json.dumps(receipt, sort_keys=True))
    return receipt


def plan_report(generated) -> IamAnalysisReport:
    """The generator's analysis of exactly this kit's policies, bound to the kit digest the flow approves."""
    return IamAnalysisReport.model_validate({**generated.analysis.model_dump(mode="json"), "subject_kind": "plan",
                                             "subject_digest": generated.kit.digest})


# T8.7: hub content a kit was not approved for, so a platform-wide change leaves every kit pin valid. The Gateway
# enforces each from the head per client: the edition, the model request limits (the kit-hub row flags an image whose
# copy is looser), the budgets and caps. The approved keys hold the platform key; the hook-up
# flow's key rule refuses a kit key that is neither that nor the key its use-case record names and tags (key_results).
NOT_PINNED = {"edition": None, "model_request": None, "budgets": (), "gateway_budget": None}


def kit_content_digests(bundle: ControlBundle, catalog: ControlCatalog) -> tuple[str, str]:
    """The (rules, catalog) digests a kit pins: the bundle without NOT_PINNED and its approved key list, and its
    catalog bound to that digest. Signing, the head and receipts keep the full ``bundle.digest``."""
    data = bundle.model_dump(mode="json")
    rules = ControlBundle.model_validate({**data, **NOT_PINNED,
                                          "keys_storage": {**data["keys_storage"], "kms_key_arns": ()}})
    bound = ControlCatalog.model_validate({**catalog.model_dump(mode="json"), "bundle_ref": bundle.ref,
                                           "bundle_digest": rules.digest})
    return rules.digest, content_digest(bound)


def limits(bundle: ControlBundle) -> dict | None:
    """The bundle's model request limits as the register records them (the kit-hub row compares them)."""
    return bundle.model_request.model_dump(mode="json") if bundle.model_request else None


def rules_fields(bundle: ControlBundle, catalog: ControlCatalog) -> dict[str, str]:
    """kit_content_digests as SignedArtifactRecord fields."""
    return dict(zip(("control_rules_digest", "control_rules_catalog_digest"), kit_content_digests(bundle, catalog)))


def recorded_bundle_digests(live) -> dict[str, set[tuple[str, str]]]:
    """Every kit_content_digests pair the register has seen per Control bundle ref (heads and the artifacts signed
    on them). A record without them (written before the edition left the pin, or from the API's head JSON) pins no
    content, so it is left out; record-bundle-digests backfills it."""
    state, found = live.load(), {}
    pairs = [(head.bundle_ref, head.rules_digest, head.rules_catalog_digest) for head in state.bundle_heads.values()]
    pairs += [(item.control_bundle_ref, item.control_rules_digest, item.control_rules_catalog_digest)
              for item in state.signed_artifacts.values()]
    for ref, digest, catalog_digest in pairs:
        if ref and digest and catalog_digest:
            found.setdefault(ref, set()).add((digest, catalog_digest))
    return found


# The subject fields an older version shares with the head: the same Console, scope and publisher signed both.
SHARED_SUBJECT = ("application_ref", "environment", "scope_ref", "target_binding_ref", "adopter_ref",
                  "compiler_revision")


def signed_version(head: ControlBundleHead, ref: str, rules_digest: str, *, keys, read,
                   verifiers) -> tuple[ControlBundle, ControlCatalog]:
    """An older version of the head's scope, read back from the Console's create-only, content-addressed bundle
    objects: its signed envelope verified with the head's key and expectation (only the version's own ref,
    manifest digest, source and SDK refs differ), and its rules digest the one the register recorded for ``ref``.
    The head row keeps only the current version, so the envelope is found by the ref its signed manifest names."""
    found = []
    for key in keys:
        envelope = read(key)
        try:
            parsed = SignedEnvelope.model_validate_json(envelope)
            payload = base64.b64decode(parsed.payload, validate=True)
            subject = json.loads(payload)["subject"]
        except (ValueError, KeyError, TypeError):
            continue  # a configuration, catalog or policy object, not an envelope
        if parsed.payloadType != CONTROL_BUNDLE_PAYLOAD_TYPE or subject.get("compilation_ref") != ref:
            continue
        shared = head.expectation.subject.model_dump()
        expected = head.expectation.model_copy(update={
            "bundle_digest": "sha256:" + hashlib.sha256(payload).hexdigest(),
            "subject": CompiledBindingSubject.model_validate(
                {**subject, **{name: shared[name] for name in SHARED_SUBJECT}})})
        files = {item["filename"]: read(f"{OBJECT_PREFIX}{item['digest'].removeprefix('sha256:')}.json")
                 for item in json.loads(payload)["files"]}
        try:
            bundle, catalog = read_control_bundle(envelope, files, expected=expected, verifiers=verifiers)
        except (ValueError, ClientError) as error:  # KMS Verify raises KMSInvalidSignatureException on a bad signature
            raise StepRefused(f"{key} names {ref} but does not verify: {error}") from error
        if bundle.ref == ref and bundle.digest == rules_digest and catalog is not None:
            found.append((bundle, catalog))
    if len(found) != 1:
        raise StepRefused(f"{len(found)} signed {ref} bundles with a hub catalog have the rules digest the register "
                          f"recorded ({rules_digest}); one is needed")
    return found[0]


def backfill_catalog_digest(live, ref: str, read_version) -> dict:
    """Add the verified catalog digest to every register artifact signed on ``ref`` that lacks it (recorded before
    #437 put the catalog in the #421 pin), so ``recorded_bundle_digests`` holds the pair the pin rule compares.
    ``read_version(rules_digest)`` returns the verified (bundle, catalog) of ``ref``."""
    items = {key: item for key, item in live.load().signed_artifacts.items() if item.control_bundle_ref == ref}
    rules = {item.control_bundle_digest for item in items.values()}
    if len(rules) != 1 or None in rules:
        raise StepRefused(f"the register holds {len(rules - {None})} rules digests for {ref}; one is needed")
    (rules_digest,) = rules
    bundle, catalog = read_version(rules_digest)
    catalog_digest = content_digest(catalog)  # as published_bundle and use_case_bundle record it
    for key, item in items.items():
        if item.control_catalog_digest not in (None, catalog_digest):
            raise StepRefused(f"signed_artifacts.{key} holds another catalog digest for {ref}")
        live.set(f"signed_artifacts.{key}", item.model_copy(update={"control_catalog_digest": catalog_digest,
                                                                    **rules_fields(bundle, catalog),
                                                                    "model_request": limits(bundle)}))
    return {"control_bundle_ref": ref, "control_bundle_digest": bundle.digest,
            "control_catalog_digest": catalog_digest, **rules_fields(bundle, catalog), "records": sorted(items)}


def record_bundle_digests(session, args) -> dict:
    """Read-only on AWS: backfill an older hub version's catalog digest into the register (backfill_catalog_digest)."""
    require_live_check(session, args.environment)
    outputs, head = control_head(session, console_stack=args.console_stack, scope_ref=args.scope_ref)
    s3, bucket = session.client("s3", config=CLIENT_CONFIG), outputs["ControlBundleBucketName"]
    keys = [item["Key"] for page in s3.get_paginator("list_objects_v2").paginate(Bucket=bucket, Prefix=OBJECT_PREFIX)
            for item in page.get("Contents", ())]

    def read(key: str) -> bytes:
        return s3.get_object(Bucket=bucket, Key=key)["Body"].read()  # digest-checked by the signed manifest

    verifiers = {head.signing_key_arn: KmsSignatureVerifier(session.client("kms", config=CLIENT_CONFIG))}
    ref = f"{args.scope_ref}@{args.version}"
    receipt = backfill_catalog_digest(live_register(args.environment), ref, lambda rules_digest: signed_version(
        head, ref, rules_digest, keys=keys, read=read, verifiers=verifiers))
    print(json.dumps(receipt, sort_keys=True))
    return receipt


def _leaves(value, path: str = "") -> dict:
    """Every scalar under ``value`` by its dotted path (list items by index)."""
    items = value.items() if isinstance(value, dict) else enumerate(value) if isinstance(value, list) else None
    if items is None:
        return {path: value}
    found = {}
    for key, item in items:
        found.update(_leaves(item, f"{path}.{key}" if path else str(key)))
    return found or {path: value}


def pinned_value_changes(approved: tuple[ControlBundle, ControlCatalog],
                         head: tuple[ControlBundle, ControlCatalog]) -> list[dict]:
    """T10.1: each value a use case was approved against (the content kit_content_digests pins) that ``head`` holds
    differently, as path, old and new. NOT_PINNED, the approved key list and the version identity are left out."""
    def pinned(bundle: ControlBundle, catalog: ControlCatalog) -> dict:
        data = bundle.model_dump(mode="json")
        rules = {**data, **NOT_PINNED, "keys_storage": {**data["keys_storage"], "kms_key_arns": ()},
                 "version": None, "base_version": None}
        bound = {**catalog.model_dump(mode="json"), "bundle_ref": None, "bundle_digest": None}
        return _leaves(json.loads(json.dumps({"bundle": rules, "catalog": bound})))  # tuples as lists
    old, new = pinned(*approved), pinned(*head)
    return [{"path": path, "old": old.get(path), "new": new.get(path)}
            for path in sorted(old.keys() | new.keys()) if old.get(path) != new.get(path)]


def head_drift(session, args) -> dict:
    """T10.1, read-only on AWS: for each use case whose kit pins an older version of the head's scope, the pinned
    values the published head changes. A finding only: the Controller decides; pause stays the Console action."""
    require_live_check(session, args.environment)
    live = live_register(args.environment)
    outputs, head = control_head(session, console_stack=args.console_stack, scope_ref=args.scope_ref)
    _, bundle, catalog = published_bundle(session, console_stack=args.console_stack, scope_ref=args.scope_ref)
    catalog = ControlCatalog.model_validate_json(catalog)
    s3, bucket = session.client("s3", config=CLIENT_CONFIG), outputs["ControlBundleBucketName"]
    keys = [item["Key"] for page in s3.get_paginator("list_objects_v2").paginate(Bucket=bucket, Prefix=OBJECT_PREFIX)
            for item in page.get("Contents", ())]
    verifiers = {head.signing_key_arn: KmsSignatureVerifier(session.client("kms", config=CLIENT_CONFIG))}
    state, findings = live.load(), []
    for use_case, pin in sorted(state.kit_pins.items()):
        ref = pin.control_bundle_ref
        if not ref or ref == bundle.ref or ref.rpartition("@")[0] != args.scope_ref:
            continue
        finding = {"use_case": use_case, "stages": "every stage of the kit (one pin)", "pinned": ref,
                   "head": bundle.ref}
        digests = {item.control_bundle_digest for item in state.signed_artifacts.values()
                   if item.control_bundle_ref == ref and item.control_bundle_digest}
        try:
            if len(digests) != 1:
                raise StepRefused(f"the register holds {len(digests)} bundle digests for {ref}; one is needed")
            approved = signed_version(head, ref, next(iter(digests)), keys=keys, verifiers=verifiers,
                                      read=lambda key: s3.get_object(Bucket=bucket, Key=key)["Body"].read())
        except StepRefused as error:  # fail closed: an unreadable pin is a finding too
            findings.append({**finding, "unreadable": str(error)})
            continue
        if changes := pinned_value_changes(approved, (bundle, catalog)):
            findings.append({**finding, "changes": changes})
    receipt = {"head": bundle.ref, "findings": findings}
    print(json.dumps(receipt, sort_keys=True))
    return receipt


def hub_identity(environment_name: str) -> dict[str, str]:
    """The hub's scope, profile ID and display name: derived from the environment (the Console grants hub:<environment>
    only, host.py hub_value scope_ref), never control-set fields."""
    return {"scope_ref": f"hub:{environment_name}", "profile_id": f"{environment_name}-hub",
            "display_name": f"AIGP {environment_name} hub"}


def hub_bodies(session, args) -> tuple[ControlProfileManifest, CatalogActivationRequest, dict]:
    """The draft manifest and the signed bundle's rules (edition, budgets, Gateway budget, model request limits) from
    the hub control-set head document. The catalog carries no model routes: the native routes stack owns them."""
    data = json.loads(args.hub_file.read_text(encoding="utf-8"))
    source = data.get("source") or {}
    if not (isinstance(source.get("version"), int) and str(source.get("digest", "")).startswith("sha256:")):
        raise StepRefused(f"{args.hub_file.name} names no hub control-set source (version, digest): publish from the "
                          "hub head (demo_console.py hub-publish), never from a hand-kept file")
    require_model_limits(data)  # before any read or write
    # The platform key: the retired hook-up stack's PlatformEncryptionKeyArn is the environment's Gateway key (W5b).
    platform_key = stack(session, environment(args.environment)["stacks"]["gateway_key"])["Outputs"]["GatewayKeyArn"]
    identity = hub_identity(args.environment)
    scope = data["scope_ref"] = identity["scope_ref"]
    # Control simulation refuses a draft without every required profile reference (services.simulate).
    profile_refs = {k: tuple(v) if isinstance(v, list) else v for k, v in data["profiles"].items()}
    # The next head number (hub_publish reads the head first); a re-publish (demo_acceptance.py budget) may add
    # Control budget rules.
    version = data["version"] = getattr(args, "hub_version", None) or data.get("version", 1)
    manifest = ControlProfileManifest(profile_id=identity["profile_id"], version=version, scope_ref=scope,
                                      **profile_refs)
    rules = ControlBundle(
        bundle_id=scope, version=version, scope_ref=scope, stages=tuple(data["stages"]),
        denied_iam_actions=tuple(data["denied_iam_actions"]),
        budgets=tuple(BudgetRule.model_validate(item) for item in data.get("budgets", ())),
        # No Gateway caps in the bundle: the daily spend cap (finops.gateway_budget.use_case_daily_usd) is a control-set
        # field the automatic pause reads in effect per use case.
        # The model request maxima (max_tokens included): Control's too.
        model_request=ModelRequestLimits.model_validate(data["model_request"]) if "model_request" in data else None,
        # The platform key only (decision 14): a use case's key is approved by its record and tags in the hook-up key
        # rule (hookup_lambda.use_case_key_check), so a new use case needs no hub publish.
        keys_storage=KeysStorageRules(kms_key_arns=(platform_key,),
                                      key_policy_pattern_ref=BUILD_USE_CASE_KEY_PATTERN,
                                      encryption_required_resource_types=tuple(data["encryption_required_resource_types"]),
                                      retention_days=data["retention_days"]),
        # The edition switches: the hub control set's deployment.edition.* fields, signed with the bundle, plus the
        # control-set version and digest the bundle was built from.
        edition=EditionSwitches.model_validate(hub_edition(data)))
    # The publisher re-binds bundle_ref and bundle_digest to the bundle it builds.
    catalog = ControlCatalog(bundle_ref=f"{scope}@1", bundle_digest="sha256:" + "0" * 64, level="hub",
                             allowed_regions=(args.region,), ci_cd=CiCdBaseline(**data["ci_cd"]),
                             guardrail=GuardrailDefinition.model_validate(data["guardrail"]) if "guardrail" in data
                             else None)
    return manifest, CatalogActivationRequest(expected_digest="sha256:" + "0" * 64, catalog=catalog, rules=rules), data


def write_scopes(session, args, data) -> list[str]:
    """The hub's scope record hosted authorization reads; create-only, an existing equal record is kept."""
    if "use_case_scope" in data:
        raise StepRefused("the hub document holds use_case_scope; the hub names no use case (T8.5c): remove the "
                          "field, the use case's record owns its scopes")
    console = stack(session, args.console_stack)
    domains = set(json.loads(console["Parameters"]["ProviderTenantMappingsJson"]).values())
    if len(domains) != 1:
        raise StepRefused(f"the Console maps {len(domains)} security domains, not one")
    (domain,) = domains
    table = session.resource("dynamodb", config=CLIENT_CONFIG).Table(console["Outputs"]["ConsoleStateTableName"])
    scopes = DynamoModelMap(table, kind="scopes", model=ScopeRef)
    written = []
    # T8.5c: the hub names no use case; each use case's scopes are its registry record's (seed-use-cases, the route).
    identity = hub_identity(args.environment)
    for record in (ScopeRef(scope_type="organisation", safe_ref=identity["scope_ref"],
                            display_name=identity["display_name"], security_domain_ref=domain),):
        if not scopes.put_if_absent(record.safe_ref, record) and scopes.get(record.safe_ref) != record:
            raise StepRefused(f"scope {record.safe_ref} already exists with other content")
        written.append(record.safe_ref)
    return written


def seed_use_cases(session, args) -> list[str]:
    """Load demo.toml [[use_cases]] into the use-case registry once (T8.5): the DB owns a record from then on, so an
    existing record is kept and named, never overwritten. The seed is reviewed code, so it is approved as itself."""
    from aigp_console_api.use_case_registry import (
        UseCaseGrants,
        UseCaseRecord,
        use_case_scopes,
        version_key,
    )

    config, live = environment(args.environment), live_register(args.environment)
    console = stack(session, args.console_stack)
    domains = set(json.loads(console["Parameters"]["ProviderTenantMappingsJson"]).values())
    if len(domains) != 1:
        raise StepRefused(f"the Console maps {len(domains)} security domains, not one")
    table = session.resource("dynamodb", config=CLIENT_CONFIG).Table(console["Outputs"]["ConsoleStateTableName"])
    heads = DynamoModelMap(table, kind="use_cases", model=UseCaseRecord)
    versions = DynamoModelMap(table, kind="use-case-versions", model=UseCaseRecord)
    scopes = DynamoModelMap(table, kind="scopes", model=ScopeRef)
    keyed = {step["parameters"]["UseCaseRef"] for step in config.get("stack_steps", {}).values()
             if step["template"] == live_state().USE_CASE_KEY_TEMPLATE}
    grants, stamp, seeded = config["use_case_grants"], datetime.now(UTC), []
    for item in use_cases().records(config):
        if heads.get(item.id) is not None:
            print(f"KEPT {item.id}: the registry already holds it")
            continue
        record = UseCaseRecord(
            use_case=item.model_dump(), environments=(config["environment"],),
            grants=UseCaseGrants(application=tuple(grants["application"]), environment=tuple(grants["environment"])),
            key_arn=live.use_case_key_arn(config, item.use_case_ref) if item.use_case_ref in keyed else None,
            version=1, status="approved", reason=f"bootstrap seed from {args.environment}.toml [[use_cases]]",
            prepared_by=SEED_ACTOR, prepared_at=stamp, approved_by=SEED_ACTOR, approved_at=stamp)
        for scope in use_case_scopes(record.use_case, record.environments, next(iter(domains))):
            if not scopes.put_if_absent(scope.safe_ref, scope) and scopes.get(scope.safe_ref) != scope:
                raise StepRefused(f"scope {scope.safe_ref} already exists with other content")
        versions.put_if_absent(version_key(item.id, 1), record)
        if not heads.put_if_absent(item.id, record):
            raise StepRefused(f"{item.id} was registered while seeding; read it back in the Console")
        seeded.append(item.id)
    return seeded


SEED_ACTOR = "seed:demo.toml"


def read_token(prompt=getpass.getpass, clock=time.time, *, environment_name: str) -> str:
    """The owner's access token; checked for shape only here, the API verifies it. The Console scope is derived
    (host.py platform_scope: the token catalog's name on the environment's resource server)."""
    scope = host().platform_scope(environment(environment_name), "console")
    token = prompt("Paste the console-admin access token (Console DevTools > Network > a /v1 request > the "
                   "Authorization header, without 'Bearer '): ").strip().removeprefix("Bearer ").strip()
    try:
        claims = json.loads(base64.urlsafe_b64decode(token.split(".")[1] + "=" * (-len(token.split(".")[1]) % 4)))
    except (IndexError, ValueError) as error:
        raise StepRefused("that is not a JWT access token") from error
    if claims.get("token_use") != "access" or scope not in str(claims.get("scope", "")).split():
        raise StepRefused(f"paste the access token with the {scope} scope, not the ID token")
    if "console-admin" not in claims.get("cognito:groups", []) or claims.get("exp", 0) <= clock() + 60:
        raise StepRefused("the token is not a console-admin token valid for another minute; sign in again")
    return token


def _send(method: str, url: str, *, token: str, body: dict | None = None) -> tuple[int, dict]:
    import httpx

    headers = {"Authorization": f"Bearer {token}", "Content-Type": "application/json"}
    if method == "POST":
        headers["Idempotency-Key"] = str(uuid.uuid4())
    response = httpx.request(method, url, headers=headers, json=body, timeout=60, follow_redirects=False)
    return response.status_code, response.json() if response.content else {}


def hub_edition(data: dict | None = None) -> dict:
    """The hub control set's edition (``data``: the hub document of its head; None: the seed's, for tests and the
    seed preview) with the control-set source: the head's deployment.edition.* fields are the single owner."""
    seed = live_state().control_seed().edition(data) if data is not None else host().edition_seed()
    source = (data or {}).get("source") or {}
    recorded = {"ControlSetVersion": str(source["version"]), "ControlSetDigest": source["digest"]} if source else {}
    return {**seed, "parameters": {**seed["parameters"], **recorded}}


def require_enforce_readiness(session, name: str) -> None:
    """Flag (never refuse) an ENFORCE edition unless wiring_preflight.enforce_readiness passes on the live Gateway (read-only):
    every target and every principal x action observed in the window has an ACTIVE, enforced permit and the shadow
    signal (DenyDecisions{Mode=LOG_ONLY}, LogOnlyDecisionFlips) is 0."""
    wiring = host().sibling_tool("wiring_preflight")
    config = environment(name)
    ctx = wiring.Context(wiring.dp.Live(session, CLIENT_CONFIG), config, live_register(name), config["account"],
                         config["region"], lambda path: {})
    hop = wiring.Hop("agentcore-wiring", "policy-engine")
    try:
        engine = ctx.output(ctx.stack("gateway_foundation"), "PolicyEngineArn")
        wiring.enforce_readiness(ctx, hop, engine, enforce=True)
    except wiring.Unreadable as error:
        print(f"WARN ENFORCE readiness cannot be read: {error}", file=sys.stderr)
        return
    gaps = [item.line() for item in hop.found if not item.ok]
    if gaps:  # report-only: a flag, never a refusal; blocking is a prod roadmap item
        print(f"WARN the {name} hub edition sets PolicyEngineMode ENFORCE and enforce_readiness has "
              f"{len(gaps)} gaps: " + "; ".join(gaps[:10]), file=sys.stderr)


def hub_publish(session, args, *, prompt=getpass.getpass, send=_send) -> dict:
    require_live_check(session, args.environment)
    edition = json.loads(args.hub_file.read_text(encoding="utf-8")).get("edition") or {}
    if edition.get("policy_engine_mode") == "ENFORCE":  # the head's in-effect mode
        require_enforce_readiness(session, args.environment)  # before any read or write of the publish
    table = session.resource("dynamodb", config=CLIENT_CONFIG).Table(
        stack(session, args.console_stack)["Outputs"]["ConsoleStateTableName"])
    scope_ref = hub_identity(args.environment)["scope_ref"]
    head = DynamoModelMap(table, kind=HEAD_KIND, model=ControlBundleHead).get(scope_ref)
    args.hub_version = (head.version if head else 0) + 1  # the next head number: the Console numbers heads one by one
    manifest, request, data = hub_bodies(session, args)
    current = DynamoModelMap(table, kind=HEAD_KIND, model=ControlBundleHead).get(data["scope_ref"])
    if data["version"] != (current.version if current else 0) + 1:  # the publisher numbers it from the head read
        raise StepRefused(f"{data['scope_ref']} head moved to @{current.version if current else 0} during the publish")
    scopes = write_scopes(session, args, data)
    base = stack(session, args.console_stack)["Outputs"]["ConsoleUrl"].rstrip("/")
    token = read_token(prompt, environment_name=args.environment)

    def call(method, path, body=None):
        status, answer = send(method, base + path, token=token, body=body)
        if status >= 300:  # the Console's refusal passes through unchanged
            raise StepRefused(f"{method} {path} answered {status}: {json.dumps(answer)[:4000]}")
        return answer

    draft = call("POST", "/v1/control/drafts", manifest.model_dump(mode="json"))
    body = request.model_copy(update={"expected_digest": draft["effective_digest"]}).model_dump(mode="json")
    activation = call("POST", f"/v1/control/drafts/{draft['draft_ref']}/catalog", body)
    head = call("GET", f"/v1/control/bundles/head?scope_ref={data['scope_ref']}")
    live_register(args.environment).record(
        "bundle_heads", data["scope_ref"], live_state().BundleHeadRecord, scope_ref=data["scope_ref"],
        version=head["version"], bundle_ref=head["bundle_ref"], bundle_digest=head["bundle_digest"],
        control_set_version=data["source"]["version"], control_set_digest=data["source"]["digest"])
    receipt = {"scopes": scopes, "draft_ref": draft["draft_ref"], "activation": activation.get("profile_ref"),
               "head": {name: head.get(name) for name in ("scope_ref", "version", "bundle_ref", "bundle_digest")}}
    print(json.dumps(receipt, sort_keys=True))
    return receipt


# --- DR21 kit rules (offline): the envelope and observability mandate a new kit is checked against ----------------
# 2.K removed the Console-driven onboarding preflight (owner option B: the executor deploys by hand); these pure rules
# stay for init and the probe kit tests.
GATEWAY_TARGET = "AWS::BedrockAgentCore::GatewayTarget"
AGENT_RUNTIME, MEMORY = "AWS::BedrockAgentCore::Runtime", "AWS::BedrockAgentCore::Memory"
# The e2e observability mandate: one entry per Gateway target type, its identity carrier, log/trace delivery and
# response-side record (owner rule 14 Nov). DR21 check "observability" refuses a kit target that does not meet it.
TARGET_OBSERVABILITY = ROOT / "apps/console/infra/config/target-observability.yaml"


def _lacks_envelope(headers) -> bool:
    """True unless ``headers`` is a list naming every ENVELOPE_HEADERS entry (HTTP names are case-insensitive)."""
    names = {item.lower() for item in headers if isinstance(item, str)} if isinstance(headers, list) else set()
    return not {item.lower() for item in ENVELOPE_HEADERS} <= names


@functools.cache
def observability_mandate(path: Path = TARGET_OBSERVABILITY) -> dict:
    """target-observability.yaml, validated: its schema, and every rule a target type requires has a refusal code."""
    data = yaml.safe_load(path.read_text(encoding="utf-8"))
    if data.get("schema_version") != "aigp.target-observability.v1":
        raise ValueError(f"{path.name}: schema_version is not aigp.target-observability.v1")
    unknown = sorted({rule for entry in data["targets"] for rule in entry["requires"]} - set(data["rules"]))
    if unknown or set(data["rules"].values()) - set(OBSERVABILITY_MUST):
        raise ValueError(f"{path.name}: rules without a refusal code or message: {unknown}")
    return data


def target_type(target: dict, mandate: dict) -> dict | None:
    """The mandate entry of a GatewayTarget: the first whose dotted ``match`` path is in its TargetConfiguration."""
    config = (target.get("Properties") or {}).get("TargetConfiguration") or {}
    for entry in mandate["targets"]:
        node = config
        for part in entry["match"].split("."):
            node = node.get(part) if isinstance(node, dict) else None
        if node is not None:
            return entry
    return None


def _forwards_headers(target: dict) -> bool:
    """A Gateway target whose type's mandate entry requires the envelope headers (MetadataConfiguration)."""
    entry = target_type(target, observability_mandate())
    return entry is not None and "envelope_headers" in entry["requires"]


def _lacks_aigp(target: dict) -> bool:
    """A Lambda tool target whose inline tools do not all accept an optional ``_eaip`` object (S3 schemas: unread,
    fail closed)."""
    tools = ((target.get("Properties") or {}).get("TargetConfiguration") or {}).get("Mcp", {}).get("Lambda", {}) \
        .get("ToolSchema", {}).get("InlinePayload")
    if not isinstance(tools, list):
        return True
    for tool in tools:
        schema = tool.get("InputSchema") if isinstance(tool, dict) else None
        if not isinstance(schema, dict):
            return True
        aigp = (schema.get("Properties") or {}).get("_eaip")
        if not isinstance(aigp, dict) or aigp.get("Type") != "object" or "_eaip" in (schema.get("Required") or ()):
            return True
    return False


ENVELOPE_KINDS = ("runtime_envelope_headers_missing", "target_envelope_headers_missing", "lambda_tool_aigp_missing")
# The developer-facing fix of each mandate refusal code: "your agent kit must <this> on <logical IDs>".
OBSERVABILITY_MUST = {
    "runtime_envelope_headers_missing": "set RequestHeaderConfiguration.RequestHeaderAllowlist to include "
                                        + ", ".join(ENVELOPE_HEADERS) + " on Runtimes",
    "target_envelope_headers_missing": "set MetadataConfiguration.AllowedRequestHeaders to include "
                                       + ", ".join(ENVELOPE_HEADERS) + " on Gateway targets",
    "lambda_tool_aigp_missing": "declare an optional `_eaip` object property (Type object, not required) in the inline "
                                "InputSchema of every tool on Lambda targets",
    "runtime_log_delivery_missing": "deliver APPLICATION_LOGS (AWS::Logs::DeliverySource on the Runtime ARN, a "
                                    "Delivery to a DeliveryDestination on a kit log group) for Runtimes",
    "memory_log_delivery_missing": "deliver APPLICATION_LOGS (AWS::Logs::DeliverySource on the Memory ARN, a "
                                   "Delivery to a DeliveryDestination on a kit log group) for Memories",
    "runtime_trace_delivery_missing": "deliver TRACES (AWS::Logs::DeliverySource on the Runtime ARN, a Delivery to an "
                                      "XRAY DeliveryDestination) for Runtimes",
    "lambda_tracing_missing": "set TracingConfig.Mode Active on the kit function (LambdaArn: !GetAtt <function>.Arn) "
                              "of Lambda targets",
    "lambda_log_group_missing": "set LoggingConfig.LogGroup to !Ref a kit AWS::Logs::LogGroup on the function of "
                                "Lambda targets",
    "log_retention_missing": "set RetentionInDays (!Ref LogRetentionDays, the edition's) on log groups",
    "log_masking_missing": "set a DataProtectionPolicy with a Deidentify (masking) statement on log groups",
    "target_type_unmapped": "use a Gateway target type that target-observability.yaml has an entry for, on targets",
}


def envelope_gaps(templates: list[dict]) -> dict[str, list[str]]:
    """The offline DR21 envelope rules (finding kind -> logical IDs): Runtimes and header-forwarding targets allow
    every ENVELOPE_HEADERS entry, and every Lambda tool accepts an optional ``_eaip`` object."""
    resources = {logical: body for t in templates for logical, body in t["Resources"].items()}
    targets = _kit_targets(templates)
    return dict(zip(ENVELOPE_KINDS, (
        sorted(logical for logical, body in resources.items() if body.get("Type") == AGENT_RUNTIME
               and _lacks_envelope(((body.get("Properties") or {}).get("RequestHeaderConfiguration") or {})
                                   .get("RequestHeaderAllowlist"))),
        sorted(logical for logical, body in targets.items() if _forwards_headers(body)
               and _lacks_envelope((body["Properties"].get("MetadataConfiguration") or {}).get("AllowedRequestHeaders"))),
        sorted(logical for logical, body in targets.items()
               if "Lambda" in ((body["Properties"].get("TargetConfiguration") or {}).get("Mcp") or {})
               and _lacks_aigp(body))), strict=True))


def _kit_targets(templates: list[dict]) -> dict[str, dict]:
    return {logical: body for template in templates for logical, body in template["Resources"].items()
            if body["Type"] == GATEWAY_TARGET}


# --- aigp init: a new use-case kit from the reference kit (onboarding proposal section 3, 10.3) -------------------
# Copied from the default kit at its record's pinned commit, so it is compliant by default (envelope headers, _eaip);
# the developer still owns compliance and DR21 refuses a kit that drops them. Nothing here calls AWS.
UNPINNED = "sha256:" + "0" * 64  # package_digest / control_bundle_digest until the first build and bundle
INIT_NAME = re.compile(r"^[a-z][a-z0-9]{2,11}$")  # + "prod" stays within ResourcePrefix ^[a-z][a-z0-9]{2,15}$
TOOLS_ONLY = ("kit/search-docs.yaml", "data", "tools/publish_docs.py", "tests/test_publish_docs.py")


def reference_kit(kit: dict, out: Path, *, commit: str | None = None, run=subprocess.run) -> None:
    """Export the default kit repository at ``commit`` (default: the local kit checkout's HEAD; no AWS) into ``out``:
    the local checkout when its HEAD is the commit, else a fresh clone of the kit's repository (committed files only,
    never local changes)."""
    import io
    import tarfile
    import tempfile

    local = ROOT / kit["checkout"]
    head = run(["git", "rev-parse", "HEAD"], cwd=local, capture_output=True, text=True, check=False) \
        if local.is_dir() else None
    if commit is None:
        if head is None or head.returncode != 0:
            raise StepRefused(f"no kit checkout at {local}: pass --kit-commit <sha>")
        commit = head.stdout.strip()
    with tempfile.TemporaryDirectory() as scratch:
        source = local
        if head is None or head.returncode != 0 or head.stdout.strip() != commit:
            source = Path(scratch) / "kit"
            run(["git", "clone", "--quiet", "--no-checkout", kit["repository"], str(source)], check=True)
        archive = run(["git", "archive", "--format=tar", commit], cwd=source, capture_output=True, check=True)
        with tarfile.open(fileobj=io.BytesIO(archive.stdout)) as tar:
            tar.extractall(out, filter="data")


PLATFORM_GUARD = ROOT / "apps/console/infra/guard/common.guard"  # the owner; a kit gets it written, never a copy
KIT_PLATFORM_GUARD = "infra/guard/platform/common.guard"


def write_platform_guard(kit_dir: Path) -> Path:
    """Write the platform's common.guard into a kit checkout (``infra/guard/platform/``, gitignored there), so the kit's
    own guard check runs the rules the platform enforces without the kit committing a copy."""
    target = kit_dir / KIT_PLATFORM_GUARD
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_bytes(PLATFORM_GUARD.read_bytes())
    return target


def init(args, *, run=subprocess.run) -> dict:
    """``init --name <use-case> --template hello|tools``: write the kit, validate it offline, print the record."""
    import shutil

    name, out = args.name, args.out or Path.cwd() / args.name
    if not INIT_NAME.fullmatch(name):
        raise StepRefused(f"--name {name!r} must match {INIT_NAME.pattern} (it is the kit's ResourcePrefix)")
    if out.exists():
        raise StepRefused(f"{out} exists; init never overwrites")
    config = environment(args.environment)
    hub = live_state().hub_document(config)
    hub["version"] = live_register(config["environment"]).require(f"bundle_heads.{hub['scope_ref']}").version
    reference_kit(config["kit"], out, commit=args.kit_commit, run=run)
    path = out / "kit/manifest.yaml"
    raw = yaml.safe_load(path.read_text(encoding="utf-8"))
    environment_name = config["environment"]
    raw.update(runtime_repository=f"aigp-{environment_name}-{name}", kit_id=f"{name}-dev-1",
               use_case_ref=f"use-case:{name}", agent_ref=f"agent:{name}", package_ref=name,
               package_digest=UNPINNED, control_bundle_ref=f"{hub['scope_ref']}@{hub['version']}",
               approved_bundle_version=hub["version"], control_bundle_digest=UNPINNED, release_seq=1,
               stack_name=f"aigp-{environment_name}-{name}-dev")
    for stage in raw["stages"]:
        stage["parameters"].update(ResourcePrefix=name + ("" if stage["name"] == "dev" else stage["name"]),
                                   UseCaseRef=f"use-case:{name}")
    if args.template == "hello":  # no tools: no search_docs target, no documents
        raw["templates"] = [item for item in raw["templates"] if item != "search-docs.yaml"]
        raw.pop("docs_manifest", None)
        for item in TOOLS_ONLY:
            target = out / item
            shutil.rmtree(target) if target.is_dir() else target.unlink(missing_ok=True)
    path.write_text(f"# aigp init --name {name} --template {args.template}: package_digest and "
                    "control_bundle_digest are placeholders until the first build and bundle.\n"
                    + yaml.safe_dump(raw, sort_keys=False), encoding="utf-8")
    write_platform_guard(out)
    load_manifest(out / "kit", config)
    templates = [load_template((out / "kit" / item).read_text(encoding="utf-8")) for item in raw["templates"]]
    if gaps := {kind: found for kind, found in envelope_gaps(templates).items() if found}:
        raise StepRefused(f"the new kit fails the DR21 envelope rules: {gaps}")
    print(f"""# Add to apps/console/infra/config/{environment_name}.toml (init never writes it):
[[use_cases]]
id = "{name}"
use_case_ref = "use-case:{name}"
application_ref = "application:{name}"
display_name = "{name}"
try_agent_target = "kit:dev/RuntimeTarget.Name"
generator = "aigp-{name}-kit-v1"

[use_cases.kit]
repository = "<your kit repository>"
commit = "<your kit commit>"
path = "kit"
""")
    return raw


def main(argv=None, *, session_factory=None, prompt=getpass.getpass, send=_send) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    commands = parser.add_subparsers(dest="command", required=True)
    hub = commands.add_parser("hub-publish")
    hub.add_argument("--environment", required=True, help="Environment data (demo.toml) and live-state register")
    hub.add_argument("--region", required=True)
    hub.add_argument("--console-stack", required=True)
    hub.add_argument("--hookup-stack", required=True)
    hub.add_argument("--hub-file", type=Path, help="A hub document from the hub head (default: the register's head)")
    # The scope records alone (create-only, no token, no publish): for a Console whose hub is already published.
    records = commands.add_parser("scopes")
    for name in ("--environment", "--region", "--console-stack"):
        records.add_argument(name, required=True)
    seed = commands.add_parser("seed-use-cases", help="T8.5: load [[use_cases]] into the use-case registry once")
    for name in ("--environment", "--region", "--console-stack"):
        seed.add_argument(name, required=True)
    backfill = commands.add_parser("record-bundle-digests",
                                   help="Record an older hub version's verified rules and catalog digest pair (read-only on AWS)")
    for name in ("--environment", "--region", "--console-stack", "--scope-ref"):
        backfill.add_argument(name, required=True)
    backfill.add_argument("--version", type=int, required=True)
    drift = commands.add_parser("head-drift", help="T10.1: the pinned values the published head changes, per use "
                                "case (read-only on AWS; a finding, no pause)")
    for name in ("--environment", "--region", "--console-stack", "--scope-ref"):
        drift.add_argument(name, required=True)
    start = commands.add_parser("init", help="A new use-case kit from the reference kit (offline, no AWS call)")
    start.add_argument("--name", required=True, help="The use case id; every ref and the ResourcePrefix derive from it")
    start.add_argument("--template", choices=("hello", "tools"), required=True)
    start.add_argument("--environment", required=True, help="Environment data (<name>.toml): reference kit and hub head")
    start.add_argument("--out", type=Path, help="The kit directory to write (default: ./<name>)")
    start.add_argument("--kit-commit", help="The reference kit commit (default: the kit checkout's git HEAD)")
    guard = commands.add_parser("platform-guard", help="Write the platform common.guard into a kit checkout (offline)")
    guard.add_argument("--kit-dir", type=Path, required=True, help="The kit checkout's root")
    aigp_agents = commands.add_parser("register-aigp-agents",
                                      help="Create and submit AIGP's own agent records in one stage's Agent Registry")
    for name in ("--environment", "--region", "--stage"):
        aigp_agents.add_argument(name, required=True)
    for name in ("use-case-bundle",):
        command = commands.add_parser(name)
        command.add_argument("--environment", required=True, help="Environment data (demo.toml) and live-state register")
        command.add_argument("--region", required=True)
        command.add_argument("--console-stack", required=True)
        command.add_argument("--scope-ref", required=True, help="The Control scope whose head the kit pins.")
        command.add_argument("--kit-dir", type=Path, help="The kit directory (default: --use-case's checkout)")
        command.add_argument("--use-case", help="The [[use_cases]] id whose kit checkout to read")
        command.add_argument("--out", type=Path, required=True)
        command.add_argument("--gateway-stack", help="Ignored: the Gateway URL comes from the active Gateway record")
    args = parser.parse_args(argv)
    if args.command == "platform-guard":
        print(write_platform_guard(args.kit_dir))
        return 0
    session = None if args.command == "init" else (session_factory or boto3.Session)(region_name=args.region)
    try:
        if args.command == "init":
            init(args)
        elif args.command == "hub-publish":
            if args.hub_file is None:  # the register's hub control-set head (live_state.py refresh reads it)
                args.hub_file = ROOT / "build/hub-head.json"
                args.hub_file.parent.mkdir(parents=True, exist_ok=True)
                args.hub_file.write_text(json.dumps(live_state().hub_head_document(environment(args.environment)),
                                                    indent=2) + "\n", encoding="utf-8")
            hub_publish(session, args, prompt=prompt, send=send)
        elif args.command == "record-bundle-digests":
            record_bundle_digests(session, args)
        elif args.command == "head-drift":
            head_drift(session, args)
        elif args.command == "register-aigp-agents":
            register_aigp_agents(session, args)
        elif args.command == "seed-use-cases":
            require_live_check(session, args.environment)
            print(json.dumps({"seeded": seed_use_cases(session, args)}))
        elif args.command == "scopes":
            require_live_check(session, args.environment)
            print(json.dumps({"scopes": write_scopes(session, args, live_state().hub_document(environment(args.environment)))}))
        else:
            use_case_bundle(session, args)
    except StepRefused as refused:
        print(f"STOP: {refused}", file=sys.stderr)
        return 1
    except live_state().LiveStateError as refused:
        print(f"STOP: {refused}", file=sys.stderr)
        return 1
    except KitRefused as refused:
        print(json.dumps({"refused": list(refused.reasons)}, indent=2), file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
