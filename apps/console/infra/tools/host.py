"""Adopter-owned CloudFront hosting flow: bootstrap, plan, deploy, configure, web.

This application tool owns fresh-stack bootstrap. SDK reviewed execution
remains limited to supported existing stacks; the reference worker uses that path.
Every infrastructure deploy consumes an exact, account/commit/asset-bound change set.
"""
from __future__ import annotations

import argparse
import base64
import contextlib
import fnmatch
import functools
import hashlib
import json
import mimetypes
import os
import re
import subprocess
import sys
import threading
import tomllib
from datetime import UTC, datetime, timedelta
from pathlib import Path
from types import SimpleNamespace
from urllib.parse import quote
from uuid import uuid4

import boto3
import yaml
from botocore.exceptions import ClientError, WaiterError

from aigp_delivery.deployment.provisioning.cloudformation_review import (
    describe_complete_change_set,
)

if not __package__:  # run as a script (python apps/console/infra/tools/<tool>.py): import the package from the root
    sys.path.insert(0, str(Path(__file__).resolve().parents[4]))

from apps.console.infra.tools import sibling_tool

ROOT = Path(__file__).resolve().parents[4]
IDENTITY_PARAMETERS = {
    "CreateCognito",
    "UseExternalIdentity", "ExternalUserPoolId", "ExternalIdentityRegion",
    "ExternalLoginOrigin", "IssuerTenantId", "GroupScopeMappingsJson",
    "ExternalGroupPrefix", "JwtIssuer", "JwtAudience", "IdentityProviderKind",
    "ProviderTenantMappingsJson", "RoleActionMappingsJson", "DemoUseCase", "OidcConnectSources",
    "RequiredOAuthScope", "ScopeClaim", "EnableIdentityDirectory", "EnableAdminIdentity", "EnableSpokeGroups", "TenantId",
    "SecurityDomain",
}
PLATFORM_PARAMETERS = {
    "OnboardingPoliciesJson", "OnboardingFactory", "TemporalFactory", "TelemetryFactory",
    *("OnboardingConfiguration" + field for field in ("Bucket", "Key", "Version", "Sha256")),
    *("TemporalConfiguration" + field for field in ("Bucket", "Key", "Version", "Sha256")),
    "TemporalCredentialArns",
    "RuntimeObservationLambdaArns",
    "AdoptionLayerArn",
    # AIGP agents (X-6b, X-12) and native registry approval (CTL-4); console.yaml checks each pattern.
    "AigpAgentsGatewayUrl", "AigpAgentsGuardrailId", "AigpAgentsGuardrailVersion",
    "AigpSecurityAgentSpaceId", "AigpDevOpsAgentSpaceId", "AigpDevOpsAgentRegion", "StageRegistryArns",
    "StageRegistryKeyArn",
    "ConversationLogPrefixes",  # DR16 conversation view, in AigpAgentsSettings
    "GatewayActiveParameter", "CostAllocationTag", "RateUsageNamespace", "RateUsageDimension",  # 2.G
    "SettingsAppConfigJson",  # P5 settings runner (AIGP_SETTINGS_APPCONFIG), from the foundation's SettingsAppConfig
    "ModelRoutesConfigJson",  # hub model routes (AIGP_MODEL_ROUTES), from the routes stack's ModelRoutesConfig
    "ModelInvocationLogGroupName",  # the daily cost rollup's token source (bedrock-invocation-logging LogGroupName)
    "SizeCheckFunctionArn",  # the daily cost rollup's size-check refusals (size-interceptor SizeInterceptorFunctionArn)
    # The AIGP demo Gateway's policy engine (CTL-5) and its AppConfig control documents (EXE-2, CON-5),
    # from the Gateway foundation outputs (demo.toml [platform_from_outputs]) on the second Console pass.
    "PlatformKeyArn", "GatewayPolicyEngineArn", "GatewayPolicyEngineKeyArn", "GatewayAppConfigApplicationId",
    "GatewayHeadEnvironmentId", "GatewayHeadProfileId", "GatewayOverridesEnvironmentId", "GatewayOverridesProfileId",
    # DR24 A1: the approved configuration pin profile the outbox reads at run time.
    "GatewayApprovedConfigurationEnvironmentId", "GatewayApprovedConfigurationProfileId",
    # DR24 A5: v2 once every interceptor accepts a pinned Gateway head (demo.toml [platform]).
    "GatewayHeadSchema",
    # v2 once every interceptor reads budget caps in the Gateway overrides (demo.toml [platform]).
    "GatewayOverridesSchema",
    "ProvisioningStateMachineArn",  # T8.13 provisioning flow, in AigpAgentsSettings
    "BuildSourceBucketName",  # #830 Build package view (build_package.py), in AigpAgentsSettings
    # CTL-1: the hub scope the outbox caches and copies to the Gateway head; demo.toml reads it from the hub file.
    "ControlHubScopeRef",
}
AUTHORIZATION_PARAMETERS = (
    "AuthorizationArtifactBucket", "AuthorizationArtifactKey",
    "AuthorizationArtifactVersion", "AuthorizationArtifactSha256",
)
HARDENING_FILE = ROOT / "production/hardening.toml"
# Console hook values in hardening.toml, by the console.yaml parameter that carries them.
# OnboardingFactory is absent: environments map it as data ([platform]).
HARDENING_CONSOLE_PARAMETERS = {"AIGP_CONSOLE_APPROVAL_ISSUER": "ApprovalIssuer"}
# The one persona table (plan WP CON-1): console.yaml, shared_identity.py and demo read it.
ROLES = ROOT / "apps/console/infra/config/roles.json"
# The edition switches the Control bundle carries (ControlBundle.edition.parameters): the hub control set's
# deployment.edition.* fields (control_seed.json seeds them once); stack steps and use_case_kit.py read them from the
# verified bundle head, never from a file.
EDITION_PARAMETERS = frozenset({"DataDeletionPolicy", "NamedDataDeletionPolicy", "PointInTimeRecovery", "BucketVersioning",
                                "LogRetentionDays", "TableDeletionProtection", "HardeningMode", "AigpAgentsEvaluations",
                                "PolicyEngineMode", "OnboardingWindowHours", "IamAnalysis",
                                "SdkRelease", "ModelFaultInjection", "ReportLiveReads", "UseCaseApprovers",
                                "SeparationOfDuties"})
# The Console Lambda's edition switches (console.yaml): only the verified bundle head sets them (Hosting.console_edition),
# never hardening.toml; before the first hub publish the stack keeps its previous value or the fail-closed default.
# PolicyEngineMode: the same owner as the Gateway (the edition), so the Console never disagrees with the engine (14 Nov).
# IamAnalysis, OnboardingWindowHours and AigpAgentsEvaluations are not either (T10.4): the Console API reads them from
# the verified hub head (control_bundles.hub_edition_value), so no Console up carries them.
CONSOLE_EDITION_PARAMETERS = frozenset({"PolicyEngineMode"})
AGENT_MODEL_PROFILES = ROOT / "apps/console/api/src/aigp_console_api/aigp_agents/model_profiles.toml"
INLINE_TEMPLATE_BYTES = 51_200
# The IAM types whose name property needs CAPABILITY_NAMED_IAM (CloudFormation's acknowledgement).
NAMED_IAM = {"AWS::IAM::Role": "RoleName", "AWS::IAM::ManagedPolicy": "ManagedPolicyName",
             "AWS::IAM::User": "UserName", "AWS::IAM::Group": "GroupName", "AWS::IAM::InstanceProfile": "InstanceProfileName"}
S3_TEMPLATE_BYTES = 1_048_576
SSE_S3 = "AES256"  # sentinel: bootstrap artifacts bucket uses SSE-S3, not a KMS key


class CfnLoader(yaml.SafeLoader):
    """A YAML loader that reads CloudFormation short-form intrinsics (!Ref, !Sub, ...)."""
    pass


def intrinsic(loader, tag, node):
    """Turn a CloudFormation short-form tag into its long form (Ref, Condition or Fn::<tag>)."""
    value = loader.construct_scalar(node) if isinstance(node, yaml.ScalarNode) else loader.construct_sequence(node) if isinstance(node, yaml.SequenceNode) else loader.construct_mapping(node)
    key = tag if tag in {'Ref', 'Condition'} else f'Fn::{tag}'
    if tag == 'GetAtt' and isinstance(value, str):
        value = value.split('.', 1)
    return {key: value}


CfnLoader.add_multi_constructor('!', intrinsic)


def encryption_fields(key):
    """Return the S3 encryption fields for a KMS key ARN or SSE-S3."""
    return {"encryption_key_arn": None, "server_side_encryption": "AES256"} if key == SSE_S3 else {"encryption_key_arn": key}


def sha(path):
    """Return the SHA-256 hex digest of a file."""
    return hashlib.sha256(path.read_bytes()).hexdigest()


def canonical(value):
    """Return a value's canonical JSON bytes (sorted keys, compact)."""
    return json.dumps(value, sort_keys=True, separators=(',', ':')).encode()


def save(path, value):
    """Write a value as JSON through a temporary file, then replace the target."""
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_suffix('.tmp')
    with temporary.open('w') as stream:
        stream.write(json.dumps(value, indent=2, default=str) + '\n')
        stream.flush()
        os.fsync(stream.fileno())
    temporary.replace(path)
    if os.name == 'posix':
        directory = os.open(path.parent, os.O_RDONLY)
        try:
            os.fsync(directory)
        finally:
            os.close(directory)


def hardening_parameters(template, path=None, edition=None):
    """The Console stack's values for the parameters this template declares: the verified hub head's edition
    (``edition``) once one exists, else the seed's (control_seed.json; the Console hosts the Control publisher, so no
    bundle exists before it), plus hardening.toml's Console hooks. A missing hardening file passes nothing, so the
    production template defaults apply. The Console's own edition switches (CONSOLE_EDITION_PARAMETERS) never come
    from here, only from the bundle head.
    """
    path = HARDENING_FILE if path is None else path
    if not path.is_file():
        return {}
    values = {**(edition if edition else edition_seed(path)["parameters"]), **console_hooks(path)}
    declared = template.get("Parameters", {})
    return {name: value for name, value in values.items() if name in declared and name not in CONSOLE_EDITION_PARAMETERS}


def console_hooks(path=None):
    """hardening.toml's Console hook values for the selected mode, by the console.yaml parameter that carries them."""
    config = tomllib.loads((HARDENING_FILE if path is None else path).read_text(encoding="utf-8"))
    profile = config.get("profiles", {}).get(config.get("mode"), {})
    if not isinstance(profile.get("console"), dict):
        raise ValueError(f"production/hardening.toml has no complete profile for mode {config.get('mode')!r}")
    return {HARDENING_CONSOLE_PARAMETERS[name]: str(value) for name, value in profile["console"].items()
            if name in HARDENING_CONSOLE_PARAMETERS}


class StaleBundle(ValueError):
    """The hosting bundle is missing or was not built from this clean checkout; host.py up stops with the rebuild."""


class EditionMissing(ValueError):
    """The verified Control bundle head carries no edition (published before editions existed)."""


def edition_seed(path=None):
    """The seed's ControlBundle.edition (control_seed.json) for hardening.toml's mode: the bootstrap values before the
    first hub publish, every edition switch set. After seed-hub the hub control set owns them."""
    mode = tomllib.loads((HARDENING_FILE if path is None else path).read_text(encoding="utf-8")).get("mode")
    seed = sibling_tool("live_state").control_seed()
    if mode not in seed.EDITIONS:
        raise ValueError(f"production/hardening.toml has no complete profile for mode {mode!r}")
    edition = seed.edition(seed.seed_document(mode))
    if set(edition["parameters"]) != EDITION_PARAMETERS:
        raise ValueError(f"control_seed.json edition {mode!r} must set exactly the edition switches "
                         f"{sorted(EDITION_PARAMETERS)}; it sets {sorted(edition['parameters'])}")
    return edition


def agent_model_parameters(template, path=None):
    """The agents' model profile ids, read from model_profiles.toml, for the IAM grant on them."""
    profile = tomllib.loads((AGENT_MODEL_PROFILES if path is None else path).read_text(encoding="utf-8"))
    assistive = profile["profiles"]["assistive"]
    values = {"AigpAgentsPrimaryModelId": assistive["primary"], "AigpAgentsFallbackModelId": assistive.get("fallback", "")}
    declared = template.get("Parameters", {})
    return {name: value for name, value in values.items() if name in declared}


def observer_parameters(template):
    """ObserverConfig's deep-link values (#846, #849) for the console.yaml parameters that carry them; it owns them."""
    from aigp_console_api.observability_plane import ObserverConfig

    config = ObserverConfig(region=None)
    values = {"ObserverConsoleUrlTemplate": config.console_url_template,
              "ObserverAgentCoreSessionFragment": config.agentcore_session_fragment,
              "ObserverRuntimeEndpoint": config.runtime_endpoint}
    declared = template.get("Parameters", {})
    return {name: value for name, value in values.items() if name in declared}


def report_live_reads(config):
    """DR35: the hub control set's edition ``report_live_reads``; before seed-hub every wiring stage reads ("run",
    the stricter choice)."""
    live_state = sibling_tool("live_state")
    try:
        return str(live_state.hub_value(config, "edition.report_live_reads"))
    except live_state.LiveStateError:
        return "run"


def environment_config(environment, path=None):
    """Load one environment's data file (environments.py: names derived from the environment name); an unknown
    environment fails closed."""
    config = environments().load(environment, path)
    use_cases().derive(config)  # the per-use-case values, from [[use_cases]] (DR29 A)
    identity = config.get("identity", {})
    if identity.get("CreateCognito") != "false" or identity.get("UseExternalIdentity") != "true":
        raise ValueError(f"Environment {environment!r} must use the existing pool: CreateCognito=false, UseExternalIdentity=true")
    if (set(identity) | set(config.get("identity_from_ssm", {}))) - IDENTITY_PARAMETERS:
        raise ValueError("Environment identity can only set declared identity parameters")
    if (set(config.get("platform", {})) | set(config.get("platform_from_outputs", {}))) - PLATFORM_PARAMETERS:
        raise ValueError("Environment platform values can only set declared platform parameters")
    if set(config.get("platform", {})) & set(config.get("platform_from_outputs", {})):
        raise ValueError("A platform parameter comes from the data file or from a stack output, never both")
    return config


def platform_values(config):
    """[platform] values; a table is a JSON object, its "hub:" values come from the hub file (hub_value)."""
    def value(source):
        return hub_value(config, source.removeprefix("hub:")) if source.startswith("hub:") else source
    values = {name: json.dumps({key: value(item) for key, item in source.items()}, separators=(",", ":"))
              if isinstance(source, dict) else value(source) for name, source in config.get("platform", {}).items()}
    # The active Gateway record's one owner is [gateway] active_parameter (gateway_binding.py reads it).
    if active := config.get("gateway", {}).get("active_parameter"):
        values["GatewayActiveParameter"] = active
    return values


def gateway_record(config):
    """The active Gateway record (SSM, ``[gateway] active_parameter``) as a dict; only aigp_deploy writes it.
    Missing or malformed fails closed (gateway_binding.GatewayRecord.parse)."""
    from aigp_console_api.gateway_binding import GatewayRecord

    name = config["gateway"]["active_parameter"].replace("{environment}", config["environment"])
    try:
        raw = boto3.client("ssm", region_name=config["region"]).get_parameter(Name=name)["Parameter"]["Value"]
    except ClientError as error:
        raise ValueError(f"the Gateway record {name} cannot be read ({error}); seed it: aigp_deploy gateway-record "
                         "--init") from None
    record = GatewayRecord.parse(raw)
    return {field: getattr(record, field) for field in record.__slots__}


def record_value(config, field):
    """A "record:<field>" source: one field of the active Gateway record (an unknown field fails closed)."""
    record = gateway_record(config)
    if field not in record:
        raise ValueError(f"record:{field} is not a Gateway record field; known: {sorted(record)}")
    return str(record[field])


def platform_from_outputs(config, stack_state):
    """Platform parameters read from deployed stack outputs ("<stack>/<OutputKey>").

    A list of sources is one comma-joined value (a CommaDelimitedList parameter). A stack that does not exist yet
    (the first Console pass) adds nothing, so the stack keeps its previous value; an existing stack without the output fails closed. DR24 C2: a copy of another stack's parameter
    ("<stack>/parameter:<Key>") is refused; read the value from its single owner instead.
    """
    values = {}
    for name, sources in config.get("platform_from_outputs", {}).items():
        found_all = []
        for source in sources if isinstance(sources, list) else [sources]:  # a list: comma-joined, in order
            if source.startswith("record:"):
                found_all.append(record_value(config, source.removeprefix("record:")))
                continue
            stack_name, field = source.split("/", 1)
            if ":" in field:
                raise ValueError(f"{name}: {source} is not a stack output; copy no other stack's parameter (DR24 C2)")
            stack = stack_state(stack_name)
            if not stack:
                break
            found = {item["OutputKey"]: item["OutputValue"] for item in stack.get("Outputs", [])}
            if not found.get(field):
                raise ValueError(f"{name}: stack {stack_name} has no output {field}")
            found_all.append(found[field])
        else:
            values[name] = ",".join(found_all)
    return values


# The security domain the shared pool's tenant maps to (shared_identity.py uses the same mapping).
SECURITY_DOMAIN = "security-domain:aigp-console"


def pool_identity(pool_id):
    """The Console identity parameters that name the shared pool, all from its one ID (the live-state register's)."""
    return {"ExternalUserPoolId": pool_id, "IssuerTenantId": pool_id,
            "ProviderTenantMappingsJson": json.dumps({f"cognito:{pool_id}": SECURITY_DOMAIN}, separators=(",", ":"))}


def environment_identity(config, ssm, pool_id):
    """Resolve the environment's identity parameters; issuer and audience come from SSM, the pool from the
    live-state register (``pool_id``), never by hand."""
    identity = {**config["identity"], **pool_identity(pool_id),
                **from_ssm(config, ssm, config.get("identity_from_ssm", {}))}
    identity.setdefault("RoleActionMappingsJson", role_table())
    # The CSP connect sources: the Region's Cognito IdP endpoint, then the hosted UI domain (as shared_identity.py).
    identity.setdefault("OidcConnectSources", f"https://cognito-idp.{identity['ExternalIdentityRegion']}.amazonaws.com "
                                              f"{identity['ExternalLoginOrigin']}")
    identity.setdefault("DemoUseCase", "")  # empty turns the demo use case's delete protection off
    return identity


def role_table():
    """roles.json role_actions, the one persona table, as the RoleActionMappingsJson parameter (gap 18)."""
    return json.dumps(json.loads(ROLES.read_text())["role_actions"], separators=(",", ":"))


def from_ssm(config, ssm, names):
    """Read published stack outputs (read-only); a missing one fails closed."""
    prefix, values = config["ssm_prefix"], {}
    for name, suffixes in names.items():
        found = []
        for suffix in [suffixes] if isinstance(suffixes, str) else suffixes:  # a list joins a CommaDelimitedList
            try:
                found.append(ssm.get_parameter(Name=prefix + suffix)["Parameter"]["Value"])
            except ClientError as error:
                if error.response["Error"]["Code"] == "ParameterNotFound":
                    raise ValueError(f"{name} is not published yet at {prefix + suffix}; deploy the identity stack first") from error
                raise
        values[name] = ",".join(found)
    return values


def platform_scope(config, name):
    """The environment's OAuth scope ``<ResourceServerIdentifier>/<name>``: demo.toml owns the resource server, the token
    catalog's platform_scopes own the name (T4.2); a name the catalog does not list refuses (iam_render.RenderError)."""
    entry = sibling_tool("iam_render").render_scopes({"Aigp::ScopeEntry": name}, source="demo.toml")
    return f"{config['identity_stack']['ResourceServerIdentifier']}/{entry['ScopeName']}"


def gateway_parameters(config, boundary_arn, pool_id):
    """Per-stack parameters of the AIGP demo Gateway (plan 8.5); the engine mode is an edition switch (the bundle), the
    pool comes from the live-state register (``pool_id``)."""
    gateway, stacks = config["gateway"], config["stacks"]
    if gateway["name"].startswith("eaip-shared-gateway"):
        raise ValueError("The AIGP demo Gateway name must not start with eaip-shared-gateway")
    if {gateway[part]["GatewayName"] for part in ("key", "foundation", "execution_role")} != {gateway["name"]} \
            or not ((slot_b := gateway["foundation"]["GatewayBName"]).startswith(gateway["name"] + "-")
                    or not slot_b and gateway["foundation"]["ActiveGatewaySlot"] != "B"):
        raise ValueError("The key, foundation (slot A) and execution-role stacks name the Gateway [gateway] name; "
                         "slot B's GatewayBName starts with it and \"-\" (the role trusts <name>-*) and is set "
                         "while ActiveGatewaySlot is B")
    return {
        stacks["gateway_key"]: dict(gateway["key"]),
        # GatewayAName defaults to slot A's GatewayName; "" retires slot A (shared-services.yaml Rules check the rest).
        stacks["gateway_foundation"]: {"UserPoolId": pool_id, "GatewayAName": gateway["foundation"]["GatewayName"],
                                       **gateway["foundation"], "ResourcePrefix": gateway["name"],
                                       "GatewayActiveParameter": gateway["active_parameter"],
                                       "GatewayScope": platform_scope(config, "invoke"),
                                       "ConsoleScope": platform_scope(config, "console")},
        stacks["gateway_execution_role"]: {**gateway["execution_role"], "PermissionsBoundaryArn": boundary_arn},
    }


def source_commit():
    """Return the HEAD commit of this checkout."""
    return subprocess.run(["git", "rev-parse", "HEAD"], cwd=ROOT, capture_output=True, text=True, check=True).stdout.strip()


def rebuild_round(bundle, environment, *, run=subprocess.run, builder=None):
    """T1.1 without the hand rebuild: a deploying command on a stale round pin rebuilds the signed SDK candidate and
    the bundle at HEAD (build_bundle.rebuild, what .local-secrets/bundle.sh runs), so a new round starts there. A
    checkout with changes or a failed rebuild refuses: a round still deploys exactly one pinned release."""
    git = functools.partial(run, cwd=ROOT, capture_output=True, text=True, check=True)
    head = git(["git", "rev-parse", "HEAD"]).stdout.strip()
    if git(["git", "status", "--porcelain"]).stdout.strip():
        print(f"STOP: the round pin is stale and the checkout has changes, so no rebuild at HEAD {head[:12]}; "
              "commit or stash them and re-run")
        raise SystemExit(1)
    builder = builder or sibling_tool("build_bundle")
    try:
        manifest = json.loads((Path(bundle) / "bundle.json").read_text())
        complete = set(manifest.get("artifacts", {})) == set(code_artifacts()[1:]) \
            and set(manifest.get("templates", {})) == set(builder.TEMPLATE_ARTIFACTS)
        stale = set(builder.stale_components(manifest, root=ROOT)) if complete else None
    except (OSError, ValueError, KeyError, TypeError):
        stale = None
    try:
        if stale is not None and stale <= {"web"}:
            # No backend source changed (T1.2): only the web assets are rebuilt and the pin moves to HEAD.
            print(f"ROUND: the pin is stale, no backend source changed; rebuilding the web assets only at HEAD "
                  f"{head[:12]}", flush=True)
            builder.web_only(Path(bundle))
            return
        print(f"ROUND: the pin is stale; rebuilding the bundle (and the SDK candidate if an SDK source changed) at "
              f"HEAD {head[:12]} for a new round", flush=True)
        builder.rebuild(Path(bundle), environment=environment)
    except Exception as error:  # noqa: BLE001 - any failure refuses the round, with its cause
        print(f"STOP: the rebuild at HEAD {head[:12]} failed, nothing deployed: {type(error).__name__}: {error}")
        raise SystemExit(1) from None


def doctor(runner, config, session, identity, environment, deploys=True):
    """live_runner preflight, or the passed one an earlier step of this chain recorded under the same fingerprint
    within demo.toml preflight_reuse_minutes (printed with its receipt digest). Static credentials always run it: their
    expiry is checked against the slot each time. ``deploys`` False (READ_ONLY): the round check only reports, so a
    read-only command also reuses a deploying pass (it passed the stricter round check); never the other way."""
    clock, method, fingerprint, fingerprints = runner.SystemClock(), runner.credential_method(session), None, ()
    if method in runner.RENEWING_METHODS and runner.reuse_window(config):
        try:
            state = sibling_tool("live_state").Register(
                ROOT / config["live_runner"]["receipts_dir"] / environment / "live-state.json", environment).load()
            git = functools.partial(subprocess.run, cwd=ROOT, capture_output=True, text=True, check=True)
            base = {
                "kind": "live_runner", "account": identity.get("Account"), "region": session.region_name,
                "caller": identity.get("Arn"), "inputs_tree": runner.inputs_tree(), "credentials": method,
                "worktree": git(["git", "status", "--porcelain"]).stdout, "lock": (ROOT / ".git/index.lock").exists(),
                "live_runner": config["live_runner"],
                "register": sibling_tool("live_state").content_digest(
                    state, include={"kms_keys", "tags", "shared_identity", "artifacts"})}
            # A report-only round pass never serves a deploy: "deploys" is part of the fingerprint.
            fingerprint = runner.digest({**base, "deploys": deploys})
            fingerprints = (fingerprint,) if deploys else (fingerprint, runner.digest({**base, "deploys": True}))
        except Exception:  # noqa: BLE001 - no fingerprint, no reuse: the preflight runs
            fingerprint, fingerprints = None, ()
    for candidate in fingerprints:
        path = runner.reuse_path(config, candidate)
        found = runner.reusable(path, candidate, now=clock.now(), max_age=runner.reuse_window(config))
        if found:
            age = (clock.now() - datetime.fromisoformat(found["at"])).total_seconds()
            print(json.dumps({"preflight": "live_runner", "preflight_reused": [item["name"] for item in found["preflight"]],
                              "preflight_digest": found["preflight_digest"], "receipt": str(path),
                              "receipt_digest": found["receipt_digest"], "preflight_age_seconds": round(age)}))
            return [runner.Check(**item) for item in found["preflight"]]
    checks = runner.preflight(config, identity=identity, region=session.region_name,
                              credential_expiry=runner.credential_expiry(session), credential_method=method,
                              clock=clock, environment=environment, deploys=deploys)
    if fingerprint and all(check.ok for check in checks):
        runner.store_reusable(runner.reuse_path(config, fingerprint), fingerprint,
                              [{"name": check.name, "ok": check.ok, "detail": check.detail} for check in checks],
                              now=clock.now())
    return checks


PHASE = ["starting"]  # what heartbeat names: the phase this run is in


@contextlib.contextmanager
def timed(phase):
    """live_runner.timed: one TIMING line for ``phase`` when --timings (or AIGP_TIMINGS=1) is on. The heartbeat names
    ``phase`` while it runs and the phase before it afterwards, never a finished one."""
    before, PHASE[0] = PHASE[0], phase
    try:
        with sibling_tool("live_runner").timed(phase):
            yield
    finally:
        PHASE[0] = before


def waiting(phase, wait):
    """Run ``wait()`` (a CloudFormation waiter) with the heartbeat naming ``phase``, then restore the phase before it,
    so a long step after the wait never shows a stack it no longer waits for."""
    before, PHASE[0] = PHASE[0], phase
    try:
        return wait()
    finally:
        PHASE[0] = before


def heartbeat(operation, every=30.0):
    """One flushed progress line at least every ``every`` s while this process runs, so a long preflight or
    CloudFormation wait never looks stuck (a daemon thread: it ends with the process)."""
    import time

    start = time.monotonic()

    def beat():
        while True:
            time.sleep(every)
            print(f"... host.py {operation} still running: {PHASE[0]}, {time.monotonic() - start:.0f} s", flush=True)
    threading.Thread(target=beat, daemon=True, name="heartbeat").start()


def register_reuse_window(config):
    """demo.toml register_reuse_minutes, never past preflight_reuse_minutes (a reused register never outlives the
    preflight reuse it feeds); absent or 0: always refresh."""
    minutes = min(config["live_runner"].get("register_reuse_minutes", 0),
                  config["live_runner"].get("preflight_reuse_minutes", 0))
    return timedelta(minutes=max(minutes, 0))


def refresh_before_preflight(config, environment, session, clock=None, reuse=False):
    """live_state.refresh (read-only, as the caller's own role, never Admin) right before a step's preflight, so the
    register it reads is current (14 Nov: permit activations moved the hub head between steps). At most demo.toml
    register_refresh_seconds; any failure stops the step. Returns the refresh time and post-refresh content digest.
    ``reuse`` (read-only commands, a round's planning pass): a refresh at most register_reuse_window old is kept, and
    the returned record says so with its age; an unreadable, unstamped or future-dated register refreshes."""
    live_state, budget = sibling_tool("live_state"), config["live_runner"]["register_refresh_seconds"]
    clock = clock or (lambda: datetime.now(UTC))
    start = clock()
    register = live_state.Register(ROOT / config["live_runner"]["receipts_dir"] / environment / "live-state.json",
                                   environment)
    window = register_reuse_window(config) if reuse else timedelta(0)
    if window > timedelta(0):
        try:
            state = register.load()
            age = start - state.refreshed_at if state.refreshed_at else None
        except Exception:  # noqa: BLE001 - an unreadable register is never reused: refresh it
            age = None
        if age is not None and timedelta(0) <= age <= window:
            reused = {"register_refreshed_at": state.refreshed_at.isoformat(),
                      "register_digest": live_state.content_digest(state), "register_reused": True,
                      "register_age_seconds": round(age.total_seconds())}
            print(json.dumps(reused))
            return reused

    def deadline(**_):
        if (clock() - start).total_seconds() > budget:
            raise live_state.LiveStateError(f"the refresh exceeded register_refresh_seconds ({budget} s)")
    session.events.register("before-call", deadline)
    try:
        state = live_state.refresh_as_caller(register, session, config)
    except Exception as error:  # noqa: BLE001 - fail closed: no preflight on a register that could not be refreshed
        print(f"STOP: the live-state register could not be refreshed before the preflight: {error}")
        raise SystemExit(1) from None
    refreshed = {"register_refreshed_at": state.refreshed_at.isoformat(),
                 "register_digest": live_state.content_digest(state)}
    print(json.dumps(refreshed))
    return refreshed


def environments():
    """environments.py (the environment data files, plan X-2); never through sibling_tool."""
    from apps.console.infra.tools import environments

    return environments


def use_cases():
    """use_cases.py ([[use_cases]] derivation); never through sibling_tool, which tests replace."""
    from apps.console.infra.tools import use_cases

    return use_cases


def record_execution(config, kind, step, key):
    """T5.5: live_runner's execution ledger, under this module's ROOT (aigp status counts it per round)."""
    sibling_tool("live_runner").record_execution(config, kind, step, key, root=ROOT)


def stack_step_parameters(config, name, template, *, outputs, ssm_values, inputs, source_revision, edition,
                          pool_id=None):
    """Resolve one demo.toml [stack_steps.<name>] to template parameters; anything missing or extra fails closed.

    Order: the environment's Gateway data (gateway_parameters), the step's literals, deployed stack outputs
    ("<stack>/<OutputKey>"), published SSM values, the owner's inputs file, then the edition
    switches the template declares, from ``edition()`` (the verified Control bundle's edition.parameters). Only the
    bundle sets those: a different value from anywhere else is refused, and none is left to a template default.
    ``pool_id`` returns the shared pool ID (the live-state register's) for the environment's Gateway stacks.
    """
    step = config["stack_steps"][name]
    stack, declared = step["stack"], template.get("Parameters", {})
    if stack.startswith("eaip-shared"):
        raise ValueError(f"{name}: demo stack steps never touch {stack}")
    values = {}
    if stack in config["stacks"].values():
        boundary = outputs(config["stacks"]["bootstrap"])["BoundaryArn"]
        if pool_id is None:
            raise ValueError(f"{name}: the Gateway stacks need the shared pool ID from the live-state register")
        values.update(gateway_parameters(config, boundary, pool_id()).get(stack, {}))
    if stack == config["stacks"]["bootstrap"]:  # T4.1: the owner bootstrap's values are the [bootstrap] table's
        values.update(config["bootstrap"], SharedUserPoolId=pool_id())
    if step["template"].endswith("/provisioning-flow.yaml"):  # T8.13: the binding's pool and resource server
        values.update(UserPoolId=pool_id(), ResourceServerIdentifier=config["identity_stack"]["ResourceServerIdentifier"])
    values.update(step.get("parameters", {}))
    live_state = sibling_tool("live_state")
    # Control policy the hub file owns (dotted path), never a template default or a copy here.
    # A list goes to a CommaDelimitedList parameter (model_fallback.status_codes, .errors) as "a,b", never its repr.
    values.update({key: ",".join(map(str, value)) if isinstance(value := live_state.hub_value(config, path), list)
                   else value for key, path in step.get("from_hub", {}).items()})
    if "StageStackPrefix" in declared:  # the prefix of every stage stack name (hookup_lambda.stack_name)
        from aigp_console_api.onboarding.use_case_binding import STAGE_STACK_PREFIX as STACK_PREFIX
        values["StageStackPrefix"] = STACK_PREFIX
    for key, source in step.get("from_outputs", {}).items():
        if source.startswith("record:"):
            values[key] = record_value(config, source.removeprefix("record:"))
            continue
        stack_name, output = source.split("/", 1)
        found = outputs(stack_name)
        if output not in found:
            raise ValueError(f"{name}: {key} needs output {output} of {stack_name}, which it does not have")
        values[key] = found[output]
    values.update(ssm_values(step.get("from_ssm", {})))
    wanted, given = set(step.get("inputs", [])), set(inputs or {})
    optional = set(step.get("optional_inputs", ()))
    if optional - wanted:
        raise ValueError(f"{name}: optional_inputs {sorted(optional - wanted)} are not inputs")
    if not wanted - optional <= given <= wanted:
        raise ValueError(f"{name}: --inputs must give exactly {sorted(wanted)}; missing {sorted(wanted - optional - given)}, "
                         f"extra {sorted(given - wanted)}")
    values.update(inputs or {})
    if "SourceRevision" in declared:
        values.setdefault("SourceRevision", source_revision)
    covered = sorted(EDITION_PARAMETERS & set(declared))
    if covered:
        switches = edition()
        missing = [key for key in covered if key not in switches]
        clash = [key for key in covered if key in values and str(values[key]) != switches.get(key)]
        if missing or clash:
            raise ValueError(f"{name}: the Control bundle's edition owns {covered}; it lacks {missing}, and demo.toml "
                             f"or the inputs file sets {clash} otherwise")
        values.update({key: switches[key] for key in covered})
    unknown = set(values) - set(declared)
    if unknown:
        raise ValueError(f"{name}: {sorted(unknown)} are not parameters of {step['template']}")
    if "GatewayName" in declared and values.get("GatewayName", declared["GatewayName"].get("Default")) != config["gateway"]["name"]:
        raise ValueError(f"{name}: GatewayName must be {config['gateway']['name']}, never the template default")
    # The bootstrap's [bootstrap] values name the shared resources its boundary denies; no other value may name them.
    denied = set(config["bootstrap"]) if stack == config["stacks"]["bootstrap"] else set()
    if any(str(value).startswith("eaip-shared-gateway") for key, value in values.items() if key not in denied):
        raise ValueError(f"{name}: a parameter names eaip-shared-gateway; demo steps never touch it")
    values = {key: str(value) for key, value in values.items()}
    if "VersionInputsSha256" in declared:  # DR24 C4: a Lambda version republishes on its inputs, not each commit
        values["VersionInputsSha256"] = hashlib.sha256(canonical({"template": template, "parameters": values})).hexdigest()
    return values


# Where a stack step's owner input can be read instead (demo.toml inputs_from): "<kind>:<stack>/<Key>", a
# "value:<text>" default, a
# "per_stage:<source with {stage}>" (one per hub CD stage), a "role_name:<stack>/<role ARN output>" (that role's
# name), a "live:<path>" (or "live_base64:<path>", a hex SHA-256 as Lambda CodeSha256) value of the
# live-state register (live_state.py), a "config:<key>" top-level value of the environment file, a "hub:<dotted.key>" value of the hub control-set head (live_state.hub_value:
# Control owns every budget amount, owner decision 2026-11-11), or a list (comma-joined) or table (JSON object) of those.
INPUT_SOURCES = {
    "parameter": lambda stack: {item["ParameterKey"]: item["ParameterValue"] for item in stack.get("Parameters", [])},
    "output": lambda stack: {item["OutputKey"]: item["OutputValue"] for item in stack.get("Outputs", [])},
    # The foundation models an inference profile ARN output routes to (GetInferenceProfile), comma-joined.
    "profile_models": lambda stack: INPUT_SOURCES["output"](stack),
    # The role name a role ARN output names (its last path segment): a stack that outputs only the ARN.
    "role_name": lambda stack: {key: value.rsplit("/", 1)[-1] for key, value in INPUT_SOURCES["output"](stack).items()
                                if ":role/" in value},
}


CONSOLE_ARTIFACT = "console-lambda"  # live_state.CONSOLE_ARTIFACT: the register record host.py deploy writes
ARTIFACT_CODE_KEYS = {"LambdaArtifactKey", "CodeKey"}  # the template parameters that carry the artifact's key


@functools.cache
def code_artifacts():
    """Every Lambda code artifact Console `up` uploads and records: the Console zip and, DR24 A6, one zip per
    component (build_bundle.COMPONENT_ARTIFACTS owns the names)."""
    return (CONSOLE_ARTIFACT, *sibling_tool("build_bundle").COMPONENT_ARTIFACTS)


def artifact_coded(step):
    """The code artifact an demo.toml stack step takes its Lambda code pin from (live:artifacts.<artifact>.*), or None."""
    named = {str(source).split(":", 1)[-1].split(".")[1] for source in step.get("inputs_from", {}).values()
             if isinstance(source, str) and str(source).split(":", 1)[-1].startswith("artifacts.")}
    coded = sorted(named & set(code_artifacts()))
    if len(coded) > 1:
        raise ValueError(f"A stack step takes its code from one artifact, not {coded}")
    return coded[0] if coded else None


def artifact_functions(template):
    """Logical IDs of the Lambda functions whose code is the artifact (Code or CodeUri refers to its key)."""
    def refers(value):
        if isinstance(value, dict):
            return value.get("Ref") in ARTIFACT_CODE_KEYS or any(refers(item) for item in value.values())
        return isinstance(value, list) and any(refers(item) for item in value)
    return {logical for logical, resource in template.get("Resources", {}).items()
            if resource.get("Type") in {"AWS::Lambda::Function", "AWS::Serverless::Function"}
            and refers({key: resource.get("Properties", {}).get(key) for key in ("Code", "CodeUri")})}


CODE_ROLL_STEP = "demo-console-code"  # S25: the approvals key of a Console code roll (no stack update)
RELEASE_DIGEST = "LambdaReleaseDigest"


def with_release_digest(template, stack, parameters):
    """``parameters`` with LambdaReleaseDigest set from the template and every other effective value: SAM publishes
    new alias versions exactly when an `up` changes something (a configuration change included), never otherwise."""
    if RELEASE_DIGEST not in template.get("Parameters", {}):
        return parameters
    declared = set(template["Parameters"]) - {RELEASE_DIGEST}  # a parameter the stack held before is no input
    values = {name: value for name, value in effective_parameter_values(template, stack, parameters).items()
              if name in declared}
    digest = hashlib.sha256(canonical({"template": hashlib.sha256(canonical(template)).hexdigest(),
                                       "parameters": values})).hexdigest()
    return [*(item for item in parameters if item["ParameterKey"] != RELEASE_DIGEST),
            {"ParameterKey": RELEASE_DIGEST, "ParameterValue": digest}]


def retained_version(change):
    """A change set Remove of a Lambda version whose DeletionPolicy keeps it (SAM's superseded alias versions)."""
    return change.get("ResourceType") == "AWS::Lambda::Version" and change.get("PolicyAction") == "Retain"


LIVE_KINDS = {"live": str, "live_base64": lambda value: sibling_tool("live_state").hex_to_code_sha256(value)}


def hub_value(config, reference):
    """A "hub:<dotted.key>" value of the hub control-set head (live_state.hub_value); a missing key raises: no value
    is ever defaulted. ``scope_ref`` is hub:<environment>, the only scope hub publish accepts, so the Console stack
    (deployed before seed-hub, it hosts the publisher) never needs a head for it."""
    if reference == "scope_ref":
        return f"hub:{config['environment']}"
    value = sibling_tool("live_state").hub_value(config, reference)
    return str(value).lower() if isinstance(value, bool) else str(value)  # a CloudFormation "true"/"false"


def live_inputs(config, name, live, *, missing_ok=False):
    """The inputs of one step the live-state register holds (demo.toml "live:" sources); a stale value fails closed,
    a missing one too unless ``missing_ok`` (stack-inputs then lists it as still missing)."""
    values = {}
    for key, source in config["stack_steps"][name].get("inputs_from", {}).items():
        kind, _, reference = source.partition(":") if isinstance(source, str) else ("", "", "")
        if kind in LIVE_KINDS:
            if live is None:
                raise ValueError(f"{name}: {key} comes from the live-state register; none was given")
            try:
                values[key] = LIVE_KINDS[kind](live.require(reference))
            except LookupError:  # live_state.Missing
                if not missing_ok:
                    raise
    return values


def output_backed(source):
    """True when every part of an inputs_from source is a deployed stack's output (output:, role_name:,
    profile_models:, per_stage:output:): that stack is the value's live owner, so stack-inputs refreshes it."""
    if isinstance(source, (list, dict)):
        return all(map(output_backed, source.values() if isinstance(source, dict) else source))
    kind, _, reference = source.partition(":")
    return output_backed(reference) if kind == "per_stage" else kind in {"output", "role_name", "profile_models"}


def derive_stack_inputs(config, stack_state, existing, steps=None, inference_profile=None, live=None, refreshed=None):
    """The stack-step inputs file, with every value a deployed stack already holds filled in (read-only).

    Returns (inputs, owner_provided): owner values in ``existing`` are kept; a derived value that differs from
    one there fails closed. ``owner_provided`` lists, per step, the inputs still missing. An empty deployed
    value (for example a Console parameter not set yet) counts as missing. With ``steps``, only those steps are
    derived; every other step keeps its entry as it is (a step already applied keeps the inputs it ran with).
    ``inference_profile`` maps a profile ARN to its destination model ARNs (Bedrock GetInferenceProfile).
    ``live`` is the live-state register: a "live:" value always replaces the one in ``existing`` (never stale).
    ``refreshed`` (stack-inputs): a file value a stack output owns (output_backed) that differs is replaced and
    recorded here as step -> key -> [old, new]; one whose output cannot be read now fails closed. Without it, any
    differing deployed value fails closed (stack-step checks the file it is given; it never rewrites it).
    """
    inputs, owner_provided = {}, {}
    # A step whose inputs a command supplies (supplied_by) never needs owner values in this file.
    owned = {name for name, step in config["stack_steps"].items() if step.get("inputs") and not step.get("supplied_by")}
    unknown = sorted(set(steps or ()) - owned)
    if unknown:
        raise ValueError(f"{unknown} are not stack steps with inputs")
    for name, step in config["stack_steps"].items():
        if name not in owned:
            continue
        if steps and name not in steps:
            if name in existing:
                inputs[name] = existing[name]
            continue
        sources = step.get("inputs_from", {})
        if set(sources) - set(step["inputs"]):
            raise ValueError(f"{name}: inputs_from names {sorted(set(sources) - set(step['inputs']))}, not inputs")
        def resolve(key, source):
            # A list joins its values with commas (a CommaDelimitedList); a table is a JSON object. Either is
            # empty until every part is known.
            if isinstance(source, list):
                parts = [resolve(key, item) for item in source]
                return ",".join(dict.fromkeys(",".join(parts).split(","))) if all(parts) else ""
            if isinstance(source, dict):
                parts = {field: resolve(key, item) for field, item in source.items()}
                return json.dumps(parts, sort_keys=True, separators=(",", ":")) if all(parts.values()) else ""
            kind, reference = source.split(":", 1)
            if kind == "per_stage":  # one source per hub CD stage, in CD order
                return resolve(key, [reference.format(stage=stage)
                                     for stage in sibling_tool("live_state").cd_stages(config)])
            if kind == "value":
                return reference
            if kind == "config":  # a top-level value this environment file owns (ssm_prefix)
                return str(config[reference])
            if kind == "hub":
                return hub_value(config, reference)
            if kind == "record":  # the active Gateway record (aigp_deploy gateway-record / swap-gateway)
                return record_value(config, reference)
            if kind in LIVE_KINDS:
                return live_inputs({"stack_steps": {name: {"inputs_from": {key: source}}}}, name, live,
                                   missing_ok=True).get(key, "")
            stack_name, field = reference.split("/", 1)
            state = stack_state(stack_name) or {}
            value = INPUT_SOURCES[kind](state).get(field, "")
            if not value and kind == "output" and stack_name == step["stack"]:
                # shortcut: a stack deployed before its template had this output keeps its own same-named parameter
                # (model-routes' Route<N>), so the first up after the upgrade never empties a slot; once that stack
                # redeploys the output exists and wins (an empty slot's parameter is "" too).
                value = INPUT_SOURCES["parameter"](state).get(field, "")
            if value and kind == "profile_models":
                if inference_profile is None:
                    raise ValueError(f"{name}: {key} needs GetInferenceProfile for {value}")
                models = list(inference_profile(value))
                if not models:
                    raise ValueError(f"{name}: {key}: {value} routes to no foundation model")
                value = ",".join(models)
            return value

        derived = {key: value for key, value in ((key, resolve(key, source)) for key, source in sources.items()) if value}
        given = existing.get(name, {})
        # A demo.toml "value:" default yields to the owner's value; a deployed value never does.
        defaults = {key for key, source in sources.items() if isinstance(source, str) and source.startswith("value:")}
        registered = {key for key, source in sources.items() if isinstance(source, str)
                      and source.split(":", 1)[0] in LIVE_KINDS}
        conflict = sorted(key for key in derived if key in given and given[key] != derived[key]
                          and key not in defaults | registered)
        moved = []
        if refreshed is not None:
            unreadable = sorted(key for key in given if key in sources and key not in derived
                                and output_backed(sources[key]))
            if unreadable:
                raise ValueError(f"{name}: {unreadable} come from stack outputs that cannot be read now ("
                                 + "; ".join(f"{key}: {sources[key]}" for key in unreadable)
                                 + "); nothing was written")
            moved = [key for key in conflict if output_backed(sources[key])]
            if moved:
                refreshed[name] = {key: [given[key], derived[key]] for key in moved}
            conflict = [key for key in conflict if key not in moved]
        if conflict:
            now = "; ".join(f"{key}: the file has {given[key]}, {sources[key]} now holds {derived[key]}" for key in conflict)
            owned = [key for key in conflict if not output_backed(sources[key])]
            fix = (f"remove {owned} from the inputs file (no stack output owns them), then run host.py stack-inputs "
                   f"--for-step {name}" if owned else
                   f"run host.py stack-inputs --for-step {name} (it refreshes values a stack output owns)")
            raise ValueError(f"{name}: {conflict} in the inputs file differ from the deployed values ({now}); {fix}")
        # Equal where both hold a key, except an owner-overridden default; the register's value always wins.
        inputs[name] = {**derived, **given, **{key: derived[key] for key in [*registered, *moved] if key in derived}}
        # optional_inputs: empty until their source stack exists (a later re-run of the step binds them).
        missing = [key for key in step["inputs"] if not inputs[name].get(key) and key not in step.get("optional_inputs", ())]
        if missing:
            owner_provided[name] = missing
    return inputs, owner_provided


def load_planned_template(path=ROOT / "apps/console/infra/templates/console.yaml", environment=None, **sources):
    """A template (console.yaml by default) as host.py plans it: its catalog-rendered role policies filled
    (iam_render, T3.1) and its Environment parameter filled with ``environment`` (iam_render.fold_environment);
    ``sources`` replace iam_render.SOURCES paths (the catalogs of another revision)."""
    return sibling_tool("iam_render").rendered(Path(path), load=lambda item: yaml.load(item.read_text(), Loader=CfnLoader),
                                               environment=environment, **sources)


def load_step_template(step, environment):
    """A step template by path from the repository root (a kit template: its [[use_cases]] checkout must exist), its
    catalog-rendered role policies filled (iam_render, T3.5: the hook-up roles), planned for ``environment``."""
    path = (ROOT / step["template"]).resolve()
    if not path.is_file():
        raise ValueError(f"Template {step['template']} is missing; check out the repository its [[use_cases]] record names")
    return load_planned_template(path, environment)


def window_modes(family_modes):
    """DR13: a step in the bootstrap window (demo.toml window = true) keeps its opt-out. The Gateway it builds is not
    complete yet, so the wiring stages (wiring_preflight.STAGES) only report there, in the preflight and the verify."""
    return {**family_modes, **dict.fromkeys(sibling_tool("wiring_preflight").STAGES.values(), "report")}


def step_fingerprint(template, values, artifact_sha256=None):
    """DR24 A4/C3: what one stack step deploys: its template, its resolved parameters and, for an artifact-coded step,
    the Console Lambda artifact digest the register records. The step receipt binds it (``step_fingerprint``)."""
    return fingerprint_of(hashlib.sha256(canonical(template)).hexdigest(), values, artifact_sha256)


def fingerprint_of(template_sha256, values, artifact_sha256=None):
    """Return the digest of a template, its parameter values and artifact, which a plan binds."""
    return "sha256:" + hashlib.sha256(canonical({
        "template_sha256": template_sha256, "parameters": values, "artifact_sha256": artifact_sha256})).hexdigest()


def receipt_fingerprint(receipt):
    """The fingerprint a receipt binds. A receipt written before T1.3 has none: its own template_sha256 and parameters
    stand in, with no artifact digest, so an artifact-coded step on such a receipt never matches (it runs)."""
    return receipt.get("step_fingerprint") or fingerprint_of(receipt.get("template_sha256"), receipt.get("parameters"))


def deploy_plan_path(config):
    """plan-deploy's receipt: the ordered steps of the deploy chain it planned (receipts_dir/deploy-plan.json)."""
    return ROOT / config["live_runner"]["receipts_dir"] / "deploy-plan.json"


def last_step_receipt(config, name):
    """The step's last applied receipt (stack-step writes it under receipts_dir/stack-steps), or None when it is
    missing, unreadable or fails its own receipt_digest: an unknown receipt is never a reason to skip."""
    path = ROOT / config["live_runner"]["receipts_dir"] / "stack-steps" / f"{name}.json"
    try:
        body = json.loads(path.read_text())
    except (OSError, ValueError):
        return None
    runner = sibling_tool("live_runner")
    if not isinstance(body, dict) or body.get("receipt_digest") != runner.digest(
            {key: value for key, value in body.items() if key != "receipt_digest"}):
        return None
    return body


def unchanged_since_receipt(receipt, fingerprint, stack):
    """True only when the last receipt binds this fingerprint and the stack is still what that receipt applied: the
    same stack ID, a settled non-rollback status and no update after the receipt. Anything else means run the step."""
    if not receipt or not stack or receipt_fingerprint(receipt) != fingerprint:
        return False
    status = stack.get("StackStatus", "")
    if stack.get("StackId") != receipt.get("stack_id") or not status.endswith("_COMPLETE") or "ROLLBACK" in status:
        return False
    updated = stack.get("LastUpdatedTime") or stack.get("CreationTime")
    try:
        return updated <= datetime.fromisoformat(receipt["at"])
    except (KeyError, TypeError, ValueError):
        return False


def change_set_digest(plan):
    """The approved form of the CloudFormation Changes digest that create_plan computes."""
    return "sha256:" + plan["effects_sha256"]


def approval_digest(plan, preflight_digest):
    """What the owner approves for a stack step: the Changes digest bound to the deploy preflight that passed on it."""
    if not preflight_digest:
        raise ValueError("a change set without a deploy preflight cannot be approved")
    return "sha256:" + hashlib.sha256(canonical({"changes": change_set_digest(plan),
                                                 "preflight": preflight_digest})).hexdigest()


def plan_tags(stack, name, capability, environment):
    """The tags create_plan puts on a stack (and CloudFormation propagates to its resources): the tag policy's
    required tags (live_state.required_tags, apps/console/infra/guard/tag-policy.json) and the descriptive ones."""
    tags = {item["Key"]: item["Value"] for item in (stack or {}).get("Tags", ())}
    purpose = "reference" if name.endswith("-reference") else "operational"
    tags.update({"aigp:layer": "application" if purpose == "reference" else "platform", "aigp:purpose": purpose})
    if stack and stack.get("StackId"):
        tags["aigp:source-stack"] = stack["StackId"]
    # Teardown discovers demo stacks by aigp:environment (F11.1); a stack outside any environment (host.py deploy)
    # carries every required tag but that one.
    tags.update(sibling_tool("live_state").required_tags(environment or None, capability))
    return tags


class AwaitingApproval(Exception):
    """A change set whose Changes digest the owner has not approved; nothing was executed."""


def require_approval(plan, approvals, command):
    """Print the Changes of a planned stack and refuse it unless approvals[its step name] is exactly its digest.
    ``command(step, digest)`` is the host.py approve command the STOP prints."""
    live_state = sibling_tool("live_state")
    stack, digest = plan["stack_name"], change_set_digest(plan)
    step = live_state.approval_key(stack)
    print(json.dumps({"stack": stack, "step": step, "change_set_arn": plan["change_set_arn"],
                      "changes": change_set_summary(plan), "changes_digest": digest}, indent=2))
    if approvals.get(step) != digest:
        raise AwaitingApproval(f"STOP: {stack} is not approved. Review the changes above; " + approve_hint(
            lambda: f"once the owner approves, run this and re-run:\n  {command(step, digest)}"))


def approve_hint(command) -> str:
    """The "run host.py approve" line, unless aigp_deploy runs this (AIGP_DEPLOY_CONFIRMS): it asks for the typed
    confirmation itself and writes the approval, so printing a command the owner must not run would mislead."""
    if os.environ.get("AIGP_DEPLOY_CONFIRMS") == "1":
        return "aigp_deploy asks for the typed confirmation next and writes the approval."
    return command()


def approvals_file(config):
    """The approvals file the demo commands read: <receipts_dir>/<environment>/approved-digests.json (live_state)."""
    return ROOT / config["live_runner"]["receipts_dir"] / config["environment"] / sibling_tool("live_state").APPROVED_DIGESTS


def up_stacks(config):
    """The stacks `host.py up` plans (bundle/up-plans/<stack>.json), by their approval key (step name)."""
    console = config["stacks"]["console"]
    return {sibling_tool("live_state").approval_key(stack): stack for stack in (
        config["stacks"]["identity"], f"{console}-artifacts", console, config["stacks"]["console_reference"])}


def planned_plan_path(config, bundle, step):
    """Where ``step``'s latest planned change set is saved (bundle/demo-steps or bundle/up-plans)."""
    up = up_stacks(config)
    if step == CODE_ROLL_STEP or step in config["stack_steps"]:
        return bundle / "demo-steps" / f"{step}.plan.json"
    if step not in up:
        raise ValueError(f"unknown step {step!r}; known: {sorted({*config['stack_steps'], *up, CODE_ROLL_STEP})}")
    return bundle / "up-plans" / f"{up[step]}.json"


def planned_approval(config, bundle, step):
    """The digest the owner approves for ``step``'s latest planned change set: a stack step's plan
    (bundle/demo-steps/<step>.plan.json, bound to its passing preflight) or one `up` planned (bundle/up-plans).
    Refuses an unknown step, a step with no saved plan and a plan whose preflight failed."""
    if step == CODE_ROLL_STEP:  # S25: roll-artifact's Console code roll (bundle/demo-steps/demo-console-code.plan.json)
        try:
            return json.loads((bundle / "demo-steps" / f"{step}.plan.json").read_text())["digest"]
        except (OSError, ValueError, KeyError):
            raise ValueError(f"{step} has no planned code roll; plan it first (host.py roll-artifact)") from None
    path = planned_plan_path(config, bundle, step)
    try:
        plan = json.loads(path.read_text())
    except (OSError, ValueError):
        raise ValueError(f"{step} has no planned change set ({path}); plan it first (host.py round)") from None
    if step not in config["stack_steps"]:
        return change_set_digest(plan)
    if not plan.get("preflight_digest") or plan.get("no_changes"):
        raise ValueError(f"{step}: its latest plan has no approvable digest (failed preflight or no changes)")
    return approval_digest(plan, plan["preflight_digest"])


def approval_applied(config, step, digest, environment):
    """True when ``digest`` for ``step`` already ran: its stack-step receipt names it, or the register records it as
    the Changes digest that made the stack's state (the Console). Unknown means not applied (fail closed)."""
    receipt = last_step_receipt(config, step)
    if receipt and receipt.get("approved_digest") == digest:
        return True
    live_state = sibling_tool("live_state")
    register = live_state.Register(ROOT / config["live_runner"]["receipts_dir"] / environment / "live-state.json",
                                   environment)
    if step == CODE_ROLL_STEP:  # applied: the register's Console artifact is the zip that roll planned
        try:
            plan = json.loads((ROOT / config["live_runner"]["doctor"]["bundle"] / "demo-steps" / f"{step}.plan.json")
                              .read_text())
            return plan["digest"] == digest and register.require(
                f"artifacts.{CONSOLE_ARTIFACT}.sha256", max_age=None) == plan["artifact"]["sha256"]
        except (LookupError, ValueError, OSError):
            return False
    stack = config["stack_steps"].get(step, {}).get("stack") or up_stacks(config).get(step)
    try:
        return register.require(f"stacks.{stack}.change_set_digest", max_age=None) == digest
    except (LookupError, ValueError, OSError):
        return False


def approve(config, step, digest, *, bundle, approvals, environment, replace=False):
    """Write approvals[step] = digest (the approvals file key is the step name, #595), local files only.

    Refuses a digest other than the one of the step's latest plan, an unknown step, and replacing a different
    approval that has not been applied yet unless ``replace``."""
    expected = planned_approval(config, bundle, step)
    if digest != expected:
        raise ValueError(f"{digest} is not the digest of {step}'s latest plan ({expected}); nothing written")
    current = json.loads(approvals.read_text()) if approvals.is_file() else {}
    held = current.get(step)
    if held and held != digest and not replace and not approval_applied(config, step, held, environment):
        raise ValueError(f"{approvals} already approves {held} for {step} and no receipt shows it applied; pass "
                         f"--replace to approve {digest} instead; nothing written")
    save(approvals, {**current, step: digest})
    print(f"APPROVED {step}: {digest} ({approvals})")


def change_set_summary(plan):
    """Return the logical ID, type, action and replacement of each change in a plan."""
    return [{"logical_id": change["LogicalResourceId"], "type": change.get("ResourceType", ""),
             "action": change["Action"], "replacement": change.get("Replacement", "False")}
            for change in (effect["ResourceChange"] for effect in plan["effects"])]


# The only Cognito resources an demo identity change set may add or modify (plan 8.5, additive only): the agent's
# machine client is the probe Runtime's own Gateway identity (Token Vault M2M); the Gateway's runtime client is the
# Gateway's own identity on its Runtime targets (OAUTH CLIENT_CREDENTIALS).
NP_IDENTITY_RESOURCES = {"ResourceServer", "BrowserClient", "AgentMachineClient", "GatewayRuntimeMachineClient"}


def check_identity_effects(effects):
    """Refuse any demo identity change set that touches the pool itself or anything it does not own."""
    for effect in effects:
        change = effect["ResourceChange"]
        kind, logical = change.get("ResourceType", ""), change.get("LogicalResourceId")
        if kind in {"AWS::Cognito::UserPool", "AWS::Cognito::UserPoolDomain"}:
            raise ValueError(f"An demo change set may never contain {kind}")
        if kind.startswith("AWS::Cognito::") and (change["Action"] not in {"Add", "Modify"}
                                                  or logical not in NP_IDENTITY_RESOURCES):
            raise ValueError(f"demo identity may only add or modify its own client and resource server, not {logical}")


DO_NOT_DELETE = ROOT / "apps/console/infra/config/shared-identity-do-not-delete.json"


def protected_stack(config, name, path=DO_NOT_DELETE):
    """True if the one do-not-delete list (X-11's file; demo.toml keeps no copy) protects stack ``name`` in this
    environment's account and Region. Stack items never name the pool, so no register is needed here."""

    arn = f"arn:aws:cloudformation:{config['region']}:{config['account']}:stack/{name}/"
    return any(item["kind"] == "cloudformation-stack" and fnmatch.fnmatchcase(arn, item["match"])
               for item in json.loads(path.read_text(encoding="utf-8"))["items"])


def teardown_plan(config, discovered, environment=None):
    """Stateless demo stacks found by tag, consumers first; nothing on the do-not-delete list, ever."""
    environment = environment or config["environment"]
    from aigp_delivery.deployment import (
        ResourceInventory,
        ResourceKind,
        ResourceRef,
        build_teardown_plan,
    )

    teardown = config["teardown"]
    if any(protected_stack(config, name) for name in teardown["stateless"]):
        raise ValueError("A do-not-delete stack is listed as stateless; fix the environment data")
    depends_on = teardown.get("depends_on", {})
    selected = [name for name in teardown["stateless"] if name in discovered]
    if any(protected_stack(config, name) for name in selected):
        raise ValueError("A do-not-delete stack is in the teardown plan; fix the environment data")
    inventory = ResourceInventory(application_id=f"aigp-{environment}", resources=tuple(
        ResourceRef(resource_id=name, kind=ResourceKind.CLOUDFORMATION_STACK, name=name, region=config["region"],
                    depends_on=tuple(item for item in depends_on.get(name, []) if item in selected))
        for name in selected))
    return build_teardown_plan(inventory, "hard", account_id=config["account"], environment=environment,
                               metadata={"skipped_untracked": sorted(set(discovered) - set(selected))})


def foreign_stacks(config, names, stack_tags, environment):
    """Stacks of a teardown plan that are not AIGP's in this environment: neither tagged aigp:project=AIGP and
    aigp:environment=<environment> (tag policy) nor a stage stack the hook-up flow names (live_state.stage_stack_names)."""
    stages = set(sibling_tool("live_state").stage_stack_names(config))
    return sorted(name for name in names if name not in stages and not (
        stack_tags.get(name, {}).get("aigp:project") == "AIGP"
        and stack_tags.get(name, {}).get("aigp:environment") == environment))


def outside_stack_plan(state, now):
    """The register's teardown inventory (live_state outside_stacks) as plan items. Refuses a stale inventory and an
    item whose owner the tag policy does not allow (foreign); an item the do-not-delete list holds is marked blocked,
    never removed."""

    live_state = sibling_tool("live_state")
    if state.tag_inventory_at is None or now - state.tag_inventory_at > live_state.DEFAULT_MAX_AGE:
        raise ValueError(f"The teardown inventory of {state.environment} is missing or stale; run live_state.py "
                         f"refresh --environment {state.environment} first")
    policy = live_state.tag_policy()
    classes = {item["id"]: item for item in policy["outside_stacks"]}
    owners = policy["required_tags"]["aigp:owner"]["allowed"]
    pool = state.shared_identity.get("pool")
    protected = pool.do_not_delete if pool else ()
    items = []
    for record in sorted(state.outside_stacks.values(), key=lambda item: (item.item_class, item.ref)):
        if record.item_class not in classes or record.owner not in owners:
            raise ValueError(f"Refusing a teardown plan with {record.ref}: class {record.item_class} or owner "
                             f"{record.owner} is not the tag policy's")
        kinds = classes[record.item_class]["do_not_delete_kinds"]
        blocked = [item["ref"] for item in protected if item["kind"] in kinds
                   and fnmatch.fnmatchcase(record.ref, item["match"])
                   and not any(fnmatch.fnmatchcase(record.ref, other) for other in item.get("except", ()))]
        items.append({"class": record.item_class, "ref": record.ref, "owner": record.owner,
                      "teardown": "blocked" if blocked and record.teardown == "remove" else record.teardown,
                      "how": record.how, "created_by": record.created_by, "detail": record.detail,
                      **({"do_not_delete": blocked} if blocked else {})})
    return items


# Owner decision 2026-12-09: the binding stack's shared-pool client is the owner's to delete (aigp-demo-boundary denies
# cognito-idp:DeleteUserPoolClient to every AIGP role), so the stack delete retains it.
# What the owner does with each resource type the binding template keeps on stack delete (DeletionPolicy Retain*).


# The OIDC scopes the Console web requests beside its resource scope (shared-identity.yaml BrowserClient).
CONSOLE_SIGN_IN_SCOPES = ("openid", "email", "profile")


def console_token_scopes(scope):
    """The exact scopes a Console user's access token carries: the one source for sign-in and the Gateway."""
    return (*CONSOLE_SIGN_IN_SCOPES, scope)


def runtime_config(outputs, scope, version):
    """The web runtime configuration, every endpoint taken from the deployed stack outputs (F4.4)."""
    return {'mode': 'oidc', 'provider': 'cognito', 'version': version, 'authority': outputs['ConsoleAuthority'],
            'clientId': outputs['ConsoleClientId'], 'scope': ' '.join(console_token_scopes(scope)),
            'authorizationEndpoint': outputs['ConsoleLoginOrigin'] + '/oauth2/authorize',
            'tokenEndpoint': outputs['ConsoleLoginOrigin'] + '/oauth2/token',
            'logoutEndpoint': outputs['ConsoleLoginOrigin'] + '/logout',
            'redirectUri': outputs['ConsoleUrl'] + '/authenticate/', 'logoutUri': outputs['ConsoleUrl'] + '/'}


def select_callback_origin(stack, requested):
    """A fresh stack may start on localhost; an existing stack keeps its CloudFront ConsoleUrl (F4.2)."""
    if not stack:
        return requested or "https://localhost"
    origin = requested or {item["OutputKey"]: item["OutputValue"] for item in stack.get("Outputs", [])}.get("ConsoleUrl")
    if not origin or re.fullmatch(r"https://localhost(:\d+)?", origin):
        raise ValueError("Refusing a missing or localhost CallbackOrigin on an existing stack; "
                         "pass --callback-origin or deploy so the stack has a ConsoleUrl output")
    return origin


# Values a profile may never lower on a stack that already runs with the protected value.
PROTECTED_HARDENING = {"DataDeletionPolicy": "Retain", "NamedDataDeletionPolicy": "RetainExceptOnCreate",
                       "PointInTimeRecovery": "true",
                       "TableDeletionProtection": "true"}


def lowered_protection(stack, hardening):
    """The protected values these parameters would lower on the running stack."""
    previous = {item["ParameterKey"]: item.get("ParameterValue") for item in (stack or {}).get("Parameters", [])}
    return sorted(name for name, protected in PROTECTED_HARDENING.items()
                  if previous.get(name) == protected and hardening.get(name, protected) != protected)


def refuse_protection_downgrade(stack, hardening):
    """A stack deployed with production data protection keeps it; lowering needs a new stack."""
    lowered = lowered_protection(stack, hardening)
    if lowered:
        raise ValueError(f"Refusing to lower data protection on an existing stack: {', '.join(lowered)}; "
                         "deploy the demo profile to a new stack instead")


def effective_parameter_values(template, stack, parameters):
    """Return the parameter values a change set will use: defaults, then the stack's, then the new ones."""
    values = {name: item.get("Default", "") for name, item in template.get("Parameters", {}).items()}
    values.update({item["ParameterKey"]: item["ParameterValue"] for item in (stack or {}).get("Parameters", [])})
    for item in parameters:
        if not item.get("UsePreviousValue"):
            values[item["ParameterKey"]] = item["ParameterValue"]
    return values


def validate_native_platform_bindings(values, *, client, account, region, manifest_bucket):
    """Read approved immutable configurations before publishing deploy assets.

    Configuration references and IAM allowlists must describe the same exact
    native ports. An enabled factory cannot rely on mutable or missing inputs.
    """
    env = {"AWS_REGION": region, "AIGP_CONSOLE_MANIFEST_BUCKET": manifest_bucket}
    factories = {
        "Onboarding": "aigp_console_api.providers.aws.platform_onboarding:configure",
        "Temporal": "aigp_console_api.providers.aws.platform_temporal:configure",
    }
    configurations = {}
    for capability, native_factory in factories.items():
        references = [values.get(capability + "Configuration" + field, "")
                      for field in ("Bucket", "Key", "Version", "Sha256")]
        factory = values.get(capability + "Factory", "")
        if factory == native_factory and not all(references):
            raise ValueError("A native platform factory requires a complete approved configuration reference")
        if any(references):
            if factory != native_factory or not all(references):
                raise ValueError("Pinned native platform configuration must match its approved factory")
            for field, value in zip(("BUCKET", "KEY", "VERSION", "SHA256"), references, strict=True):
                env["AIGP_CONSOLE_" + capability.upper() + "_CONFIGURATION_" + field] = value
            if capability == "Onboarding":
                from aigp_console_api.providers.aws.platform_onboarding import load_configuration
            else:
                from aigp_console_api.providers.aws.platform_temporal import load_configuration
            configurations[capability] = load_configuration(environ=env, client=client)
    onboarding = configurations.get("Onboarding")
    expected_functions = set()
    if onboarding is not None:
        for binding in onboarding.lambda_runtime_bindings:
            arn = binding.qualified_function_arn
            if not arn.startswith(f"arn:aws:lambda:{region}:{account}:function:"):
                raise ValueError("Approved runtime binding belongs to a different account or Region")
            expected_functions.update((arn, arn.rsplit(":", 1)[0]))
        domain = values.get("SecurityDomain")
        if any(profile.allocation_policy.security_domain_ref != domain for profile in onboarding.profiles):
            raise ValueError("Approved allocation policy differs from the Console security domain")
    functions = {value for value in values.get("RuntimeObservationLambdaArns", "").split(",") if value}
    if functions != expected_functions:
        raise ValueError("Runtime observation IAM must match exact approved qualified functions and their tag resources")
    temporal = configurations.get("Temporal")
    expected_secrets = set()
    if temporal is not None:
        for profile in temporal.profiles:
            if profile.region != region:
                raise ValueError("Approved Temporal credentials belong to a different Region")
            for reference in (profile.server_ca, profile.client_certificate,
                              profile.client_private_key, profile.authorization_token):
                if reference is None:
                    continue
                if not reference.secret_arn.startswith(f"arn:aws:secretsmanager:{region}:{account}:secret:"):
                    raise ValueError("Approved Temporal credentials belong to a different account")
                expected_secrets.add(reference.secret_arn)
    secrets = {value for value in values.get("TemporalCredentialArns", "").split(",") if value}
    if secrets != expected_secrets:
        raise ValueError("Temporal credential IAM must match exact approved profile secrets")
    return onboarding


def synthesize_native_platform_permissions(template, configuration, *, account, region):
    """Derive exact native IAM from the independently pinned closed authority.

    The resulting template is part of the reviewed change set and its receipt.
    No browser or unvalidated consumer configuration supplies policy JSON.
    """
    if configuration is None:
        return
    statements = []
    for binding in configuration.consumer_projection_bindings:
        if not binding.table_arn.startswith(f"arn:aws:dynamodb:{region}:{account}:table/"):
            raise ValueError("Native consumer feeds must use approved local account tables")
        statements.append({
            "Effect": "Allow", "Action": ["dynamodb:Query"], "Resource": binding.table_arn,
            "Condition": {"ForAllValues:StringEquals": {
                "dynamodb:LeadingKeys": [binding.partition_value],
            }},
        })
    signer_keys = sorted({
        signer.key_arn for adapter in configuration.application_adapters
        for signer in adapter.source.signers
    } | {
        signer.key_arn for adapter in configuration.application_adapters
        for policy in (*getattr(adapter, "coordination_policies", ()),
                       *getattr(adapter, "maintenance_policies", ())) for signer in policy.owner_signers
    })
    if signer_keys:
        if any(not arn.startswith(f"arn:aws:kms:{region}:{account}:key/") for arn in signer_keys):
            raise ValueError("Native source verification requires reviewed local signer keys")
        statements.append({
            "Effect": "Allow", "Action": ["kms:DescribeKey", "kms:Verify"], "Resource": signer_keys,
        })
    worker_statements = []
    planner_statements = []
    for adapter in configuration.application_adapters:
        if (adapter.account_id, adapter.region) != (account, region):
            raise ValueError("Native application effects require their approved target account and Region")
        for permission in adapter.native_permissions:
            for arn in permission.resource_arns:
                parts = arn.split(":", 5)
                if parts[4] != account or (parts[2] != "iam" and parts[3] != region):
                    raise ValueError("Native effects must stay inside their reviewed target account and Region")
            statement = {
                "Effect": "Allow", "Action": list(permission.actions),
                "Resource": list(permission.resource_arns),
            }
            if permission.leading_keys:
                statement["Condition"] = {
                    "ForAllValues:StringEquals": {
                        "dynamodb:LeadingKeys": list(permission.leading_keys),
                    },
                    "Null": {"dynamodb:LeadingKeys": "false"},
                }
            elif permission.leading_key_prefixes:
                statement["Condition"] = {
                    "ForAllValues:StringLike": {
                        "dynamodb:LeadingKeys": [prefix + "*" for prefix in permission.leading_key_prefixes],
                    },
                    "Null": {"dynamodb:LeadingKeys": "false"},
                }
            worker_statements.append(statement)
            # The API plans effects and checks ownership before approval. Share
            # only these exact-resource metadata reads; credentials and effect
            # execution remain worker-only.
            planner_actions = [
                action for action in permission.actions
                if action in {"bedrock-agentcore:GetGateway",
                              "bedrock-agentcore:ListTagsForResource"}
            ]
            if planner_actions:
                planner_statements.append({**statement, "Action": planner_actions})
        # Independently approved owner verification needs these finite metadata
        # reads in the API as well as the worker. Never copy worker credentials
        # or business mutation permissions into the public command process.
        pin_actions = {
            "lambda": "lambda:GetFunctionConfiguration",
            "gateway": "bedrock-agentcore:GetGateway",
            "dynamodb-item": "dynamodb:GetItem",
        }
        verifier = getattr(adapter, "coordination_read_verifier", None)
        if verifier is not None:
            if verifier.function_arn.split(":")[3:5] != [region, account]:
                raise ValueError("Native identity verifier must stay inside its approved account and Region")
            planner_statements.append({
                "Effect": "Allow", "Action": ["lambda:InvokeFunction"],
                "Resource": [verifier.function_arn],
            })
        for policy in (*getattr(adapter, "coordination_policies", ()),
                       *getattr(adapter, "maintenance_policies", ())):
            for pin in policy.read_pins:
                parts = pin.resource_arn.split(":", 5)
                if len(parts) != 6 or (parts[3], parts[4]) != (region, account):
                    raise ValueError("Native owner evidence must stay inside its approved account and Region")
                # DescribeUserPoolClient returns ClientSecret. The API may
                # invoke the fixed digest-only verifier but never receives this
                # credential-bearing IAM permission.
                if pin.kind == "cognito-client":
                    if verifier is None:
                        raise ValueError("Native identity verification requires an exact qualified verifier")
                    continue
                statement = {
                    "Effect": "Allow", "Action": [pin_actions[pin.kind]],
                    "Resource": [pin.resource_arn],
                }
                if pin.kind == "dynamodb-item":
                    statement["Condition"] = {
                        "ForAllValues:StringEquals": {
                            "dynamodb:LeadingKeys": [pin.item_key[pin.partition_key_name]],
                        },
                        "Null": {"dynamodb:LeadingKeys": "false"},
                    }
                planner_statements.append(statement)
    # Stable deduplication preserves exact table-to-partition pairing. Joining
    # all tables and keys in one statement would grant their cross product.
    def unique(values):
        return [json.loads(value) for value in sorted({canonical(value).decode() for value in values})]

    selected_roles = (
        ("ConsoleApiRole", statements + planner_statements),
        ("ConsoleWorkerRole", statements + worker_statements),
    )

    def has_authority_policy(policy):
        if not isinstance(policy, dict):
            raise ValueError("Native application IAM requires valid inline policy declarations")
        if "Fn::If" in policy:
            branches = policy["Fn::If"]
            if (len(policy) != 1 or not isinstance(branches, list) or len(branches) != 3
                    or not isinstance(branches[0], str) or not branches[0]):
                raise ValueError("Native application IAM requires a valid conditional inline policy")
            # Inspect both branches, including inactive ones, before mutating
            # either role. Keep the original CloudFormation condition intact.
            selected = [has_authority_policy(branch) for branch in branches[1:]]
            return any(selected)
        if policy == {"Ref": "AWS::NoValue"}:
            return False
        if (not isinstance(policy.get("PolicyName"), str)
                or not isinstance(policy.get("PolicyDocument"), dict)):
            raise ValueError("Native application IAM requires a named inline policy document")
        return policy["PolicyName"] == "ApprovedNativeApplicationPorts"

    for role, _values in selected_roles:
        policies = template["Resources"][role]["Properties"]["Policies"]
        if not isinstance(policies, list):
            raise ValueError("Native application IAM requires an inline policy list")
        existing = [has_authority_policy(policy) for policy in policies]
        if any(existing):
            raise ValueError("Native application IAM synthesis cannot overwrite existing authority")
    for role, values in selected_roles:
        policies = template["Resources"][role]["Properties"]["Policies"]
        selected = unique(values)
        if selected:
            policies.append({
                "PolicyName": "ApprovedNativeApplicationPorts",
                "PolicyDocument": {"Version": "2012-10-17", "Statement": selected},
            })


def lambda_configuration_sizes(template, values, resources, *, account, region, stack):
    """Resolve the declared function configuration and enforce native byte bounds."""
    from botocore.serialize import create_serializer
    from botocore.session import Session

    service = Session().get_service_model("lambda")
    operation = service.operation_model("UpdateFunctionConfiguration")
    serializer = create_serializer(service.metadata["protocol"])
    no_value = object()
    refs = {
        **values, **resources, "AWS::AccountId": account, "AWS::Region": region,
        "AWS::StackName": stack, "AWS::Partition": "aws", "AWS::URLSuffix": "amazonaws.com",
        "AWS::NoValue": no_value,
    }
    conditions = {}

    def condition(name):
        if name not in conditions:
            conditions[name] = bool(resolve(template["Conditions"][name]))
        return conditions[name]

    def resolve(value):
        if isinstance(value, list):
            return [resolved for item in value if (resolved := resolve(item)) is not no_value]
        if not isinstance(value, dict):
            return value
        if set(value) == {"Ref"}:
            name = value["Ref"]
            if name not in refs:
                raise ValueError(f"Configuration size validation lacks resource binding: {name}")
            result = refs[name]
            if name in template["Parameters"] and template["Parameters"][name]["Type"] == "CommaDelimitedList" and isinstance(result, str):
                return result.split(",")
            return result
        if set(value) == {"Fn::GetAtt"}:
            key = ".".join(value["Fn::GetAtt"])
            if key not in refs:
                raise ValueError(f"Configuration size validation lacks resource binding: {key}")
            return refs[key]
        if set(value) == {"Condition"}:
            return condition(value["Condition"])
        if set(value) == {"Fn::If"}:
            name, accepted, rejected = value["Fn::If"]
            return resolve(accepted if condition(name) else rejected)
        if set(value) == {"Fn::Equals"}:
            left, right = value["Fn::Equals"]
            return resolve(left) == resolve(right)
        if set(value) == {"Fn::And"}:
            return all(resolve(item) for item in value["Fn::And"])
        if set(value) == {"Fn::Or"}:
            return any(resolve(item) for item in value["Fn::Or"])
        if set(value) == {"Fn::Not"}:
            return not resolve(value["Fn::Not"][0])
        if set(value) == {"Fn::Join"}:
            separator, items = value["Fn::Join"]
            return separator.join(str(item) for item in resolve(items))
        if set(value) == {"Fn::Sub"}:
            text = value["Fn::Sub"]
            if not isinstance(text, str):
                raise ValueError("Configuration size validation requires declared string substitutions")
            return re.sub(r"\$\{([^}]+)\}", lambda match: str(resolve({"Ref": match[1]})), text)
        return {key: resolved for key, item in value.items() if (resolved := resolve(item)) is not no_value}

    sizes = {}
    for name in ("ConsoleApiFunction", "ConsoleWorkerFunction"):
        properties = template["Resources"][name]["Properties"]
        variables = resolve(properties["Environment"]["Variables"])
        if not all(isinstance(value, str) for value in variables.values()):
            raise ValueError("Resolved Lambda environment values must be strings")
        environment_bytes = sum(len(key.encode()) + len(value.encode()) for key, value in variables.items())
        environment_json_bytes = len(canonical(variables))
        payload = {key: resolve(properties[key]) for key in (
            "FunctionName", "Runtime", "Handler", "Role", "MemorySize", "Timeout", "Architectures",
        ) if key in properties}
        payload["Environment"] = {"Variables": variables}
        payload["RevisionId"] = "x" * 36
        for key in ("Layers", "Description", "KmsKeyArn", "TracingConfig", "EphemeralStorage", "LoggingConfig"):
            if key in properties and (value := resolve(properties[key])) is not no_value:
                payload[key] = value
        if "DeadLetterQueue" in properties:
            payload["DeadLetterConfig"] = {"TargetArn": resolve(properties["DeadLetterQueue"]["TargetArn"])}
        # Native SDK serialization includes JSON spacing; measuring only our
        # canonical digest format would undercount a near-limit request.
        native_payload = {key: value for key, value in payload.items() if key in operation.input_shape.members}
        native_bytes = len(serializer.serialize_to_request(native_payload, operation)["body"])
        request_bytes = max(native_bytes, len(json.dumps(payload, sort_keys=True).encode()))
        if max(environment_bytes, environment_json_bytes) > 4096 or request_bytes >= 5120:
            raise ValueError(f"{name} exceeds the bounded Lambda environment or configuration request size")
        sizes[name] = {
            "environment_bytes": environment_bytes, "environment_json_bytes": environment_json_bytes,
            "update_configuration_bytes": request_bytes, "native_sdk_request_bytes": native_bytes,
        }
    return sizes


def published_release_configuration(manifest, bundle, *, account, region, environment=None):
    """Resolve exact committed release proof before any hosting configuration writes, under the release trust anchor
    of ``environment`` (default: the one the bundle was built for; a stand-alone stack such as eaip-console-shared
    has no --environment)."""
    from aigp_delivery.cd.codeartifact import PackageRepositoryBinding

    public_key = bundle / 'release-public-key'
    if not public_key.is_file() or sha(public_key) != manifest.get('release_public_key_sha256'):
        raise ValueError('Hosting bundle does not bind the reviewed SDK public key')
    # Use the same Console-owned crypto and binding validation as bundle building.
    # This fixed sibling is repository code, never an adopter-controlled import.
    from apps.console.infra.tools import build_bundle as verifier
    environment = environment or manifest.get('release_environment')
    if not environment:
        raise ValueError('Hosting bundle names no release_environment; rebuild it with build_bundle.py --environment')
    anchor = verifier.release_anchor(environment)
    if verifier.sdk_release_source(ROOT, environment) == 'signed-candidate':
        version, wheels, signed, envelope = verifier.verified_signed_candidate(ROOT, bundle, public_key, anchor=anchor)
        if manifest.get('sdk_version') != version or manifest.get('sdk_assets') != wheels:
            raise ValueError('Hosting SDK version or packages differ from the signed candidate')
        return {
            'version': version,
            'distributions': sorted(verifier.SDK_DISTRIBUTIONS),
            'source_revision': signed['evidence']['source_provenance']['revision'],
            'registry': 'signed-candidate',
            'signature_ref': f'public-key-spki-sha256:{anchor}',
            'evidence_refs': [f'signed-candidate-manifest-sha256:{envelope["payload_sha256"]}'],
        }
    receipt, attestation, wheels = verifier.verified_release(ROOT, public_key, anchor=anchor)
    if manifest.get('sdk_version') != receipt.release_version or manifest.get('sdk_assets') != wheels:
        raise ValueError('Hosting SDK version or packages differ from the signed published release')
    repository = PackageRepositoryBinding.load(ROOT / 'build/release/codeartifact-outputs.json')
    if (repository.account_id, repository.region) != (account, region):
        raise ValueError('Published SDK repository differs from the hosting account or Region')
    return {
        'version': receipt.release_version,
        'distributions': sorted(package.name for package in receipt.packages),
        'source_revision': receipt.supply_chain.source_revision,
        'registry': f'codeartifact:{repository.domain_name}/{repository.release_repository_name}@{repository.region}',
        'signature_ref': f'public-key-spki-sha256:{attestation.public_key_spki_sha256}',
        'evidence_refs': [f'release-receipt:{receipt.release_version}',
                          f'published-consumer-attestation:{receipt.release_version}'],
    }


def principal_of(arn):
    """The IAM principal an ARN names: an assumed-role session's role, without a role path; anything else as is."""
    session = re.fullmatch(r"arn:(aws[a-z-]*):sts::(\d{12}):assumed-role/([^/]+)/.+", arn)
    if session:
        return f"arn:{session[1]}:iam::{session[2]}:role/{session[3]}"
    return re.sub(r":role/(?:.+/)?([^/]+)$", r":role/\1", arn)


def owner_command(config, environment, name, inputs_path=None):
    """The one command the owner runs for an owner step, with their own credentials (T4.1)."""
    step = config["stack_steps"][name]
    inputs = f" --inputs {inputs_path or '<the stack-inputs file>'}" if step.get("inputs") else ""
    return (f"AWS_PROFILE=<owner profile> uv run --no-sync python apps/console/infra/tools/host.py stack-step --owner "
            f"--environment {environment} --account {config['account']} "
            f"--region {config['region']} --stack {config['stacks']['console']} --step {name}{inputs}")


ROUND_WORKER = threading.local()  # a round worker thread's gate and output buffers


class Hosting:
    """The Console hosting operations for one account, Region, stack and bundle (plan, deploy, configure, web)."""
    def __init__(self, account: str, region: str, stack: str, bundle: Path):
        self.session = boto3.Session(region_name=region)
        self.account, self.region, self.stack, self.bundle = account, region, stack, bundle
        self.identity = self.session.client('sts').get_caller_identity()
        if self.identity['Account'] != account:
            raise ValueError('Authenticated AWS account differs from the declared hosting account')
        self.cfn = self.session.client('cloudformation')
        self.s3 = self.session.client('s3')

    def approve_command(self, step, digest):
        """The exact host.py approve command that approves ``digest`` for ``step`` in this run's approvals file."""
        path = getattr(self, "approvals_path", None) or approvals_file(environment_config(self.environment))
        shown = path.relative_to(ROOT) if path.is_absolute() and path.is_relative_to(ROOT) else path
        return (f"uv run --no-sync python apps/console/infra/tools/host.py approve --environment {self.environment} "
                f"--account {self.account} --region {self.region} --stack {self.stack} --step {step} "
                f"--digest {digest} --approvals {shown}")

    def stack_state(self, name):
        """Return a stack description, or None when the stack does not exist."""
        try:
            stack = self.cfn.describe_stacks(StackName=name)['Stacks'][0]
        except ClientError as error:
            if error.response['Error']['Code'] == 'ValidationError' and 'does not exist' in error.response['Error']['Message']:
                return None
            raise
        # An un-executed CREATE change set's REVIEW_IN_PROGRESS placeholder is a new stack, not a deployed one.
        return None if stack['StackStatus'] == 'REVIEW_IN_PROGRESS' else stack

    def outputs(self):
        """Return the Console stack outputs, with the group scope mappings from the authorization artifact."""
        outputs = {item['OutputKey']: item['OutputValue'] for item in self.stack_state(self.stack)['Outputs']}
        references = tuple(outputs.get("Console" + name) for name in AUTHORIZATION_PARAMETERS)
        if any(references):
            from aigp_console_api.authorization_configuration import load_authorization_artifact
            configuration = load_authorization_artifact(
                self.s3, *references, trusted_bucket=outputs.get("ConsoleManifestBucketName"),
            )
            # Local administrator compatibility projection; native CF outputs
            # carry only the exact references, never an unbounded mapping.
            outputs["ConsoleGroupScopeMappingsJson"] = canonical(configuration["group_scopes"]).decode()
        return outputs

    def authorization_parameters(self, template, stack, parameters, identity, *, publish=True):
        """Preserve effective grants in one exact private, immutable artifact."""
        from aigp.shared.config.canonical import parse_finite_json
        from aigp_console_api.authorization_configuration import (
            MAX_BYTES,
            load_authorization_artifact,
            validate_authorization_config,
        )

        values = effective_parameter_values(template, stack, parameters)
        outputs = {item["OutputKey"]: item["OutputValue"] for item in (stack or {}).get("Outputs", [])}
        bucket = outputs.get("ConsoleManifestBucketName")
        if not bucket:
            # Fresh-stack bootstrap retains the direct, bounded compatibility
            # path until its private versioned manifest bucket exists.
            return parameters, None
        prior = tuple(values[name] for name in AUTHORIZATION_PARAMETERS)
        if any(prior) and not all(prior):
            raise ValueError("Existing authorization artifact references are incomplete")
        previous = load_authorization_artifact(
            self.s3, *prior, trusted_bucket=bucket,
        ) if all(prior) else None
        role_text = values["RoleActionMappingsJson"]
        built_in = values["CreateCognito"] == "true" and values["UseExternalIdentity"] == "false"
        role_actions = previous["role_actions"] if previous and "RoleActionMappingsJson" not in identity else parse_finite_json(role_text.encode())
        group_scopes = previous["group_scopes"] if previous and "GroupScopeMappingsJson" not in identity else parse_finite_json(values["GroupScopeMappingsJson"].encode())
        payload = validate_authorization_config({
            "schema_version": "aigp.console.authorization.v1",
            "role_actions": role_actions, "group_scopes": group_scopes,
        })
        if built_in and previous is None and not payload["group_scopes"]:
            # Existing built-in pools use administrator-issued signed scope
            # claims. Introducing an empty compact map would instead deny all;
            # preserve that legacy posture until explicit grants are approved.
            return parameters, None
        content = canonical(payload)
        if len(content) > MAX_BYTES:
            raise ValueError("Authorization mappings exceed the bounded artifact size")
        digest = hashlib.sha256(content).hexdigest()
        key = f"authorization-config/{digest}.json"
        if previous == payload and prior[1] == key and prior[3] == digest:
            version = prior[2]
        elif not publish:
            # Native S3 version IDs are not available before publishing.
            # Reserve the entire supported reference bound during preflight.
            version = "x" * 1024
        else:
            path = self.bundle / 'authorization-config.json'
            path.write_bytes(content)
            version = self.upload(bucket, key, path, 'application/json')
            # Conditional creation plus exact read-back closes the collision
            # path without relying on a later head of the latest S3 version.
            load_authorization_artifact(self.s3, bucket, key, version, digest, trusted_bucket=bucket)
        refs = dict(zip(AUTHORIZATION_PARAMETERS, (bucket, key, version, digest), strict=True))
        compact = [item for item in parameters if item["ParameterKey"] not in {
            *AUTHORIZATION_PARAMETERS, "RoleActionMappingsJson", "GroupScopeMappingsJson",
        }]
        compact.extend({"ParameterKey": name, "ParameterValue": value} for name, value in refs.items())
        compact.extend({"ParameterKey": name, "ParameterValue": "{}"} for name in ("RoleActionMappingsJson", "GroupScopeMappingsJson"))
        return compact, {"bucket": bucket, "key": key, "version": version, "sha256": digest}

    def configuration_resource_bindings(self, stack):
        """Use current physical resources and bounded names for pending resources."""
        outputs = {item["OutputKey"]: item["OutputValue"] for item in (stack or {}).get("Outputs", [])}
        prefix = f"arn:aws:kms:{self.region}:{self.account}:key/"
        resources = {
            "ConsoleStateTable": outputs.get("ConsoleStateTableName", f"{self.stack}-state-" + "x" * 12),
            "ConsoleManifestBucket": outputs.get("ConsoleManifestBucketName", "x" * 63),
            "ConsoleEventBus": outputs.get("ConsoleEventBusName", f"{self.stack}-events-" + "x" * 12),
            "ConsoleOnboardingCursorSecret": f"arn:aws:secretsmanager:{self.region}:{self.account}:secret:{self.stack}-ConsoleOnboardingCursorSecret-" + "x" * 19,
            "ConsoleUserPool": outputs.get("ConsoleUserPoolId", f"{self.region}_" + "x" * 9),
            "ConsoleUserPoolClient": outputs.get("ConsoleClientId", "x" * 26),
            "ConsoleApiRole.Arn": f"arn:aws:iam::{self.account}:role/" + "x" * 64,
            "ConsoleWorkerRole.Arn": f"arn:aws:iam::{self.account}:role/" + "x" * 64,
            "ConsoleReferenceRole.Arn": outputs.get("ConsoleReferenceRoleArn", f"arn:aws:iam::{self.account}:role/" + "x" * 64),
            "ConsoleApprovalKey.Arn": prefix + "x" * 36,
            "ConsoleCandidateKey.Arn": prefix + "x" * 36,
            "ConsoleDeadLetterQueue.Arn": f"arn:aws:sqs:{self.region}:{self.account}:{self.stack}-dead-letter-" + "x" * 12,
            "ControlBundleBucket": outputs.get("ControlBundleBucketName", "x" * 63),
            "NativeBundleBucket": outputs.get("NativeBundleBucketName", "x" * 63),
            # AppConfig IDs are seven characters.
            **{name: "x" * 7 for name in ("ControlBundlePointerApplication", "ControlBundlePointerEnvironment",
                                          "ControlBundlePointerProfile", "ControlBundlePointerStrategy")},
        }
        if stack and callable(getattr(getattr(self, "cfn", None), "list_stack_resources", None)):
            request = {"StackName": self.stack}
            count = 0
            seen_tokens = set()
            while True:
                page = self.cfn.list_stack_resources(**request)
                for record in page.get("StackResourceSummaries", []):
                    count += 1
                    if count > 1000:
                        raise ValueError("Stack resource inventory exceeds configuration size validation bounds")
                    name, physical = record["LogicalResourceId"], record.get("PhysicalResourceId")
                    if not physical:
                        continue
                    resources[name] = physical
                    kind = record["ResourceType"]
                    if kind == "AWS::IAM::Role":
                        resources[name + ".Arn"] = f"arn:aws:iam::{self.account}:role/{physical}"
                    elif kind == "AWS::KMS::Key":
                        resources[name + ".Arn"] = physical if physical.startswith("arn:") else prefix + physical
                    elif kind == "AWS::SQS::Queue":
                        resources[name + ".Arn"] = f"arn:aws:sqs:{self.region}:{self.account}:" + physical.rsplit("/", 1)[-1]
                token = page.get("NextToken")
                if not token:
                    break
                if token in seen_tokens:
                    raise ValueError("Stack resource pagination failed to advance")
                seen_tokens.add(token)
                request["NextToken"] = token
        return resources

    def check_bundle(self):
        """Return the bundle manifest; refuse a missing bundle or one built from another or dirty commit."""
        if not (self.bundle / 'bundle.json').is_file():
            raise StaleBundle(f'No bundle at {self.bundle / "bundle.json"}')
        manifest = json.loads((self.bundle / 'bundle.json').read_text())
        revision = subprocess.check_output(['git', 'rev-parse', 'HEAD'], cwd=ROOT, text=True).strip()
        dirty = subprocess.check_output(['git', 'status', '--porcelain'], cwd=ROOT, text=True).strip()
        verifier = sibling_tool('build_bundle')
        if verifier.sdk_release_source(ROOT, self.environment) == 'signed-candidate':
            try:  # fail closed: a fresh bundle can still carry a candidate cut before later SDK merges
                verifier.require_fresh_sdk_candidate(self.bundle / verifier.SIGNED_MANIFEST, root=ROOT)
            except verifier.StaleSdkCandidate as stale:
                raise StaleBundle(str(stale)) from None
        # T1.2: stale only when a component's sources changed; a docs or config commit leaves the bundle as built.
        stale = {} if dirty else verifier.stale_components(manifest, root=ROOT)
        if dirty or stale:
            raise StaleBundle(f"Bundle built from {manifest['source_revision'][:12]} is stale at {revision[:12]}"
                              + (': the checkout has changes' if dirty else '')
                              + ''.join(f"; {name}: {why}" for name, why in stale.items()))
        if sha(self.bundle / 'console-lambda.zip') != manifest['lambda_sha256']:
            raise ValueError('Lambda bundle changed after preparation')
        if set(manifest.get('artifacts', {})) != set(code_artifacts()[1:]):
            raise StaleBundle('The bundle has no per-component Lambda artifacts (DR24 A6); rebuild it')
        for name, item in manifest['artifacts'].items():
            if sha(self.bundle / item['file']) != item['sha256']:
                raise ValueError(f'Lambda artifact {name} changed after preparation')
        if set(manifest.get('templates', {})) != set(sibling_tool("build_bundle").TEMPLATE_ARTIFACTS):
            raise StaleBundle('The bundle has no rendered flow templates (T8.13); rebuild it')
        for name, item in manifest['templates'].items():
            if sha(self.bundle / item['file']) != item['sha256']:
                raise ValueError(f'Template artifact {name} changed after preparation')
        observed = {str(path.relative_to(self.bundle / 'web')): sha(path) for path in (self.bundle / 'web').rglob('*') if path.is_file()}
        if observed != manifest['web_assets']:
            raise ValueError('Web assets changed after preparation')
        return manifest

    def verify_uploaded_artifact(self, response, *, expected, size, kms_key_arn):
        """Verify one bounded, exact-version S3 response before using its bytes."""
        version = response.get("VersionId")
        body = response.get("Body")
        try:
            if not isinstance(version, str) or not 0 < len(version) <= 1024 or version == "null":
                raise ValueError("Hosting artifact requires an immutable S3 version")
            if (type(response.get("ContentLength")) is not int
                    or response["ContentLength"] != size or not 0 < size <= S3_TEMPLATE_BYTES):
                raise ValueError("Hosting artifact readback size differs")
            if ((response.get("ServerSideEncryption"), response.get("SSEKMSKeyId"))
                    != (("AES256", None) if kms_key_arn == SSE_S3 else ("aws:kms", kms_key_arn))):
                raise ValueError("Hosting artifact must use the exact owned encryption key")
            if response.get("ChecksumSHA256") != base64.b64encode(bytes.fromhex(expected)).decode():
                raise ValueError("Hosting artifact readback checksum differs")
            if body is None or not callable(getattr(body, "read", None)):
                raise ValueError("Hosting artifact readback body is unavailable")
            content = body.read(size + 1)
            if (not isinstance(content, bytes) or len(content) != size
                    or hashlib.sha256(content).hexdigest() != expected):
                raise ValueError("Hosting artifact readback bytes differ")
            return version
        finally:
            if body is not None and callable(getattr(body, "close", None)):
                body.close()

    def upload(self, bucket, key, path, content_type=None, *, verify_encryption_key=None):
        """Upload a file to S3 and read it back to verify its digest (and, when asked, its KMS key)."""
        content = path.read_bytes()
        expected = hashlib.sha256(content).hexdigest()
        strict = verify_encryption_key is not None
        if strict and not 0 < len(content) <= S3_TEMPLATE_BYTES:
            raise ValueError("Hosting template exceeds the bounded S3 byte limit")
        fenced = {"ExpectedBucketOwner": self.account} if strict else {}
        try:
            uploaded = self.s3.put_object(Bucket=bucket, Key=key, Body=content, IfNoneMatch='*',
                ContentType=content_type or mimetypes.guess_type(path.name)[0] or 'application/octet-stream',
                ChecksumSHA256=base64.b64encode(bytes.fromhex(expected)).decode(), **fenced,
                **({} if not strict else {"ServerSideEncryption": "AES256"} if verify_encryption_key == SSE_S3
                   else {"ServerSideEncryption": "aws:kms", "SSEKMSKeyId": verify_encryption_key}))
            version = uploaded.get('VersionId')
        except ClientError as error:
            if error.response['Error']['Code'] not in {'PreconditionFailed', 'ConditionalRequestConflict'}:
                raise
            if not strict:
                existing = self.s3.get_object(Bucket=bucket, Key=key)['Body'].read()
                if hashlib.sha256(existing).hexdigest() != expected:
                    raise ValueError('An immutable hosting artifact was overwritten') from error
                return self.s3.head_object(Bucket=bucket, Key=key)['VersionId']
            selected = self.s3.get_object(Bucket=bucket, Key=key, **fenced)
            version = selected.get("VersionId")
            if callable(getattr(selected.get("Body"), "close", None)):
                selected["Body"].close()
        if not strict:
            return version
        if not isinstance(version, str) or not 0 < len(version) <= 1024 or version == "null":
            raise ValueError("Hosting artifact requires an immutable S3 version")
        exact = self.s3.get_object(Bucket=bucket, Key=key, VersionId=version, ChecksumMode="ENABLED", **fenced)
        if exact.get("VersionId") != version:
            if callable(getattr(exact.get("Body"), "close", None)):
                exact["Body"].close()
            raise ValueError("Hosting artifact readback version differs")
        return self.verify_uploaded_artifact(exact, expected=expected, size=len(content), kms_key_arn=verify_encryption_key)

    def bootstrap_template_binding(self):
        """First create only: the bootstrap artifacts bucket, bound to its declared SSE-S3 and versioning."""
        name = self.stack + "-artifacts"
        stack = self.stack_state(name)
        bucket = next((item["OutputValue"] for item in (stack or {}).get("Outputs", [])
                       if item["OutputKey"] == "ArtifactBucket"), None)
        if (not stack or stack.get("StackStatus") not in {"CREATE_COMPLETE", "UPDATE_COMPLETE"}
                or not isinstance(bucket, str) or not re.fullmatch(r"[a-z0-9][a-z0-9.-]{1,61}[a-z0-9]", bucket)
                or self.cfn.describe_stack_resource(StackName=name, LogicalResourceId="Artifacts")[
                    "StackResourceDetail"].get("PhysicalResourceId") != bucket):
            raise ValueError("Large first-create hosting templates require the reconciled bootstrap artifacts bucket")
        if self.s3.get_bucket_versioning(Bucket=bucket, ExpectedBucketOwner=self.account).get("Status") != "Enabled":
            raise ValueError("Large first-create hosting templates require a versioned bootstrap artifacts bucket")
        rules = self.s3.get_bucket_encryption(Bucket=bucket, ExpectedBucketOwner=self.account)[
            "ServerSideEncryptionConfiguration"]["Rules"]
        if [rule.get("ApplyServerSideEncryptionByDefault") for rule in rules] != [{"SSEAlgorithm": "AES256"}]:
            raise ValueError("Large first-create hosting templates require the bootstrap bucket's SSE-S3 encryption")
        return bucket, SSE_S3

    def template_artifact_binding(self, stack=None):
        """Return the owned manifest bucket and KMS key a large template is uploaded to."""
        owner = stack if stack and stack.get("StackName") == self.stack else self.stack_state(self.stack)
        if owner is None:
            return self.bootstrap_template_binding()
        if (not owner or owner.get("StackName") != self.stack
                or owner.get("StackStatus") not in {"CREATE_COMPLETE", "UPDATE_COMPLETE", "UPDATE_ROLLBACK_COMPLETE",
                                                    *({"UPDATE_FAILED"} if getattr(self, "disable_rollback", False)
                                                      else ())}):
            raise ValueError("Large hosting templates require a reconciled owned Console stack")
        outputs = {item["OutputKey"]: item["OutputValue"] for item in (owner or {}).get("Outputs", [])}
        bucket = outputs.get("ConsoleManifestBucketName")
        resources = self.configuration_resource_bindings(owner)
        key = resources.get("ConsoleKey.Arn")
        if (not isinstance(bucket, str) or not re.fullmatch(r"[a-z0-9][a-z0-9.-]{1,61}[a-z0-9]", bucket)
                or resources.get("ConsoleManifestBucket") != bucket
                or not isinstance(key, str)
                or not re.fullmatch(rf"arn:aws(?:-cn|-us-gov)?:kms:{re.escape(self.region)}:{self.account}:key/[a-f0-9-]{{36}}", key)):
            raise ValueError("Large hosting templates require the existing owned manifest bucket and key")
        return bucket, key

    def template_artifact_url(self, bucket, key, version):
        """Return the versioned regional S3 URL of an uploaded template."""
        if not isinstance(version, str) or not 0 < len(version) <= 1024 or version == "null":
            raise ValueError("Hosting template URL requires an immutable S3 version")
        suffix = "amazonaws.com.cn" if self.region.startswith("cn-") else "amazonaws.com"
        # A regional path-style endpoint also handles legal dotted bucket names.
        url = f"https://s3.{self.region}.{suffix}/{bucket}/{key}?versionId={quote(version, safe='')}"
        if len(url) > 5120:
            raise ValueError("Hosting template URL exceeds the native URL limit")
        return url

    def template_transport(self, template, stack=None):
        """Upload a large template or keep it inline; return how CloudFormation receives it."""
        content = canonical(template)
        digest = hashlib.sha256(content).hexdigest()
        if not 0 < len(content) <= S3_TEMPLATE_BYTES:
            raise ValueError("Hosting template exceeds the bounded S3 byte limit")
        transport = {"sha256": digest, "bytes": len(content)}
        if len(content) <= INLINE_TEMPLATE_BYTES:
            return {"TemplateBody": content.decode("utf-8")}, {**transport, "method": "TemplateBody"}
        bucket, encryption_key = self.template_artifact_binding(stack)
        key = f"hosting-templates/{digest}.json"
        path = self.bundle / "hosting-templates" / f"{digest}.json"
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(content)
        version = self.upload(bucket, key, path, "application/json", verify_encryption_key=encryption_key)
        url = self.template_artifact_url(bucket, key, version)
        return {"TemplateURL": url}, {
            **transport, "method": "TemplateURL", "bucket": bucket, "key": key,
            "version": version, "url": url, **encryption_fields(encryption_key),
            "expected_bucket_owner": self.account, "exact_readback_verified": True,
        }

    def verify_template_transport(self, receipt):
        """Refuse a receipt whose template transport does not match its template digest."""
        transport = receipt.get("template_transport")
        if (not isinstance(transport, dict)
                or not isinstance(receipt.get("template_sha256"), str)
                or not re.fullmatch(r"[a-f0-9]{64}", receipt["template_sha256"])
                or transport.get("sha256") != receipt["template_sha256"]):
            raise ValueError("Hosting receipt does not bind its template transport")
        size = transport.get("bytes")
        if type(size) is not int or not 0 < size <= S3_TEMPLATE_BYTES:
            raise ValueError("Hosting receipt template byte bound differs")
        if transport.get("method") == "TemplateBody":
            if size > INLINE_TEMPLATE_BYTES:
                raise ValueError("Hosting receipt exceeds the native inline byte limit")
            return
        bucket, encryption_key = self.template_artifact_binding()
        key = f"hosting-templates/{receipt['template_sha256']}.json"
        version = transport.get("version")
        if (transport.get("method") != "TemplateURL" or size <= INLINE_TEMPLATE_BYTES
                or transport.get("bucket") != bucket or transport.get("key") != key
                or any(transport.get(name) != value for name, value in encryption_fields(encryption_key).items())
                or transport.get("expected_bucket_owner") != self.account
                or transport.get("exact_readback_verified") is not True
                or transport.get("url") != self.template_artifact_url(bucket, key, version)):
            raise ValueError("Hosting receipt template transport differs from owned authority")
        response = self.s3.get_object(Bucket=bucket, Key=key, VersionId=version,
            ExpectedBucketOwner=self.account, ChecksumMode="ENABLED")
        if response.get("VersionId") != version:
            if callable(getattr(response.get("Body"), "close", None)):
                response["Body"].close()
            raise ValueError("Hosting template execution readback version differs")
        self.verify_uploaded_artifact(response, expected=receipt["template_sha256"], size=size, kms_key_arn=encryption_key)

    def create_plan(self, template, name, parameters=(), role_arn=None, capability=None, allow_replacement=(),
                    allow_retained_removal=(), allow_removal=()):
        """Create and describe a change set for a template; return the plan receipt."""
        from aigp_delivery.deployment.provisioning.cloudformation_review import (
            CloudFormationInput,
            validate_cloudformation_parameters,
        )

        stack = self.stack_state(name)
        # --disable-rollback: a failed create or update stays in place and the next plan fixes it forward (CloudFormation
        # accepts an update of a stack left CREATE_FAILED or UPDATE_FAILED with rollback disabled).
        fix_forward = {'CREATE_FAILED', 'UPDATE_FAILED'} if getattr(self, 'disable_rollback', False) else set()
        if stack and stack['StackStatus'] not in {'CREATE_COMPLETE', 'UPDATE_COMPLETE', 'UPDATE_ROLLBACK_COMPLETE',
                                                  *fix_forward}:
            raise ValueError('Stack requires reconciliation before a new hosting plan')
        definitions = template.get('Parameters', {})
        if any(item['ParameterKey'] not in definitions for item in parameters):
            raise ValueError('Hosting input is not declared in the template')
        resolved = effective_parameter_values(template, stack, parameters)
        validate_cloudformation_parameters(definitions, tuple(
            CloudFormationInput(key=key, value=str(resolved[key])) for key in definitions
        ))
        capability = capability or ("console" if name == self.stack else "artifacts" if name.endswith("-artifacts") else "console-reference")
        if getattr(self, 'preflights', None) is not None:
            # `up`: deploy readiness layer 2 (parameter groups, requirements coverage) before any change set.
            self.up_preflight(name, capability, template, parameters, role_arn)
        saved = self.bundle / 'up-plans' / f'{name}.json'
        if getattr(self, 'approvals', None) is not None and saved.is_file():
            # T1.5: the approved re-run executes the change set the owner reviewed; it never plans again.
            reviewed = json.loads(saved.read_text())
            if (self.approvals.get(sibling_tool('live_state').approval_key(name)) == change_set_digest(reviewed)
                    and reviewed['template_sha256'] == hashlib.sha256(canonical(template)).hexdigest()
                    and reviewed['parameters'] == list(parameters)
                    and datetime.fromisoformat(reviewed['expires_at']) > datetime.now(UTC)):
                changed = (stack or {}).get('LastUpdatedTime') or (stack or {}).get('CreationTime')
                if changed and changed > datetime.fromisoformat(reviewed['created_at']):
                    saved.unlink()
                    raise ValueError(f'STOP: {name} changed at {changed.isoformat()}, after its plan; re-run up '
                                     'without this approval to plan again')
                # Layer 3 once per change set: the approved re-run of the same reviewed change set
                # (same Changes digest) reuses the plan pass's passing live preflight, as stack-step does.
                if (reviewed.get('preflight') or {}).get('passed'):
                    self.preflights[name] = sibling_tool("deploy_preflight").digest(reviewed["preflight"])
                    print(json.dumps({'stack': name, 'preflight': 'reused from the plan pass',
                                      'changes_digest': change_set_digest(reviewed)}), flush=True)
                else:
                    self.up_preflight(name, capability, template, parameters, role_arn, reviewed['effects'])
                return reviewed
        changeset = f'aigp-console-{uuid4()}'
        template_request, transport = self.template_transport(template, stack)
        self.cfn.validate_template(**template_request)
        tags = plan_tags(stack, name, capability, getattr(self, "environment", None))
        named = any(NAMED_IAM.get(body.get('Type')) in (body.get('Properties') or {})
                    for body in (template.get('Resources') or {}).values())  # the bootstrap's named roles (T4.1)
        params = dict(StackName=name, ChangeSetName=changeset, ChangeSetType='UPDATE' if stack else 'CREATE',
                      **template_request, Parameters=list(parameters),
                      Capabilities=['CAPABILITY_NAMED_IAM' if named else 'CAPABILITY_IAM', 'CAPABILITY_AUTO_EXPAND'],
                      ClientToken=changeset, Tags=[{"Key": key, "Value": value} for key, value in sorted(tags.items())])
        if role_arn:
            params['RoleARN'] = role_arn
        journal = self.bundle / 'prepared-operations' / f'{changeset}.json'
        preparation = {
            'change_set_name': changeset, 'client_token': changeset,
            'stack_name': name, 'account': self.account, 'region': self.region,
            'principal_arn': self.identity['Arn'], 'template_transport': transport,
            'request_sha256': hashlib.sha256(canonical(params)).hexdigest(),
            'state': 'create_requested',
        }
        # Record ownership before the provider can accept a request whose
        # response is lost. A journal fault prevents CreateChangeSet entirely.
        save(journal, preparation)
        try:
            prepared = self.cfn.create_change_set(**params)
            self.last_change_set = prepared['Id']  # plan-only deletes it, whatever the checks below raise
        except ClientError as error:
            # Preserve the actual provider code, status and request metadata.
            # An error response alone does not prove that an operation is absent.
            save(journal, {**preparation, 'state': 'create_error',
                           'provider_error_response': error.response})
            raise
        except Exception as error:
            save(journal, {**preparation, 'state': 'create_response_unavailable',
                           'exception_type': type(error).__name__})
            raise
        preparation.update(
            change_set_arn=prepared['Id'], stack_id=prepared['StackId'],
            create_response=prepared, state='preparing',
        )
        save(journal, preparation)
        try:
            waiting(f"waiting for the change set of {name}", lambda: self.cfn.get_waiter('change_set_create_complete').wait(
                ChangeSetName=prepared['Id'], WaiterConfig={'Delay': 3, 'MaxAttempts': 100}))
        except WaiterError:
            failed = self.cfn.describe_change_set(ChangeSetName=prepared['Id'], IncludePropertyValues=True)
            reason = failed.get('StatusReason', '')
            if failed.get('Status') != 'FAILED' or not ("didn't contain changes" in reason
                                                         or 'No updates are to be performed' in reason):
                raise
            # A re-run over an already applied stack: an empty plan that execute_plan skips.
            save(journal, {**preparation, 'preview_response': failed, 'state': 'no_changes'})
            return {'change_set_arn': prepared['Id'], 'stack_id': prepared['StackId'], 'stack_name': name,
                    'account': self.account, 'region': self.region, 'principal_arn': self.identity['Arn'],
                    'effects': [], 'effects_sha256': hashlib.sha256(canonical([])).hexdigest(), 'no_changes': True,
                    'template_sha256': hashlib.sha256(canonical(template)).hexdigest(), 'template_transport': transport,
                    'parameters': list(parameters), 'created_at': datetime.now(UTC).isoformat(),
                    'expires_at': (datetime.now(UTC) + timedelta(minutes=45)).isoformat()}
        preview = describe_complete_change_set(self.cfn, ChangeSetName=prepared['Id'])
        effects = preview['Changes']
        preparation.update(preview_response=preview, state='preview_observed')
        save(journal, preparation)
        # A replacement passes only for a logical ID the step names (demo.toml allow_replacement); removals never do.
        # S25: a SAM AutoPublishAlias version the next `up` supersedes is removed from the stack but retained.
        # A Retained resource the step names (allow_retained_removal, e.g. a retired Gateway slot) leaves the stack only.
        # allow_removal: a resource the step's own switch drops (the foundation's policy log delivery when off).
        if any((effect['ResourceChange']['Action'] == 'Remove' and not retained_version(effect['ResourceChange'])
                and effect['ResourceChange'].get('LogicalResourceId') not in allow_removal
                and not (effect['ResourceChange'].get('PolicyAction') == 'Retain'
                         and effect['ResourceChange'].get('LogicalResourceId') in allow_retained_removal))
               or (effect['ResourceChange'].get('Replacement', 'False') != 'False'
                   and effect['ResourceChange'].get('LogicalResourceId') not in allow_replacement) for effect in effects):
            raise ValueError('Hosting deployment blocks removals and replacements')
        validation = self.cfn.describe_events(ChangeSetName=prepared['Id'])
        events = validation.get('OperationEvents', [])
        save(journal, {**preparation, 'effects': effects, 'validation': events,
                       'validation_response': validation, 'state': 'prepared'})
        if any(event.get('EventType') == 'VALIDATION_ERROR' and event.get('ValidationFailureMode') == 'FAIL' for event in events):
            raise ValueError('CloudFormation pre-deployment validation failed')
        receipt = {'change_set_arn': prepared['Id'], 'stack_id': prepared['StackId'], 'stack_name': name,
                   'account': self.account, 'region': self.region, 'principal_arn': self.identity['Arn'],
                   'effects': effects, 'effects_sha256': hashlib.sha256(canonical(effects)).hexdigest(),
                   'template_sha256': hashlib.sha256(canonical(template)).hexdigest(), 'template_transport': transport,
                   'parameters': list(parameters),
                   'created_at': datetime.now(UTC).isoformat(), 'expires_at': (datetime.now(UTC) + timedelta(minutes=45)).isoformat()}
        if getattr(self, 'preflights', None) is not None:
            # `up`: layer 3, the read-only live preflight on this change set (the deploying role and the template's
            # Lambda run-time roles), before the owner sees the digest; a failure leaves it un-executed.
            receipt['preflight'] = self.up_preflight(name, capability, template, parameters, role_arn, effects).as_json()
            save(saved, receipt)  # the plan the owner approves; the approved re-run executes it (T1.5)
        return receipt

    def up_preflight(self, name, capability, template, parameters, role_arn, effects=None):
        """Layers 2 (``effects`` None) and 3 of deploy readiness for a stack `up` plans, as stack-step runs them;
        raises PreflightRefused on any failure (fail closed: nothing is executed)."""
        # UsePreviousValue entries carry no value: the stack's current one is what CloudFormation applies.
        values = {key: str(value) for key, value in effective_parameter_values(template, self.stack_state(name),
                                                                                 parameters).items()}
        result = self.deploy_preflight(environment_config(self.environment), {'stack': name, 'capability': capability},
                                       template, values, effects, role_arn=role_arn)
        print(json.dumps({'stack': name, 'preflight': result.as_json()}, indent=2))
        self.preflights[name] = result.digest
        if not result.passed:
            raise sibling_tool("deploy_preflight").PreflightRefused(result)
        return result

    def change_set_available(self, arn: str) -> bool:
        """Whether a saved change set can still execute (False once deleted, e.g. by a rollback-stack)."""
        try:
            return self.cfn.describe_change_set(ChangeSetName=arn).get('ExecutionStatus') == 'AVAILABLE'
        except Exception as error:  # ChangeSetNotFound: gone; anything else is an error, verbatim
            if getattr(error, 'response', {}).get('Error', {}).get('Code') != 'ChangeSetNotFound':
                raise
            return False

    def execute_plan(self, receipt):
        """Execute a planned change set after its approval check and wait for the stack."""
        if receipt.get('no_changes'):
            print(json.dumps({'stack': receipt['stack_name'], 'changes': [], 'executed': False}))
            return
        self.__dict__.pop('wiring_caches', None)  # DR35: no fact read before this execute is reused after it
        if getattr(self, 'approvals', None) is not None:
            # `up` runs every stack through the owner-approved Changes digest, like stack-step (batch 1).
            require_approval(receipt, self.approvals, self.approve_command)
        if (receipt['account'], receipt['region'], receipt['principal_arn']) != (self.account, self.region, self.identity['Arn']):
            raise ValueError('Hosting receipt belongs to another account, region, or executor')
        if datetime.fromisoformat(receipt['expires_at']) <= datetime.now(UTC):
            raise ValueError('Hosting receipt expired')
        self.verify_template_transport(receipt)
        preview = describe_complete_change_set(self.cfn, ChangeSetName=receipt['change_set_arn'])
        if preview['ExecutionStatus'] != 'AVAILABLE' or preview['StackId'] != receipt['stack_id'] or hashlib.sha256(canonical(preview['Changes'])).hexdigest() != receipt['effects_sha256']:
            raise ValueError('Prepared CloudFormation operation changed or is unavailable')
        old = self.stack_state(receipt['stack_name'])
        # --disable-rollback (owner, demo W5): a failed create or update stays failed for a fix-forward update. Not for a
        # change set that replaces a resource: CloudFormation refuses it ("Replacement type updates not supported on
        # stack with disable-rollback", live W5c), so that one runs with rollback on and says so.
        replaces = any((item.get('ResourceChange') or {}).get('Replacement') in ('True', 'Conditional')
                       for item in preview['Changes'])
        disable = getattr(self, 'disable_rollback', False) and not replaces
        if getattr(self, 'disable_rollback', False) and replaces:
            print(json.dumps({'stack': receipt['stack_name'], 'disable_rollback': False,
                              'reason': 'the change set replaces a resource; CloudFormation runs it with rollback on'}))
        self.cfn.execute_change_set(ChangeSetName=receipt['change_set_arn'], **({'DisableRollback': True} if disable else {}))
        waiter = 'stack_create_complete' if old is None else 'stack_update_complete'
        waiting(f"waiting for {receipt['stack_name']} ({waiter})", lambda: self.cfn.get_waiter(waiter).wait(
            StackName=receipt['stack_id'], WaiterConfig={'Delay': 5, 'MaxAttempts': 240}))
        (self.bundle / 'up-plans' / f"{receipt['stack_name']}.json").unlink(missing_ok=True)  # executed: never reused

    def bootstrap(self):
        """Create the private artifact bucket stack once; return its bucket name."""
        name = self.stack + '-artifacts'
        stack = self.stack_state(name)
        if stack:
            return next(item['OutputValue'] for item in stack['Outputs'] if item['OutputKey'] == 'ArtifactBucket')
        template = {'AWSTemplateFormatVersion': '2010-09-09', 'Description': 'Private retained AIGP Console deployment artifact bucket.',
            'Resources': {'Artifacts': {'Type': 'AWS::S3::Bucket', 'DeletionPolicy': 'Retain', 'UpdateReplacePolicy': 'Retain',
                'Properties': {'BucketEncryption': {'ServerSideEncryptionConfiguration': [{'ServerSideEncryptionByDefault': {'SSEAlgorithm': 'AES256'}}]},
                               'PublicAccessBlockConfiguration': {name: True for name in ['BlockPublicAcls', 'BlockPublicPolicy', 'IgnorePublicAcls', 'RestrictPublicBuckets']},
                               'VersioningConfiguration': {'Status': 'Enabled'}}}},
            'Outputs': {'ArtifactBucket': {'Value': {'Ref': 'Artifacts'}}}}
        receipt = self.create_plan(template, name)
        save(self.bundle / 'bootstrap-receipt.json', receipt)
        self.execute_plan(receipt)
        stack = self.stack_state(name)
        return next(item['OutputValue'] for item in stack['Outputs'] if item['OutputKey'] == 'ArtifactBucket')

    def plan(self, callback_origin=None, identity_config=None, assistant_region=None, platform_config=None,
             identity_values=None, boundary_arn=None, platform_values=None, edition_values=None, head_edition=None):
        """Upload the bundle and plan the Console stack change set; save the hosting receipt."""
        manifest = self.check_bundle()
        artifacts = self.stack_state(self.stack + '-artifacts')
        if not artifacts:
            raise ValueError('Run the explicit bootstrap command once before planning the Console stack')
        bucket = next(item['OutputValue'] for item in artifacts['Outputs'] if item['OutputKey'] == 'ArtifactBucket')
        key = f"lambda/{manifest['lambda_sha256']}.zip"
        template = load_planned_template()
        parameters = [{'ParameterKey': name, 'ParameterValue': value} for name, value in {
            'StageName': 'live', 'LambdaArtifactBucket': bucket, 'LambdaArtifactKey': key,
            'LambdaArtifactVersion': 'pending-published-version', 'SourceRevision': manifest.get('backend_source_revision', manifest['source_revision']), 'ReferenceStackName': self.reference_stack(),
            'AigpEnvironment': getattr(self, 'environment', None) or '',
        }.items()]
        stack = self.stack_state(self.stack)
        parameters.append({'ParameterKey': 'CallbackOrigin', 'ParameterValue': select_callback_origin(stack, callback_origin)})
        if boundary_arn:
            parameters.append({'ParameterKey': 'PermissionsBoundaryArn', 'ParameterValue': boundary_arn})
        elif stack and any(item['ParameterKey'] == 'PermissionsBoundaryArn' for item in stack.get('Parameters', [])):
            # Dropping a boundary would be denied by the boundary itself; keep it.
            parameters.append({'ParameterKey': 'PermissionsBoundaryArn', 'UsePreviousValue': True})
        # Environment data (demo.toml [platform]) maps OnboardingFactory and its peers; a file may add, never override.
        platform = dict(platform_values or {})
        if platform_config:
            loaded = json.loads(platform_config.read_text())
            if isinstance(loaded, dict) and set(loaded) & set(platform):
                raise ValueError(f"{sorted(set(loaded) & set(platform))} come from the environment data; remove them from --platform-config")
            platform = {**platform, **loaded} if isinstance(loaded, dict) else loaded
        if platform:
            if not isinstance(platform, dict) or not set(platform).issubset(PLATFORM_PARAMETERS) or any(not isinstance(value, str) for value in platform.values()):
                raise ValueError("Platform configuration can only set declared non-secret adapter and allocation parameters")
            layer = platform.get("AdoptionLayerArn", "")
            if layer and re.fullmatch(
                    rf"arn:aws:lambda:{self.region}:{self.account}:layer:[A-Za-z0-9_-]+:[1-9][0-9]*", layer) is None:
                raise ValueError("Application layer must be an immutable version in the approved account and Region")
            if "OnboardingPoliciesJson" in platform:
                from aigp_console_api.onboarding_contracts import AllocationPolicy
                policies = json.loads(platform["OnboardingPoliciesJson"])
                if not isinstance(policies, list):
                    raise ValueError("Onboarding policies must be a list")
                for policy in policies:
                    AllocationPolicy.model_validate(policy)
            for name in ("OnboardingFactory", "TemporalFactory", "TelemetryFactory"):
                value = platform.get(name, "")
                if value:
                    if not re.fullmatch(r"[A-Za-z_][A-Za-z0-9_.]*:[A-Za-z_][A-Za-z0-9_]*", value):
                        raise ValueError("An approved factory must use module:function syntax")
            for capability in ("Onboarding", "Temporal"):
                references = [platform.get(capability + "Configuration" + field, "")
                              for field in ("Bucket", "Key", "Version", "Sha256")]
                if any(references):
                    if not all(references):
                        raise ValueError("Approved platform configuration references must be complete")
                    configured_bucket, configured_key, configured_version, configured_digest = references
                    owned_bucket = {item["OutputKey"]: item["OutputValue"] for item in (stack or {}).get("Outputs", [])}.get("ConsoleManifestBucketName")
                    if not owned_bucket or configured_bucket != owned_bucket:
                        raise ValueError("Approved platform configuration must use the retained Console manifest bucket")
                    if (not re.fullmatch(r"[a-f0-9]{64}", configured_digest)
                            or configured_key != f"approved-platform/{capability.lower()}/{configured_digest}.json"
                            or configured_version == "null"):
                        raise ValueError("Approved platform configuration must bind immutable content and version")
            if platform.get("TemporalCredentialArns"):
                arns = platform["TemporalCredentialArns"].split(",")
                if len(arns) > 128 or len(set(arns)) != len(arns) or any(
                    not re.fullmatch(rf"arn:aws:secretsmanager:{re.escape(self.region)}:{self.account}:secret:[A-Za-z0-9/_+=.@-]+", arn)
                    for arn in arns
                ):
                    raise ValueError("Temporal credentials must name exact secrets in the declared account and Region")
            if platform.get("RuntimeObservationLambdaArns"):
                arns = platform["RuntimeObservationLambdaArns"].split(",")
                if len(arns) > 128 or len(set(arns)) != len(arns) or any(
                    not re.fullmatch(rf"arn:aws:lambda:{re.escape(self.region)}:{self.account}:function:[A-Za-z0-9_-]+(?::[0-9]+)?", arn)
                    for arn in arns
                ):
                    raise ValueError("Runtime observations must name exact functions or immutable versions in the declared account and Region")
            parameters.extend({"ParameterKey": name, "ParameterValue": value} for name, value in platform.items())
            supplied = set(platform)
        else:
            supplied = set()
        # Explicit platform values win; hardening values replace previous stack values.
        hardening = {name: value for name, value in hardening_parameters(template, edition=head_edition).items()
                     if name not in supplied}
        refuse_protection_downgrade(stack, hardening)
        parameters.extend({"ParameterKey": name, "ParameterValue": value} for name, value in hardening.items())
        supplied |= set(hardening)
        edition = dict(edition_values or {})
        if set(edition) - CONSOLE_EDITION_PARAMETERS:
            raise ValueError(f"Only {sorted(CONSOLE_EDITION_PARAMETERS)} come from the Control bundle's edition")
        parameters.extend({"ParameterKey": name, "ParameterValue": value} for name, value in edition.items())
        if stack:
            parameters.extend({"ParameterKey": item["ParameterKey"], "UsePreviousValue": True}
                              for item in stack.get("Parameters", [])
                              if item["ParameterKey"] in CONSOLE_EDITION_PARAMETERS - set(edition))
        parameters.extend({"ParameterKey": name, "ParameterValue": value}
                          for name, value in agent_model_parameters(template).items())
        parameters.extend({"ParameterKey": name, "ParameterValue": value}
                          for name, value in observer_parameters(template).items())
        if stack:
            parameters.extend({"ParameterKey": item["ParameterKey"], "UsePreviousValue": True}
                              for item in stack.get("Parameters", [])
                              if item["ParameterKey"] in PLATFORM_PARAMETERS - supplied)
        for name, selected in (("AssistantModelRegion", assistant_region),):
            if selected is not None:
                parameters.append({"ParameterKey": name, "ParameterValue": selected})
            elif stack and any(item["ParameterKey"] == name for item in stack.get("Parameters", [])):
                parameters.append({"ParameterKey": name, "UsePreviousValue": True})
        identity = dict(identity_values or {})
        if identity_config:
            identity = json.loads(identity_config.read_text())
        # Gap 18: a built-in pool without an authorization artifact reads its table from the parameter, so fill it
        # from roles.json also on a plan with no environment config (an artifact keeps its approved table).
        planned = {**effective_parameter_values(template, stack, parameters), **(identity if isinstance(identity, dict) else {})}
        if (planned.get("CreateCognito") == "true" and planned.get("UseExternalIdentity") == "false"
                and not any(planned.get(name) for name in AUTHORIZATION_PARAMETERS)
                and isinstance(identity, dict) and "RoleActionMappingsJson" not in identity):
            identity["RoleActionMappingsJson"] = role_table()
        if identity_config or identity:
            if (not isinstance(identity, dict) or not set(identity).issubset(IDENTITY_PARAMETERS)
                    or any(not isinstance(value, str) for value in identity.values())):
                raise ValueError('Identity configuration can only set declared identity parameters')
            effective_identity = effective_parameter_values(template, stack, parameters)
            effective_identity.update(identity)
            if effective_identity.get('UseExternalIdentity') == 'true':
                if not effective_identity.get('JwtIssuer') or not effective_identity.get('JwtAudience'):
                    raise ValueError('External identity requires its exact issuer and audience')
            elif (effective_identity.get('UseExternalIdentity') != 'false'
                  or effective_identity.get('CreateCognito') != 'true'):
                raise ValueError('Owned identity requires the declared Cognito pool to be enabled')
            parameters.extend({'ParameterKey': name, 'ParameterValue': str(value)} for name, value in identity.items())
        # Partial identity/grant updates retain every other selected issuer,
        # client, tenant and directory parameter.
        if stack:
            parameters.extend({'ParameterKey': item['ParameterKey'], 'UsePreviousValue': True}
                              for item in stack['Parameters'] if item['ParameterKey'] in IDENTITY_PARAMETERS - set(identity))
        preflight_parameters, _ = self.authorization_parameters(template, stack, parameters, identity, publish=False)
        resources = self.configuration_resource_bindings(stack)
        lambda_configuration_sizes(
            template, effective_parameter_values(template, stack, preflight_parameters),
            resources, account=self.account, region=self.region, stack=self.stack,
        )
        native_values = effective_parameter_values(template, stack, preflight_parameters)
        manifest_bucket = {item["OutputKey"]: item["OutputValue"]
                           for item in (stack or {}).get("Outputs", [])}.get("ConsoleManifestBucketName")
        native_configuration = validate_native_platform_bindings(native_values, client=getattr(self, "s3", None),
            account=self.account, region=self.region, manifest_bucket=manifest_bucket)
        synthesize_native_platform_permissions(template, native_configuration,
            account=self.account, region=self.region)
        # All grant/schema/identity/native-size checks above are read-only.
        # Exact immutable artifact publication starts only after they pass.
        version = self.upload(bucket, key, self.bundle / 'console-lambda.zip')
        next(item for item in parameters if item["ParameterKey"] == "LambdaArtifactVersion")["ParameterValue"] = version
        # DR24 A6: content-addressed, so an unchanged component keeps its key and S3 version (no stack change).
        components = {name: {'bucket': bucket, 'key': f"lambda/{item['sha256']}.zip", 'version': self.upload(
            bucket, f"lambda/{item['sha256']}.zip", self.bundle / item['file'])}
            for name, item in manifest.get('artifacts', {}).items()}
        # T8.13: the rendered flow templates, content-addressed the same way (a Control flow deploys the pinned version).
        flow_templates = {name: {'bucket': bucket, 'key': f"templates/{item['sha256']}.json", 'version': self.upload(
            bucket, f"templates/{item['sha256']}.json", self.bundle / item['file'], 'application/json')}
            for name, item in manifest.get('templates', {}).items()}
        parameters, authorization_artifact = self.authorization_parameters(template, stack, parameters, identity)
        configuration_sizes = lambda_configuration_sizes(
            template, effective_parameter_values(template, stack, parameters),
            resources, account=self.account, region=self.region, stack=self.stack,
        )
        # Reviewed stateless replacements only (demo.toml [console_hosting] allow_replacement); removals never pass.
        hosting = environment_config(self.environment).get('console_hosting', {}) if getattr(self, 'environment', None) else {}
        types = set(hosting.get('allow_replacement_types', ()))
        allowed = tuple(hosting.get('allow_replacement', ())) + tuple(
            logical for logical, body in (template.get('Resources') or {}).items() if body.get('Type') in types)
        parameters = with_release_digest(template, stack, parameters)
        receipt = self.create_plan(template, self.stack, parameters, **({'allow_replacement': allowed} if allowed else {}))
        receipt['bundle'] = manifest
        receipt['lambda_artifact'] = {'bucket': bucket, 'key': key, 'version': version}
        receipt['component_artifacts'] = components
        receipt['template_artifacts'] = flow_templates
        if authorization_artifact is not None:
            receipt['authorization_artifact'] = authorization_artifact
        receipt['lambda_configuration_sizes'] = configuration_sizes
        final_values = effective_parameter_values(template, stack, parameters)
        receipt["native_platform_parameters"] = {
            name: final_values.get(name, "") for name in PLATFORM_PARAMETERS | {"SecurityDomain"}
        }
        receipt.update(getattr(self, 'register_refresh', {}))  # up: when host.py refreshed the register it read
        save(self.bundle / 'hosting-receipt.json', receipt)
        print(json.dumps({'receipt': str(self.bundle / 'hosting-receipt.json'), 'effects': [effect['ResourceChange'] for effect in receipt['effects']]}, indent=2))

    def deploy(self):
        """Execute the hosting receipt's change set for the checked bundle."""
        manifest = self.check_bundle()
        receipt = json.loads((self.bundle / 'hosting-receipt.json').read_text())
        if getattr(self, 'approvals', None) is not None and not receipt.get('no_changes'):
            # `up` shows the owner the Console Changes digest and STOPs before any deploy-time read;
            # execute_plan checks the same approval again right before ExecuteChangeSet.
            require_approval(receipt, self.approvals, self.approve_command)
        if manifest != receipt['bundle']:
            raise ValueError('Hosting receipt does not bind this bundle')
        asset = receipt['lambda_artifact']
        head = self.s3.head_object(Bucket=asset['bucket'], Key=asset['key'], VersionId=asset['version'], ChecksumMode='ENABLED')
        if head.get('ChecksumSHA256') != base64.b64encode(bytes.fromhex(manifest['lambda_sha256'])).decode():
            raise ValueError('Prepared Lambda asset is missing or changed')
        components = receipt.get('component_artifacts', {})
        if set(components) != set(manifest.get('artifacts', {})):
            raise ValueError('Hosting receipt does not bind every component Lambda artifact')
        for name, item in components.items():
            head = self.s3.head_object(Bucket=item['bucket'], Key=item['key'], VersionId=item['version'],
                                       ChecksumMode='ENABLED')
            if head.get('ChecksumSHA256') != base64.b64encode(bytes.fromhex(manifest['artifacts'][name]['sha256'])).decode():
                raise ValueError(f'Prepared Lambda artifact {name} is missing or changed')
        flow_templates = receipt.get('template_artifacts', {})
        if set(flow_templates) != set(manifest.get('templates', {})):
            raise ValueError('Hosting receipt does not bind every flow template artifact')
        for name, item in flow_templates.items():
            head = self.s3.head_object(Bucket=item['bucket'], Key=item['key'], VersionId=item['version'],
                                       ChecksumMode='ENABLED')
            if head.get('ChecksumSHA256') != base64.b64encode(bytes.fromhex(manifest['templates'][name]['sha256'])).decode():
                raise ValueError(f'Prepared template artifact {name} is missing or changed')
        authorization = receipt.get('authorization_artifact')
        native_platform = receipt.get("native_platform_parameters")
        if self.stack_state(self.stack) is None:
            # First create: the Console manifest bucket does not exist yet, so nothing may reference it.
            # plan() already refused such references (authorization_parameters, approved platform
            # configuration); re-check the receipt, then validate the IAM allowlists with no bucket.
            if authorization is not None or any(
                    (native_platform or {}).get(capability + "Configuration" + field)
                    for capability in ("Onboarding", "Temporal") for field in ("Bucket", "Key", "Version", "Sha256")):
                raise ValueError("A first Console create cannot reference artifacts in its own manifest bucket")
            manifest_bucket = None
        else:
            manifest_bucket = self.outputs()["ConsoleManifestBucketName"]
        if authorization is not None:
            from aigp_console_api.authorization_configuration import load_authorization_artifact
            load_authorization_artifact(
                self.s3, authorization["bucket"], authorization["key"], authorization["version"], authorization["sha256"],
                trusted_bucket=manifest_bucket,
            )
        if native_platform is not None:
            validate_native_platform_bindings(native_platform, client=self.s3,
                account=self.account, region=self.region, manifest_bucket=manifest_bucket)
        self.execute_plan(receipt)
        save(self.bundle / 'outputs.json', self.outputs())
        if getattr(self, 'environment', None):
            # The Console Lambda artifact as deployed: every artifact-coded stack step reads its pin from here.
            live = self.live()
            live.set(f'artifacts.{CONSOLE_ARTIFACT}', {
                'observed_at': live.clock().isoformat(), 'bucket': asset['bucket'], 'key': asset['key'],
                'version_id': asset['version'], 'sha256': manifest['lambda_sha256'],
                'source_revision': manifest['source_revision']})
            # DR24 A6: each component artifact; roll-artifact re-points only the stacks whose digest changed. This
            # only records them: `up` rolls no component stack (#821); the post-deploy verify does not check them.
            for name, item in components.items():
                live.set(f'artifacts.{name}', {
                    'observed_at': live.clock().isoformat(), 'bucket': item['bucket'], 'key': item['key'],
                    'version_id': item['version'], 'sha256': manifest['artifacts'][name]['sha256'],
                    'source_revision': manifest['source_revision']})
            for name, item in flow_templates.items():
                live.set(f'artifacts.{name}', {
                    'observed_at': live.clock().isoformat(), 'bucket': item['bucket'], 'key': item['key'],
                    'version_id': item['version'], 'sha256': manifest['templates'][name]['sha256'],
                    'source_revision': manifest['source_revision']})
            if not receipt.get('no_changes'):
                self.record_stack(live, self.stack, template_sha256=receipt['template_sha256'],
                                  change_set_digest=change_set_digest(receipt))
        print(json.dumps({'console_url': self.outputs()['ConsoleUrl']}))

    def configure(self, first_create=False):
        """After deploy: create the reference stack if missing, write runtime-config and the release record, publish the web."""
        manifest = self.check_bundle()
        release = published_release_configuration(
            manifest, self.bundle, account=self.account, region=self.region,
            environment=getattr(self, 'environment', None),
        )
        outputs = self.outputs()
        stack = self.stack_state(self.stack)
        values = {item['ParameterKey']: item.get('ParameterValue') for item in stack['Parameters']}
        callback = values.get('CallbackOrigin')
        owns_client = values.get('CreateCognito') == 'true' and values.get('UseExternalIdentity') == 'false'
        # The first create cannot know its CloudFront URL. With an external pool the Console stack's
        # CallbackOrigin feeds no client: `up` points the external client at ConsoleUrl right after
        # configure, and the next plan sets CallbackOrigin from ConsoleUrl (select_callback_origin).
        if callback != outputs['ConsoleUrl'] and (owns_client or not first_create):
            raise ValueError('Plan and deploy CallbackOrigin using the CloudFront ConsoleUrl before configuring the UI')
        name = self.reference_stack()
        if not self.stack_state(name):
            from aigp_console_api.providers.aws.reference import reference_template
            template = reference_template(name, 'baseline')
            receipt = self.create_plan(template, name, role_arn=outputs['ConsoleReferenceRoleArn'])
            save(self.bundle / 'reference-bootstrap-receipt.json', receipt)
            self.execute_plan(receipt)
        scope = next((item['ParameterValue'] for item in stack['Parameters'] if item['ParameterKey'] == 'RequiredOAuthScope'),
                     'aigp/console')
        config = runtime_config(outputs, scope, release['version'])
        save(self.bundle / 'runtime-config.json', config)
        self.session.resource('dynamodb').Table(outputs['ConsoleStateTableName']).put_item(Item={
            'pk': 'worker-documents', 'sk': 'published-release',
            'document': json.dumps({'document_ref': 'published-release', 'attributes': release})})
        self.web()
        save(self.bundle / 'outputs.json', outputs)

    def stack_outputs(self, name):
        """Return a stack's outputs; refuse when the stack does not exist."""
        stack = self.stack_state(name)
        if not stack:
            raise ValueError(f"Stack {name} does not exist; run the owner bootstrap first (apps/console/docs/demo-owner-bootstrap.md)")
        return {item['OutputKey']: item['OutputValue'] for item in stack.get('Outputs', [])}

    def publish_outputs(self, ssm, config, name):
        """Stack outputs as data: /aigp/<env>/<stack>/<OutputKey>, so no value is ever copied by hand."""
        for key, value in self.stack_outputs(name).items():
            parameter = f"{config['ssm_prefix']}{name}/{key}"
            if value == '':
                # SSM refuses empty values; an empty output (a Gateway stage not built yet) publishes nothing.
                # shortcut: a value that later becomes empty keeps its old parameter; delete it when that case appears.
                continue
            ssm.put_parameter(Name=parameter, Value=value, Type='String', Overwrite=True)

    environment = None  # main sets the named environment (--environment)

    def clock(self):
        """The time the live-state register stamps and checks records with (tests inject a fixed one)."""
        return datetime.now(UTC)

    def edition(self, config):
        """The edition switches of the environment's verified Control bundle head (use_case_kit.published_bundle: head
        row, S3 pins and the KMS signature); no head, or a bundle without an edition, fails closed."""
        # The hub scope: hub:<environment>, the only scope hub publish accepts (use_case_kit.hub_publish).
        scope = f"hub:{config['environment']}"
        _head, bundle, _catalog = sibling_tool("use_case_kit").published_bundle(
            self.session, console_stack=config["stacks"]["console"], scope_ref=scope)
        if bundle.edition is None:
            raise EditionMissing(f"{bundle.ref} has no edition; publish the next hub version (probe_kit.py hub-publish)")
        return dict(bundle.edition.parameters)

    def reference_stack(self):
        """The Console reference stack: the environment data names it (demo.toml [stacks] console_reference); a
        stack hosted without an environment has no data file and keeps the ``<stack>-reference`` name."""
        if self.environment:
            return environment_config(self.environment)["stacks"]["console_reference"]
        return self.stack + "-reference"

    def head_edition(self, config):
        """Every edition switch of the verified bundle head; {} before the Console exists, before seed-hub or before
        the first hub publish (the Console hosts the Control publisher, so it deploys on the seed's values then)."""
        if not self.stack_state(config["stacks"]["console"]):
            return {}
        try:
            return self.edition(config)
        except Exception as error:
            # Before the first hub publish (no head), or on a head published before editions existed, the Console
            # (which hosts the publisher) deploys without these switches so the next hub version can be published.
            if type(error).__name__ not in {"NoControlHead", "EditionMissing", "LiveStateError"}:  # sibling classes
                raise
            return {}

    def console_edition(self, config):
        """The Console Lambda's edition switches (CONSOLE_EDITION_PARAMETERS) from the verified bundle head, as the
        stack steps take theirs; none before the first hub publish. A head without these switches fails closed."""
        switches = self.head_edition(config)
        if not switches:
            return {}
        missing = sorted(CONSOLE_EDITION_PARAMETERS - set(switches))
        if missing:
            raise ValueError(f"the Control bundle's edition lacks {missing}; publish the next hub version")
        return {name: switches[name] for name in sorted(CONSOLE_EDITION_PARAMETERS)}

    def live(self, config=None):
        """The environment's live-state register, next to its receipts (demo.toml [live_runner] receipts_dir)."""
        if not self.environment:
            raise ValueError("The live-state register needs --environment")
        config = config or environment_config(self.environment)
        register = sibling_tool("live_state").Register
        return register(ROOT / config["live_runner"]["receipts_dir"] / self.environment / "live-state.json",
                        self.environment, clock=self.clock)

    def deploy_preflight(self, config, step, template, values, effects=None, role_arn=None, iam_analysis=None):
        """The heartbeat names this preflight while it runs, then the phase before it (never a finished stack's)."""
        before = PHASE[0]
        try:
            return self._deploy_preflight(config, step, template, values, effects, role_arn, iam_analysis)
        finally:
            PHASE[0] = before

    def _deploy_preflight(self, config, step, template, values, effects=None, role_arn=None, iam_analysis=None):
        """Deploy readiness (deploy_preflight.py): the validators when ``effects`` is None (before any change set),
        else the read-only live preflight on the change set's resources, as the role CloudFormation acts as
        (``role_arn``, the step's ``role_from``, else the caller). ``iam_analysis``: the edition's IamAnalysis (how
        missing context routes, preflight-modes.yaml); else the stack's own IamAnalysis value; else block."""
        checks = sibling_tool("deploy_preflight")
        PHASE[0] = f"deploy preflight of {step['stack']}" + ("" if effects is None else " (live, on the change set)")
        requirements = getattr(self, "requirements", None) or checks.default_requirements()
        if effects is None:
            env = checks.environment(template, values, account=self.account, region=self.region, stack=step["stack"])
            return checks.PreflightResult({"stack": step["stack"]}, ("rules", "requirements"),
                                          tuple(checks.validate(template, env, requirements)))
        live = self.live(config)
        if role_arn:
            role = role_arn
        elif step.get("role_from"):
            role_stack, output = step["role_from"].split("/", 1)
            role = live.require(f"stacks.{role_stack}.outputs.{output}")
        else:  # no service role: CloudFormation acts as the caller (aigp-demo-live-check)
            role = self.identity["Arn"].split(":assumed-role/", 1)[-1].split("/", 1)[0]
        # A stale Lambda reference names the producer output that now holds the current value.
        sources = {**step.get("from_outputs", {}), **{key: source.split(":", 1)[1] for key, source in
                                                       step.get("inputs_from", {}).items()
                                                       if isinstance(source, str) and source.startswith("output:")}}
        producers = {}
        for key, source in sources.items():
            if ":lambda:" in str(values.get(key, "")):
                stack_name, output = source.split("/", 1)
                current = INPUT_SOURCES["output"](self.stack_state(stack_name) or {}).get(output)
                producers[key] = f"{source} now holds {current}" if current else f"{source} holds no value"
        from aigp.shared.aws import RetryMode, sdk_config
        window = sibling_tool("live_runner").reuse_window(config)
        # One round's steps share simulations and quota limits (deploy_preflight.RoundCache), within the reuse window.
        cache = checks.RoundCache(ROOT / config["live_runner"]["receipts_dir"] / "preflight-reuse" / "round-cache"
                                  / f"{self.account}-{self.region}", max_age=window, now=self.clock) if window else None
        reader = checks.Live(self.session, sdk_config(connect_timeout=5, read_timeout=20, mode=RetryMode.STANDARD,
                                                      total_max_attempts=3), cache=cache)
        inputs = dict(template=template, parameters=values, stack=step["stack"], role=role,
                      boundary_arn=live.require(f"stacks.{config['stacks']['bootstrap']}.outputs.BoundaryArn"),
                      requirements=requirements, account=self.account, region=self.region,
                      tags=plan_tags(self.stack_state(step["stack"]), step["stack"], step["capability"],
                                     self.environment),
                      changes={effect["ResourceChange"]["LogicalResourceId"]: effect["ResourceChange"]["Action"]
                               for effect in effects}, producers=producers, calibrate=getattr(self, "calibrate", False),
                      # W5b: before the first hub publish no edition sets IamAnalysis; the hardening mode's profile decides (demo
                      # report, production block), never a fixed "block" that refuses every first create on missing context.
                      family_modes=checks.modes(iam_analysis=iam_analysis or values.get("IamAnalysis")
                                                or edition_seed()["parameters"]["IamAnalysis"]))
        if step.get("window"):
            inputs["family_modes"] = window_modes(inputs["family_modes"])
        if not role_arn and not step.get("role_from") and (
                (step.get("executor") == "owner" and getattr(self, "owner", False))
                or getattr(self, "deploy_as_owner", False)):  # --deploy-role owner (main checked the caller)
            # T4.1: the owner acts as themselves (stack_step's require_owner proved the caller is the bootstrap's
            # OperatorPrincipalArn), outside the AIGP role catalog; every template and stack check still blocks.
            inputs["family_modes"] = checks.owner_caller_modes(inputs["family_modes"])
        runner, window = sibling_tool("live_runner"), sibling_tool("live_runner").reuse_window(config)
        if window:
            # Preflight reuse in a deploy chain: the same caller, preflight input files (T1.2), step, template, parameters, change set,
            # register and (below) deployed role policies; anything else runs the preflight again.
            fingerprint = runner.digest({
                "kind": "deploy_preflight", "account": self.account, "region": self.region,
                "caller": self.identity["Arn"], "inputs_tree": runner.inputs_tree(), "step": step,
                "template": checks.digest(template), "register": sibling_tool("live_state").content_digest(live.load()),
                "wiring": bool(getattr(self, "wiring", None)),
                **{key: value for key, value in inputs.items() if key not in {"template", "requirements"}}})
            path = runner.reuse_path(config, fingerprint)
            found = runner.reusable(path, fingerprint, now=self.clock(), max_age=window)
            try:
                same_roles = bool(found) and all(checks.role_digest(reader("iam"), name) == value
                                                 for name, value in found["roles"].items())
            except Exception:  # noqa: BLE001 - a role that cannot be read is never assumed unchanged
                same_roles = False
            if same_roles:
                body = found["preflight"]
                result = checks.PreflightResult(body["subject"], tuple(body["checks"]), (), body["facts"],
                                                tuple(checks.Failure(**item) for item in body["reports"]))
                print(json.dumps({"stack": step["stack"], "preflight_reused": list(result.checks),
                                  "preflight_digest": result.digest, "receipt": str(path),
                                  "receipt_digest": found["receipt_digest"], "roles": sorted(found["roles"])}))
                return result
        record_execution(config, "preflight", step["stack"], checks.digest(  # T5.5: a reused preflight is not run
            {"template": checks.digest(template), "values": values, "effects": effects}))
        result = checks.run(reader, **inputs)
        wiring = getattr(self, "wiring", None)
        # DR35: the change set's resource types scope the hops (wiring_preflight.hops); no 7-day readiness scan.
        changed = frozenset(effect["ResourceChange"].get("ResourceType", "") for effect in effects)
        for stage in wiring.stages_for(config, step["stack"]) if wiring else ():
            # The wiring stage that reads this stack, on the planned values (preflight-modes.yaml: report or block).
            ctx = self.wiring_context(config, {step["stack"]: (template, values)}, changed=changed, readiness=False)
            # The stage's modes (edition block_when), with this preflight's missing-context rule and window opt-out.
            modes = {**wiring.family_modes(ctx),
                     checks.MISSING_CONTEXT: inputs["family_modes"][checks.MISSING_CONTEXT]}
            modes = window_modes(modes) if step.get("window") else modes
            if self.skips_report_reads(stage, modes):
                continue
            findings = wiring.run(stage, ctx)
            wiring.report(findings, modes)
            result = wiring.merge(result, findings, modes)
        if window and result.passed:
            try:
                roles = {name: checks.role_digest(reader("iam"), name) for name in sorted(reader.roles_read)}
            except Exception:  # noqa: BLE001 - unbound roles: leave no receipt, the next step runs its preflight
                roles = None
            if roles is not None:
                runner.store_reusable(path, fingerprint, result.as_json(), now=self.clock(), roles=roles)
        return result

    def wiring_context(self, config, planned=None, *, changed=None, readiness=True):
        """The read-only context wiring_preflight.py runs a stage in: IDs from the register, read-only clients.
        DR35: one fact cache per register digest for this process (a deploy records its stack, so the digest moves
        and nothing read before it is reused); ``changed`` and ``readiness`` as wiring_preflight.Context."""
        from aigp.shared.aws import RetryMode, sdk_config
        checks = sibling_tool("deploy_preflight")
        live = self.live(config)
        caches = self.__dict__.setdefault("wiring_caches", {})
        cache = caches.setdefault(sibling_tool("live_state").content_digest(live.load()), {})
        return self.wiring.Context(
            checks.Live(self.session, sdk_config(connect_timeout=5, read_timeout=20, mode=RetryMode.STANDARD, total_max_attempts=3)),
            config, live, self.account, self.region,
            lambda path: yaml.load((ROOT / path).read_text(encoding="utf-8"), Loader=CfnLoader),
            planned=dict(planned or {}), pending=self.chain_pending(config), cache=cache, changed=changed,
            readiness=readiness)

    def skips_report_reads(self, stage, modes):
        """DR35: the profile's report_live_reads is "skip" and every family of ``stage`` only reports: a deploy
        skips the stage's live reads (it could block nothing); `host.py <stage>` still runs it."""
        if getattr(self, "report_live_reads", "run") != "skip" or not self.wiring.report_only(stage, modes):
            return False
        print(f"SKIPPED {stage}: every family reports ({self.environment} profile report_live_reads = skip); "
              f"host.py {stage} --environment {self.environment} runs it")
        return True

    def verify_wiring(self, config, stacks, window=False):
        """Post-deploy verify: every wiring stage that reads one of ``stacks``, on the deployed state. Returns the
        hops failing in a block-mode family (preflight-modes.yaml; a report-mode family prints REPORT lines only, so
        a batch step whose wiring the next step completes is not stopped before calibration). ``window``: a bootstrap
        window step (window_modes)."""
        stages = list(dict.fromkeys(stage for stack in stacks for stage in self.wiring.stages_for(config, stack)))
        if stages:  # the stages read the register: record the stacks as the deploy left them first
            self.refresh_register(config)
        failing = []
        for stage in stages:
            ctx = self.wiring_context(config, readiness=False)  # DR35: no 7-day readiness scan on a deploy
            modes = self.wiring.family_modes(ctx)
            modes = window_modes(modes) if window else modes
            if self.skips_report_reads(stage, modes):
                continue
            failing += self.wiring.report(self.wiring.run(stage, ctx), modes)
        return failing

    def refresh_register(self, config):
        """live_state.py refresh (read-only AWS calls; it refuses any write) on a session of its own, so its write
        guard never reaches this one; it holds this session's credentials (its guard refuses sts:AssumeRole too)."""
        credentials = self.session.get_credentials().get_frozen_credentials()
        session = boto3.Session(aws_access_key_id=credentials.access_key, aws_secret_access_key=credentials.secret_key,
                                aws_session_token=credentials.token, region_name=self.region)
        sibling_tool("live_state").refresh(self.live(config), session, config)

    def shared_pool_id(self, config):
        """The shared pool ID: only the live-state register names it (live_state.py refresh or discover-pool)."""
        return self.live(config).require(sibling_tool("live_state").SHARED_POOL_ID)

    def record_stack(self, live, name, *, template_sha256, change_set_digest=None):
        """Record the stack as CloudFormation now reports it, with the template and Changes digest just applied."""
        record = sibling_tool("live_state").stack_record(
            {"StackName": name, **self.stack_state(name)}, live.clock(), template_sha256=template_sha256,
            change_set_digest=change_set_digest)
        live.set(f"stacks.{name}", record.model_dump(mode="json"))

    def deploy_identity(self, config, cognito, role_arn, callback_origin):
        """Create or update aigp-demo-identity through its service role, adding only demo-owned identifiers."""
        name, values = config['stacks']['identity'], {'UserPoolId': self.shared_pool_id(config), **config['identity_stack']}
        if values.get('CreateGroups') != 'false':
            raise ValueError('demo identity never creates console groups in the existing pool')
        if not self.stack_state(name):
            servers, request = set(), {'UserPoolId': values['UserPoolId'], 'MaxResults': 50}
            while True:
                page = cognito.list_resource_servers(**request)
                servers |= {item['Identifier'] for item in page.get('ResourceServers', [])}
                if not page.get('NextToken'):
                    break
                request['NextToken'] = page['NextToken']
            if values['ResourceServerIdentifier'] in servers:
                raise ValueError(f"Resource server {values['ResourceServerIdentifier']} already exists in the pool; demo only adds new identifiers")
        template = load_planned_template(ROOT / 'apps/console/infra/templates/shared-identity.yaml')
        parameters = [{'ParameterKey': key, 'ParameterValue': value} for key, value in values.items()]
        parameters.append({'ParameterKey': 'CallbackOrigin', 'ParameterValue': callback_origin})
        receipt = self.create_plan(template, name, parameters, role_arn=role_arn)
        check_identity_effects(receipt['effects'])
        save(self.bundle / 'demo-identity-receipt.json', receipt)
        self.execute_plan(receipt)

    def up(self, config, approvals=None):
        """Bring the demo Console and its identity up in one command (plan X-2); the Gateway follows 8.5.

        Every stack (aigp-demo-identity, the artifacts bucket, aigp-demo-console, its reference stack and the
        second identity pass) executes only when ``approvals[stack]`` equals its Changes digest; otherwise
        AwaitingApproval leaves the change set un-executed. The approved re-run executes the change set it planned
        (bundle/up-plans/<stack>.json) and refuses it when the stack changed after the plan (T1.5).
        It records the component artifacts (hookup-task, gateway-interceptors) but does not roll the stacks that run
        them: run roll-artifact after it (#821).
        """
        self.approvals = approvals or {}
        self.preflights = {}  # every stack up plans runs deploy readiness layers 2 and 3 (create_plan), as stack-step
        ssm, cognito = self.session.client('ssm'), self.session.client('cognito-idp')
        bootstrap = self.stack_outputs(config['stacks']['bootstrap'])
        console = self.stack_state(self.stack)
        callback = select_callback_origin(console, None)
        pending = []
        try:
            self.deploy_identity(config, cognito, bootstrap['IdentityServiceRoleArn'], callback)
            self.publish_outputs(ssm, config, config['stacks']['identity'])
        except AwaitingApproval as stop:
            if console is None:
                raise  # a first create plans each stack on the outputs of the one before it
            pending.append(str(stop))  # T1.5: a roll plans the Console too, so the owner approves both at once
        self.bootstrap()
        self.plan(callback, identity_values=environment_identity(config, ssm, self.shared_pool_id(config)),
                  boundary_arn=bootstrap['BoundaryArn'],
                  platform_values={**platform_values(config), **platform_from_outputs(config, self.stack_state)},
                  edition_values=self.console_edition(config), head_edition=self.head_edition(config))
        if pending:
            # Nothing after an unapproved identity executes. A Console plan whose inputs the identity changes is
            # planned again (its parameters differ) and asks again: fail closed.
            receipt = json.loads((self.bundle / 'hosting-receipt.json').read_text())
            if not receipt.get('no_changes'):
                try:
                    require_approval(receipt, self.approvals, self.approve_command)
                except AwaitingApproval as stop:
                    pending.append(str(stop))
            raise AwaitingApproval('\n'.join(pending))
        self.deploy()
        self.configure(first_create=console is None)
        self.publish_outputs(ssm, config, self.stack)
        url = self.stack_outputs(self.stack)['ConsoleUrl']
        if url != callback:
            # The first up learns the CloudFront URL only now; point the demo client at it.
            self.deploy_identity(config, cognito, bootstrap['IdentityServiceRoleArn'], url)
        print(json.dumps({'console_url': url, 'ssm_prefix': config['ssm_prefix']}))

    def teardown_discovered(self, config):
        """The stacks a teardown may consider: demo stacks found by their aigp:environment tag."""
        tagging = self.session.client('resourcegroupstaggingapi')
        arns = [item['ResourceARN'] for page in tagging.get_paginator('get_resources').paginate(
            TagFilters=[{'Key': 'aigp:environment', 'Values': [self.environment]}],
            ResourceTypeFilters=['cloudformation:stack']) for item in page['ResourceTagMappingList']]
        return {arn.split(':', 5)[5].split('/')[1] for arn in arns}

    def print_teardown_plan(self, config, discovered):
        """Print the whole teardown (the stack steps, then every AIGP-owned thing outside a stack from the live-state
        register, each with how teardown handles it) and return the stack plan. Refuses a foreign stack."""
        plan = teardown_plan(config, discovered, self.environment)
        names = [step.resource.name for step in plan.steps]
        tags = {name: {item['Key']: item['Value'] for item in (self.stack_state(name) or {}).get('Tags', ())}
                for name in names}
        foreign = foreign_stacks(config, names, tags, self.environment)
        if foreign:
            raise ValueError(f"Refusing to tear down {foreign}: not tagged as {self.environment}'s AIGP stacks "
                             "(tag policy) and not hook-up stage stacks")
        live = self.live(config)
        outside = outside_stack_plan(live.load(), live.clock())
        print(json.dumps({'environment': self.environment,
                          'stacks': [{'stack': name, 'action': 'delete'} for name in names],
                          'skipped_untracked': plan.metadata.get('skipped_untracked', []),
                          'outside_stacks': outside}, indent=2, default=str))
        return plan

    def show_teardown_plan(self, config):
        """Read-only: print what ``down`` would do, the outside-stack items included."""
        self.print_teardown_plan(config, self.teardown_discovered(config))

    def down(self, config):
        """Print the whole teardown plan, then delete the stateless demo stacks found by tag, consumers first, and their
        SSM outputs. Outside-stack items are the plan's: the owner runs their removal calls."""
        ssm = self.session.client('ssm')
        plan = self.print_teardown_plan(config, self.teardown_discovered(config))
        role = self.stack_outputs(config['stacks']['bootstrap'])['IdentityServiceRoleArn']
        receipt = {'plan_id': plan.plan_id, 'account': self.account, 'region': self.region,
                   'principal_arn': self.identity['Arn'], 'metadata': json.loads(json.dumps(plan.metadata, default=dict)),
                   'deleted': []}
        for step in plan.steps:
            name = step.resource.name
            request = {'StackName': name, **({'RoleARN': role} if name == config['stacks']['identity'] else {})}
            self.cfn.delete_stack(**request)
            self.cfn.get_waiter('stack_delete_complete').wait(StackName=name, WaiterConfig={'Delay': 10, 'MaxAttempts': 180})
            names = [item['Name'] for page in ssm.get_paginator('get_parameters_by_path').paginate(
                Path=f"{config['ssm_prefix']}{name}/") for item in page['Parameters']]
            for start in range(0, len(names), 10):
                ssm.delete_parameters(Names=names[start:start + 10])
            receipt['deleted'].append({'stack': name, 'ssm_parameters': len(names), 'at': datetime.now(UTC).isoformat()})
            save(self.bundle / 'demo-teardown-receipt.json', receipt)
        save(self.bundle / 'demo-teardown-receipt.json', receipt)
        print(json.dumps(receipt, indent=2))

    def full_teardown(self, config, *, execute=False, confirm=None):
        """``--everything`` (environment_teardown.py): plan only by default, writing and printing the whole plan and
        its confirm token; with ``execute`` it runs that saved plan, unchanged, only when ``confirm`` is
        ``<environment>:<plan digest>``. The shared Cognito pool and its users are never in it."""
        teardown = sibling_tool('environment_teardown')
        path, now = teardown.plan_path(self.bundle, self.environment), datetime.now(UTC)
        if not execute:
            live = self.live(config)
            plan = teardown.build_plan(teardown.discover(self.session.client, config, live.load(), now=now), config, now)
            save(path, plan)
            print(teardown.plan_text(plan))
            print(f"PLAN FILE {path}")
            return plan
        if not path.is_file():
            raise teardown.TeardownRefused(f"no reviewed plan at {path}; run teardown-plan --everything first")
        receipt = teardown.execute(json.loads(path.read_text(encoding='utf-8')), config, self.session.client,
                                   confirm=confirm, caller=self.identity, region=self.region,
                                   receipt_path=teardown.receipt_file(self.bundle, self.environment), now=now)
        print(json.dumps(receipt, indent=2))
        return receipt

    def stack_step(self, config, name, *, approved_digest, inputs=None, now=None,
                   source_revision=None, plan_only=False, check_only=False):
        """Plan one demo.toml stack step; execute it only when the owner-approved Changes digest matches.

        Without a matching ``approved_digest`` it prints the resource list and digest and returns
        ``"awaiting_approval"`` (no execute). With a match it executes, waits, reads back the stack
        (status and parameters), publishes the outputs to SSM and writes the step receipt.
        Before any change set (DR24 C3) it returns ``"unchanged"`` when the step fingerprint equals the last applied
        receipt's; ``plan_only`` (plan-deploy) stops there with ``"unchanged"`` or ``"changed"``.
        ``check_only`` (``--plan-only``, aigp_deploy plan): the same path up to the layer-3 preflight on a new change
        set, which it then deletes; it never executes, approves or writes a receipt, the ledger or the saved plan.
        It returns "checked", "busy", "unchanged", "owner_required" or "preflight_failed" and appends one row to
        ``self.plan_report``.
        """
        if check_only:
            return self.check_step(config, name, inputs=inputs, now=now, source_revision=source_revision)
        if name not in config.get("stack_steps", {}):
            raise ValueError(f"Unknown stack step {name!r}; known: {sorted(config.get('stack_steps', {}))}")
        step, now = config["stack_steps"][name], now or datetime.now(UTC)
        if getattr(self, "owner", False):
            self.require_owner(config, name)  # before any read that could plan, upload or write
        ssm = self.session.client("ssm")
        template = load_step_template(step, config['environment'])
        revision = source_revision or subprocess.run(["git", "rev-parse", "HEAD"], cwd=ROOT, capture_output=True,
                                                     text=True, check=True).stdout.strip()
        artifact_sha256, artifact = None, artifact_coded(step)
        if artifact:
            # The template (state machine ASL, handler contract) and the Lambda zip must come from one commit.
            record = self.live(config).require(f"artifacts.{artifact}", max_age=None)
            built, artifact_sha256 = record.source_revision, record.sha256
            # T1.2, the builder's one rule (stale_component). The local bundle's artifact, when its bytes are the
            # deployed ones, counts from the revision that bundle was built at: a rebuild that leaves a zip unchanged
            # moves it forward without a roll.
            bundle, path = sibling_tool("build_bundle"), self.bundle / "bundle.json"
            manifest = json.loads(path.read_text()) if path.is_file() else {}
            if (manifest.get("artifacts") or {}).get(artifact, {}).get("sha256") == artifact_sha256:
                built = manifest.get("backend_source_revision", manifest.get("source_revision"))
            why = bundle.stale_component(artifact, built, revision=revision)
            if why:
                raise ValueError(f"{name}: the {artifact} Lambda artifact was built from {built or 'an unrecorded revision'}"
                                 f", the template is from {revision} ({why}); build the bundle at {revision}, run "
                                 "Console up, then host.py roll-artifact (it deploys this step)")
        live = self.live(config) if any(str(source).split(":", 1)[0] in LIVE_KINDS
                                        for source in step.get("inputs_from", {}).values()) else None
        registered = live_inputs(config, name, live) if live else {}
        # An empty register value (an optional input whose source names nothing yet) equals an absent one.
        stale = sorted(key for key, value in registered.items()
                       if (inputs or {}).get(name, {}).get(key, "" if value == "" else None) != value)
        if stale:
            raise ValueError(f"{name}: {stale} in the inputs file differ from the live-state register (a newer "
                             f"deploy); run host.py stack-inputs --for-step {name}, or roll-artifact")
        if step.get("inputs") and not step.get("supplied_by"):
            # Single owner: a value the file holds from a producer stack must be that stack's current one (demo
            # 2026-11-12: the file still pinned test call :2 after aigp-demo-test-call replaced it with :3).
            derive_stack_inputs(config, self.stack_state, inputs or {}, [name],
                                inference_profile=self.inference_profile_models, live=live)
        edition = functools.cache(lambda: self.edition(config))
        values = stack_step_parameters(config, name, template, outputs=self.stack_outputs,
                                       ssm_values=lambda names: from_ssm(config, ssm, names),
                                       inputs=(inputs or {}).get(name), source_revision=revision,
                                       edition=edition, pool_id=lambda: self.shared_pool_id(config))
        # The edition may lower a running stack's data protection (a demo bundle on a stack deployed with the
        # production defaults); the plan names it beside the digest, so the owner approves it knowingly.
        current = self.stack_state(step["stack"])
        lowers = lowered_protection(current, values)
        parameters = [{"ParameterKey": key, "ParameterValue": value} for key, value in values.items()]
        # The approved re-run executes the change set the owner reviewed (same digest, same parameters), so an
        # approval wait never re-plans a window step past its 5-minute receipt freshness; the deadline still holds.
        saved = self.bundle / "demo-steps" / f"{name}.plan.json"
        reviewed = json.loads(saved.read_text()) if saved.is_file() else None
        if not (reviewed and reviewed.get("preflight_digest") and not reviewed.get("no_changes")
                and approved_digest == approval_digest(reviewed, reviewed["preflight_digest"])
                and reviewed.get("parameters") == parameters and datetime.fromisoformat(reviewed["expires_at"]) > now):
            reviewed = None
        checking = getattr(self, "checking", None)
        if checking is not None:
            reviewed = None  # plan-only always plans a new change set
        if reviewed and not self.change_set_available(reviewed["change_set_arn"]):
            # A rollback-stack (or anything else) deleted the reviewed change set: plan again, never execute a stale one.
            print(json.dumps({"step": name, "replanned": True, "reason": "the saved change set no longer exists"}))
            reviewed = None
        role_arn = self.stack_outputs(step["role_from"].split("/")[0])[step["role_from"].split("/", 1)[1]] \
            if step.get("role_from") else None
        # T1.3: an unchanged step (template, values, artifact) stops here, before any preflight or change set.
        fingerprint = step_fingerprint(template, values, artifact_sha256)
        unchanged = not reviewed and unchanged_since_receipt(last_step_receipt(config, name), fingerprint, current)
        if unchanged or plan_only:
            print(json.dumps({"step": name, "stack": step["stack"], "unchanged": unchanged,
                              "step_fingerprint": fingerprint}))
            return "unchanged" if unchanged else "changed"
        # Layer 2 (deploy readiness): parameter groups and requirements coverage, before any change set exists. The
        # approved re-run of a reviewed change set skips it: that change set passed it (same template and parameters).
        if not reviewed:
            refused = self.deploy_preflight(config, step, template, values)
            if checking is not None:
                checking["preflight"] = refused
            if not refused.passed:
                print(sibling_tool("deploy_preflight").PreflightRefused(refused))
                return "preflight_failed"
        if step.get("executor") == "owner" and not getattr(self, "owner", False):
            # T4.1: the owner's stack; this caller plans it read-only (no change set, no upload) and stops.
            print(f"STOP: {name} ({step['stack']}) is an owner step: {self.identity['Arn']} creates no change set "
                  f"on it. The owner runs, with their own credentials (the caller must be {self.owner_principal(config)}):"
                  f"\n  {owner_command(config, self.environment, name, getattr(self, 'inputs_path', None))}\nIt plans with the tag "
                  "policy's tags, the preflight and the digest, then stops for approval like every step.")
            return "owner_required"
        plan = reviewed or self.create_plan(template, step["stack"], parameters, role_arn=role_arn,
                                            capability=step["capability"],
                                            allow_replacement=tuple(step.get("allow_replacement", ())),
                                            allow_retained_removal=tuple(step.get("allow_retained_removal", ())),
                                            allow_removal=tuple(step.get("allow_removal", ())))
        if not reviewed and checking is None:  # T5.5: the same fingerprint planned twice in a round is a repeat
            record_execution(config, "plan", name, fingerprint)
        if plan.get("no_changes") and checking is not None:
            return "unchanged"
        if plan.get("no_changes"):
            # DR35: CloudFormation found nothing to change; nothing executes, so there is nothing to preflight or approve.
            # The receipt binds this fingerprint (CloudFormation confirmed the stack is on it), else the next
            # plan-deploy reports the step changed again (demo 2026-11-18: role-final after T1.3 dropped a parameter).
            sibling_tool("live_runner").write_receipt(
                ROOT / config["live_runner"]["receipts_dir"] / "stack-steps" / f"{name}.json", {
                    "step": name, "stack": step["stack"], "stack_id": current["StackId"],
                    "status": current["StackStatus"], "no_changes": True, "change_set_arn": plan["change_set_arn"],
                    "principal_arn": self.identity["Arn"], "account": self.account, "region": self.region,
                    "template_sha256": plan["template_sha256"], "parameters": values, "step_fingerprint": fingerprint,
                    "source_revision": revision, **getattr(self, "register_refresh", {}),
                    "at": datetime.now(UTC).isoformat()})
            print(json.dumps({"step": name, "stack": step["stack"], "unchanged": True, "no_changes": True,
                              "step_fingerprint": fingerprint}))
            return "unchanged"
        # Layer 3, once per step (owner OK, 24 Dec 16:00): the live preflight runs when the change set is planned. The
        # approved re-run of that reviewed change set reuses it (the approval names this preflight's digest, checked
        # below and again right before execute); it is not run a second time.
        reused = None
        if reviewed and reviewed.get("preflight_digest"):
            reused = SimpleNamespace(passed=True, digest=reviewed["preflight_digest"],
                                     as_json=lambda: {"reused_from_review": reviewed["preflight_digest"]})
        try:
            iam_analysis = edition().get("IamAnalysis", "block")  # a head without the switch blocks (fail closed)
        except Exception as error:
            if type(error).__name__ not in {"NoControlHead", "EditionMissing"}:  # sibling_tool classes: match names
                raise
            iam_analysis = "block"  # before the first hub publish no edition exists: fail closed, as the Console does
        preflight = reused or self.deploy_preflight(config, step, template, values, plan["effects"],
                                                    iam_analysis=iam_analysis)
        digest_value, summary = change_set_digest(plan), change_set_summary(plan)
        if checking is not None:
            checking.update(plan=plan, preflight=preflight)
            return "checked" if preflight.passed else "preflight_failed"
        plan["preflight_digest"] = preflight.digest if preflight.passed else None
        save(saved, plan)
        print(json.dumps({"step": name, "stack": step["stack"], "change_set_arn": plan["change_set_arn"],
                          "changes": summary, "changes_digest": digest_value, "preflight": preflight.as_json(),
                          "preflight_digest": preflight.digest, "lowers_data_protection": lowers}, indent=2))
        if not preflight.passed:
            # Layer 4: a failing preflight has no approvable digest; nothing executes, whatever was approved.
            print(sibling_tool("deploy_preflight").PreflightRefused(preflight))
            return "preflight_failed"
        approval = approval_digest(plan, preflight.digest)
        if approved_digest != approval:
            print(f"STOP: {name} is not approved. Review the changes and the preflight above; "
                  + approve_hint(lambda: f"once the owner approves, run this, then re-run with --approvals:\n  "
                                         f"{self.approve_command(name, approval)}"))
            return "awaiting_approval"
        gate = getattr(ROUND_WORKER, "gate", None)
        if gate:  # a round group: execute only once every step in it planned and none failed (fail closed)
            gate.arrive(name)
        self.execute_plan(plan)
        saved.unlink()  # an executed change set is never reused by a later re-run of this step
        stack = self.stack_state(step["stack"])
        applied = {item["ParameterKey"]: item.get("ParameterValue") for item in stack.get("Parameters", [])}
        diff = {key: [value, applied.get(key)] for key, value in values.items() if applied.get(key) not in (value, "****")}
        if not stack["StackStatus"].endswith("_COMPLETE") or "ROLLBACK" in stack["StackStatus"] or diff:
            raise ValueError(f"{name}: read-back failed: status {stack['StackStatus']}, parameter diff {diff}")
        self.publish_outputs(ssm, config, step["stack"])
        self.record_stack(self.live(config), step["stack"], template_sha256=plan["template_sha256"],
                          change_set_digest=digest_value)
        runner = sibling_tool("live_runner")
        receipt_path = ROOT / config["live_runner"]["receipts_dir"] / "stack-steps" / f"{name}.json"
        runner.write_receipt(receipt_path, {
            "step": name, "stack": step["stack"], "stack_id": stack["StackId"], "status": stack["StackStatus"],
            "change_set_arn": plan["change_set_arn"], "changes": summary, "changes_digest": digest_value,
            "preflight_digest": preflight.digest, "preflight": preflight.as_json(),
            "approved_digest": approved_digest, "principal_arn": self.identity["Arn"], "account": self.account,
            "region": self.region, "template_sha256": plan["template_sha256"], "parameters": values,
            "step_fingerprint": fingerprint, "source_revision": revision,  # DR24 C4: provenance here, not in tags
            **getattr(self, "register_refresh", {}),  # when host.py refreshed the register this step read
            "outputs": self.stack_outputs(step["stack"]), "read_back": "parameters and status match",
            "at": datetime.now(UTC).isoformat()})
        record_execution(config, "deploy", name, fingerprint)
        print(json.dumps({"step": name, "status": stack["StackStatus"], "receipt": str(receipt_path)}))
        return "applied"

    def check_step(self, config, name, **kwargs):
        """``stack_step(check_only=True)``: plan, preflight, delete the change set; one plan-report row."""
        step = config["stack_steps"][name]
        status, problems, summary, preflight = "busy", [], [], None
        current = self.stack_state(step["stack"])
        if current and current["StackStatus"].endswith("_IN_PROGRESS"):
            problems = [f"{step['stack']} is {current['StackStatus']}"]
        else:
            self.last_change_set, self.checking = None, {}
            try:
                status = self.stack_step(config, name, approved_digest="", plan_only=False, **kwargs)
            except Exception as error:  # a refused plan is a failed check, reported, never raised past the table
                status, problems = "failed", [f"{type(error).__name__}: {error}"]
            finally:
                if self.last_change_set:
                    self.cfn.delete_change_set(ChangeSetName=self.last_change_set)
            plan, preflight = self.checking.get("plan") or {}, self.checking.get("preflight")
            summary = change_set_summary(plan) if plan.get("effects") else []
            if preflight is not None and not preflight.passed:
                problems += [str(sibling_tool("deploy_preflight").PreflightRefused(preflight))]
            if status == "awaiting_approval":
                status = "checked"
            if status == "owner_required":
                problems.append("an owner step: plan it with --deploy-role owner (the owner's own credentials)")
            self.checking = None
        row = {"step": name, "stack": step["stack"], "status": status, "passed": status in {"checked", "unchanged", "busy"},
               "changes": {action: [item["logical_id"] for item in summary if item["action"] == action]
                           for action in ("Add", "Modify", "Remove")}, "problems": problems,
               "preflight_digest": getattr(preflight, "digest", None) if status != "busy" else None}
        with open(self.plan_report, "a", encoding="utf-8") as report:
            report.write(json.dumps(row) + "\n")
        return status

    def owner_principal(self, config):
        """The owner: the OperatorPrincipalArn of the deployed bootstrap stack (the principal the live-check role trusts)."""
        stack = self.stack_state(config["stacks"]["bootstrap"]) or {}
        found = INPUT_SOURCES["parameter"](stack).get("OperatorPrincipalArn")
        if not stack and getattr(self, "inputs_path", None) and Path(self.inputs_path).is_file():
            # First bootstrap (no stack yet): the owner is the OperatorPrincipalArn the bootstrap will trust.
            found = json.loads(Path(self.inputs_path).read_text()).get("demo-bootstrap", {}).get("OperatorPrincipalArn")
        if not found:
            raise ValueError(f"{config['stacks']['bootstrap']} names no OperatorPrincipalArn: no owner to run owner steps")
        return found

    def require_owner(self, config, name):
        """T4.1: --owner runs only an executor = "owner" step, and only as the bootstrap's OperatorPrincipalArn."""
        if config["stack_steps"][name].get("executor") != "owner":
            raise ValueError(f"{name} is not an owner step; run it as {config['live_runner']['live_check_role']}, without --owner")
        caller, owner = principal_of(self.identity["Arn"]), principal_of(self.owner_principal(config))
        if caller != owner or f":role/{config['live_runner']['live_check_role']}" in caller:
            raise ValueError(f"{name}: --owner runs only as the owner {owner}, not {self.identity['Arn']}")

    def chain_pending(self, config):
        """The steps of the last plan-deploy chain not applied since it was planned (no stack-step receipt newer
        than the plan), on this commit. A missing, tampered or other-commit plan means no chain: nothing pending."""
        try:
            plan = json.loads(deploy_plan_path(config).read_text())
        except (OSError, ValueError):
            return ()
        runner = sibling_tool("live_runner")
        if not isinstance(plan, dict) or plan.get("receipt_digest") != runner.digest(
                {key: value for key, value in plan.items() if key != "receipt_digest"}) \
                or plan.get("commit") != source_commit():
            return ()
        at = datetime.fromisoformat(plan["at"])
        return tuple(name for name in plan.get("run") or () if not (applied := last_step_receipt(config, name))
                     or datetime.fromisoformat(applied["at"]) < at)

    def inference_profile_models(self, arn):
        """The foundation model ARNs an inference profile routes to (Bedrock GetInferenceProfile, read-only)."""
        return [model["modelArn"] for model in self.session.client("bedrock").get_inference_profile(
            inferenceProfileIdentifier=arn)["models"]]

    def stack_inputs(self, config, path, steps=None):
        """Write the stack-step inputs file from deployed stacks; print what the owner still provides."""
        existing = json.loads(path.read_text()) if path.is_file() else {}
        # Inputs a step no longer declares (DR24: ApprovedConfigurationKey/Version/Sha256) are dropped and named.
        retired = {name: sorted(set(values) - set(config["stack_steps"][name].get("inputs", ())))
                   for name, values in existing.items()
                   if name in config["stack_steps"] and (not steps or name in steps)}
        retired = {name: keys for name, keys in retired.items() if keys}
        existing = {name: {key: value for key, value in values.items() if key not in retired.get(name, ())}
                    for name, values in existing.items()}
        refreshed = {}
        inputs, owner_provided = derive_stack_inputs(config, self.stack_state, existing, steps,
                                                     inference_profile=self.inference_profile_models,
                                                     live=self.live(config), refreshed=refreshed)
        save(path, inputs)
        for name, values in refreshed.items():
            for key, (old, new) in values.items():
                print(f"REFRESHED {name} {key}: {old} -> {new}", file=sys.stderr)  # stdout stays one JSON object
        print(json.dumps({'inputs': str(path), 'owner_provided': owner_provided,
                          **({'refreshed': refreshed} if refreshed else {}),
                          **({'retired_inputs': retired} if retired else {})}, indent=2))

    def web(self):
        """T1.7: publish the Console web assets as content, with no stack update. Refuses a bundle whose backend
        changed since it was deployed (check_bundle, build_bundle --web-only) and screens the API does not serve
        (build_bundle.web_contract_gaps). Assets first, a content-addressed copy of index.html under
        releases/<digest>/, index.html last, one invalidation, a receipt with the old and new digest."""
        manifest = self.check_bundle()
        gaps = sibling_tool('build_bundle').web_contract_gaps()
        if gaps:
            raise ValueError(f"The screens use what the deployed API does not serve: {'; '.join(gaps)}")
        outputs = self.outputs()
        config = self.bundle / 'runtime-config.json'
        if not config.exists():
            raise ValueError('Runtime configuration must be generated from deployed outputs first')
        web, bucket = self.bundle / 'web', outputs['ConsoleWebBucketName']
        release = web_release_digest(manifest['web_assets'])
        files = sorted(path for path in web.rglob('*') if path.is_file() and path.name != 'index.html')
        uploads = [(str(path.relative_to(web)), path) for path in files]
        uploads += [(f'releases/{release}/index.html', web / 'index.html'), ('runtime-config.json', config),
                    ('index.html', web / 'index.html')]
        for key, path in uploads:
            self.s3.put_object(Bucket=bucket, Key=key, Body=path.read_bytes(),
                              ContentType=mimetypes.guess_type(path.name)[0] or 'application/octet-stream',
                              CacheControl='public,max-age=31536000,immutable' if key.startswith('assets/') else 'no-store')
        invalidation = self.invalidate_index(outputs)
        previous = self.web_record()
        # Publishing the served build again keeps its rollback target; otherwise the served build becomes it.
        back = ((previous.previous_digest, previous.previous_index_sha256) if previous and previous.digest == release
                else (previous.digest, previous.index_sha256) if previous else (None, None))
        self.record_web(dict(digest=release, index_sha256=sha(web / 'index.html'), bucket=bucket,
                             source_revision=manifest['source_revision'], previous_digest=back[0],
                             previous_index_sha256=back[1]),
                        operation='web', invalidation=invalidation)
        print(json.dumps({'console_url': outputs['ConsoleUrl'], 'web_assets_uploaded': len(uploads),
                          'web_digest': release, 'previous_web_digest': back[0]}))

    def invalidate_index(self, outputs):
        """Invalidate the CloudFront index and runtime config; refuse when no invalidation ID comes back."""
        response = self.session.client('cloudfront').create_invalidation(DistributionId=outputs['ConsoleDistributionId'],
            InvalidationBatch={'Paths': {'Quantity': 2, 'Items': ['/index.html', '/runtime-config.json']},
                               'CallerReference': str(uuid4())})
        invalidation = (response or {}).get('Invalidation') or {}
        if not isinstance(invalidation.get('Id'), str) or not invalidation['Id']:  # fail closed: no receipt without it
            raise ValueError(f'CloudFront CreateInvalidation answered without an invalidation Id: {response!r}')
        return invalidation['Id']

    def web_register(self):
        """The environment's live-state register; None without --environment (the web digest is then not kept)."""
        environment = getattr(self, 'environment', None)
        if not environment:
            return None
        config = environment_config(environment)
        return sibling_tool('live_state').Register(
            ROOT / config['live_runner']['receipts_dir'] / environment / 'live-state.json', environment)

    def web_record(self):
        """Return the register's web record, or None without a register."""
        register = self.web_register()
        return register.load().web.get(WEB_RECORD) if register else None

    def record_web(self, fields, *, operation, invalidation):
        """The receipt (old and new digest) in the bundle, and the web record in the register."""
        register = self.web_register()
        if register:
            register.record('web', WEB_RECORD, sibling_tool('live_state').WebRecord, **fields)
        save(self.bundle / 'web-publish-receipt.json',
             {'operation': operation, 'invalidation_id': invalidation, 'register_updated': bool(register), **fields})

WEB_RECORD = "console"  # live_state.LiveState.web key: the Console web assets


def web_release_digest(web_assets):
    """T1.7: the content address of one web build, from bundle.json web_assets (each file's sha256)."""
    return hashlib.sha256(canonical(web_assets)).hexdigest()


def smoke(hosting, config, stacks=None):
    """Post-deploy smoke (demo_acceptance.smoke): one governed call, printed as PASS or the refusal code and the hop that
    likely broke. Report mode: it never fails the deploy. Runs only when ``stacks`` holds a Control or Execution
    stack (one a wiring stage reads); ``None`` runs it unconditionally (``host.py smoke``)."""
    wiring = getattr(hosting, "wiring", None)
    if stacks is not None and not (wiring and any(wiring.stages_for(config, stack) for stack in stacks)):
        return None
    with timed("smoke"):
        line = sibling_tool("demo_acceptance").smoke(hosting.session, config)
    print(line)
    return line


def verify_or_exit(hosting, config, stacks, defer_smoke=False, window=False, defer_verify=False):
    """Post-deploy verify (wiring_preflight.py): exit 3 naming each failing hop; the change is applied either way.
    ``defer_smoke``: an intermediate step of a chain; the last step's smoke covers it. ``window``: a bootstrap window
    step, whose wiring stages only report (window_modes). ``defer_verify`` (DR35): an intermediate step of a chain;
    the last step's full verify covers it (each step still runs its preflight)."""
    if defer_verify:
        print("VERIFY DEFERRED: run the chain's last step without --defer-verify (or host.py agentcore-wiring)")
        failing = []
    else:
        record_execution(config, "verify", ",".join(sorted(stacks)), "")
        failing = hosting.verify_wiring(config, stacks, window)
    if defer_smoke:
        print("SMOKE DEFERRED: run the chain's last step without --defer-smoke (or host.py smoke)")
    else:
        smoke(hosting, config, stacks)
    if failing:
        print(f"POST-DEPLOY VERIFY FAILED (the change set is applied): {', '.join(failing)}")
        raise SystemExit(3)


# Deploying commands that rebuild a stale round pin at HEAD instead of refusing (rebuild_round).
REBUILDS = frozenset({'up', 'stack-step'})


def deferred(hosting, config, args):
    """T1.1: (defer_verify, defer_smoke): the flags, or True for both while the planned chain (plan-deploy) still has
    steps to apply after this one, so verify and smoke run once, after the chain's last step."""
    rest = hosting.chain_pending(config)
    if rest:
        print(f"CHAIN: {', '.join(rest)} still to apply; verify and smoke run after the last of them")
    return args.defer_verify or bool(rest), args.defer_smoke or bool(rest)


def main(argv=None):
    """Parse the command line and run one hosting operation."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('operation', choices=['bootstrap', 'deploy', 'configure', 'web', 'up', 'down',
                                              'teardown-plan', 'stack-step', 'stack-inputs', 'approve'])
    parser.add_argument('--account', required=True)
    parser.add_argument('--region', help="Default: the environment data file's region (its one owner)")
    # Required: re-running the old default stack name by accident must be impossible.
    parser.add_argument('--stack', required=True)
    parser.add_argument('--environment', choices=sorted(environments().known()),
                        help='Named environment whose stack, identity and Region come from its data file')
    parser.add_argument('--bundle', type=Path, default=ROOT / 'build/console')
    parser.add_argument('--callback-origin')
    parser.add_argument('--identity-config', type=Path)
    parser.add_argument('--platform-config', type=Path, help='Reviewed non-secret allocation policy and approved adapter configuration')
    parser.add_argument('--assistant-region')
    # stack-step (demo live batch 1, runbook steps 6 to 14): one change set, executed only on the approved digest.
    parser.add_argument('--step', help='demo.toml [stack_steps] name')
    approval = parser.add_mutually_exclusive_group()
    approval.add_argument('--approved-digest', default='', help='Owner-approved sha256: Changes digest of this step')
    approval.add_argument('--approvals', type=Path, help='JSON map of step name to its owner-approved digest (up: a stack\'s step name is its name without aigp-)')
    parser.add_argument('--owner', action='store_true',
                        help='stack-step: run an executor = "owner" step (demo.toml) as the owner, with your own '
                             'credentials; host.py never picks a profile (T4.1)')
    parser.add_argument('--plan-only', action='store_true',
                        help='stack-step: plan the change set, run the pre-deploy check, delete the change set; '
                             'never execute (aigp_deploy plan)')
    parser.add_argument('--plan-report', type=Path, help='stack-step --plan-only: the JSON-lines file to append the row to')
    parser.add_argument('--digest', help="approve: the digest the STOP line printed (the step's latest plan)")
    parser.add_argument('--inputs', type=Path, help='JSON map of step name to its owner-supplied parameters (stack-inputs writes it)')
    parser.add_argument('--for-step', dest='step_inputs', action='append',
                        help='stack-inputs: derive only this step (repeatable); other steps keep their entries')
    parser.add_argument('--everything', action='store_true',
                        help='teardown-plan / down: the full teardown of the environment (every stack, leftover, '
                             'role, key and data; never the shared Cognito pool or its users). Plan only unless '
                             'down --everything --execute --confirm <environment>:<plan digest>')
    parser.add_argument('--execute', action='store_true', help='down --everything: run the saved reviewed plan')
    parser.add_argument('--confirm', help='down --everything --execute: <environment>:<plan digest> the plan printed')
    parser.add_argument('--calibrate', action='store_true',
                        help='deploy preflight: mark a simulated denial the role made successfully in CloudTrail (7 days) simulator_gap (read-only)')
    parser.add_argument('--defer-smoke', action='store_true',
                        help='up, stack-step: an intermediate step of a chain skips the post-deploy smoke '
                             '(wiring verify still runs); the last step runs it')
    parser.add_argument('--timings', action='store_true',
                        help='print one "TIMING <phase> <seconds> s" line per phase on stderr (live_runner.TIMINGS=1 does too)')
    parser.add_argument('--defer-verify', action='store_true',
                        help='up, stack-step: an intermediate step of a chain skips the post-deploy wiring verify '
                             '(its preflight still runs); the last step runs the full verify (DR35)')
    parser.add_argument('--deploy-role', choices=['live-check', 'owner'], default='live-check',
                        help="who deploys: the live-check role (default), or the owner (demo, owner decision 23 Dec: "
                             "the bootstrap's OperatorPrincipalArn with its own credentials; the live-check doctor is skipped)")
    parser.add_argument('--disable-rollback', action='store_true',
                        help='up, stack-step: execute change sets with rollback disabled (a failure stays in place to fix forward)')
    args = parser.parse_args(argv)
    if args.operation == 'approve':  # local files only: no AWS call, no heartbeat
        if not (args.environment and args.step and args.digest and args.approvals):
            parser.error('approve requires --environment, --step, --digest and --approvals (the STOP line prints them)')
        config = environment_config(args.environment)
        try:
            approve(config, args.step, args.digest, bundle=args.bundle, approvals=args.approvals,
                    environment=args.environment)
        except ValueError as refused:
            parser.error(str(refused))
        return
    heartbeat(args.operation)
    config = None
    if args.environment:
        config = environment_config(args.environment)
        args.region = args.region or config['region']
        expected = (config['account'], config['region'], config['stacks']['console'])
        if (args.account, args.region, args.stack) != expected:
            parser.error(f"--environment {args.environment} requires --account {expected[0]} --region {expected[1]} --stack {expected[2]}")
        if args.identity_config:
            parser.error('--environment takes its identity from the environment data file, not --identity-config')
    if not args.region:
        parser.error('--region is required without --environment')
    live_check = {'stack-step'}
    if args.operation in {'up', 'down', 'teardown-plan', 'stack-inputs', *live_check} \
            and not config:
        parser.error(f'{args.operation} requires --environment')
    if (args.execute or args.confirm) and not (args.operation == 'down' and args.everything):
        parser.error('--execute and --confirm belong to down --everything')
    if args.everything and args.operation not in {'down', 'teardown-plan'}:
        parser.error('--everything runs only with down or teardown-plan')
    if args.operation == 'up' and args.approved_digest:
        parser.error('up plans several stacks; pass --approvals (a JSON map of step name to approved digest)')
    if args.operation == 'stack-step' and not args.step:
        parser.error('stack-step requires --step')
    if args.owner:
        if args.operation != 'stack-step' or config['stack_steps'].get(args.step, {}).get('executor') != 'owner':
            parser.error('--owner runs only stack-step on an demo.toml step with executor = "owner"')
        # The live-check doctor, register refresh and caller check are that role's; require_owner checks the owner.
        live_check = live_check - {'stack-step'}
    if args.timings:
        os.environ[sibling_tool('live_runner').TIMINGS] = "1"  # live_runner.timed reads it; child tools inherit it
    refreshed = {}
    as_owner = args.deploy_role == 'owner'

    def refresh_session():
        """The register refresh runs only as the live-check role (read-only), also when the owner deploys: its
        profile, with the credentials resolved before refresh's write guard sees the AssumeRole."""
        if not as_owner:
            return boto3.Session(region_name=args.region)
        session = boto3.Session(profile_name=config['live_runner']['live_check_role'], region_name=args.region)
        session.get_credentials().get_frozen_credentials()
        return session
    if args.operation in {'up', *live_check} and not as_owner:
        # T1.1, before any AWS call (the refresh below makes some): the AWS config file and the credential chain.
        runner, timeout = sibling_tool('live_runner'), config['live_runner']['credential_timeout_seconds']
        print(f"CHECK {args.operation}: AWS config and credential chain, profile "
              f"{config['live_runner']['live_check_role']}, up to {timeout} s", flush=True)
        with timed("credentials"):
            runner.report(runner.credential_checks(config, environ=dict(os.environ), credential_error=runner.credential_error(
                boto3.Session(region_name=args.region), timeout)))
    if args.operation in live_check:
        # Before the live_runner preflight, which reads it too. Its own session: refresh refuses every write on it.
        with timed("register"):
            refreshed = refresh_before_preflight(config, args.environment, refresh_session())
    if args.operation in live_check and as_owner:
        sibling_tool('live_runner').install_guards(boto3.Session(region_name=args.region), config)
    elif args.operation in live_check:
        # Only the demo live-check role runs these; Admin and every other caller are refused (G16).
        runner = sibling_tool('live_runner')
        session = boto3.Session(region_name=args.region)
        runner.install_guards(session, config)
        identity = session.client('sts').get_caller_identity()
        with timed("preflight"):
            checks = doctor(runner, config, session, identity, args.environment)
        if args.operation in REBUILDS and not args.plan_only and [check.name for check in checks if not check.ok] == ["round"]:
            rebuild_round(ROOT / config['live_runner']['doctor']['bundle'], args.environment)  # only the pin is stale: a new round
            with timed("preflight"):
                checks = doctor(runner, config, session, identity, args.environment)
        runner.report(checks)
    hosting = Hosting(args.account, args.region, args.stack, args.bundle.resolve())
    hosting.disable_rollback = args.disable_rollback
    hosting.deploy_as_owner = as_owner
    if as_owner and args.operation in {'up', *live_check}:
        # --deploy-role owner: only the bootstrap's OperatorPrincipalArn (never another Admin session's role).
        caller = hosting.session.client('sts').get_caller_identity()['Arn']
        if principal_of(caller) != principal_of(hosting.owner_principal(config)):
            parser.error(f"--deploy-role owner runs only as {hosting.owner_principal(config)}, not {caller}")
    hosting.environment = args.environment
    hosting.calibrate = args.calibrate
    hosting.register_refresh = refreshed
    hosting.approvals_path = args.approvals.resolve() if args.approvals else None
    if config:
        # The wiring stages run in the preflight of every step whose stack they read, and again after it executes.
        hosting.wiring = sibling_tool('wiring_preflight')
        hosting.report_live_reads = report_live_reads(config)
    if args.operation in live_check or args.owner:
        sibling_tool('live_runner').install_guards(hosting.session, config)
    if args.operation == 'up':
        try:  # before up plans anything: a stale bundle is rebuilt (or stops) here, not after the identity pass
            try:
                hosting.check_bundle()
            except StaleBundle:
                rebuild_round(hosting.bundle, args.environment)
                hosting.check_bundle()
        except StaleBundle as stale:
            print(f"STOP: {stale}; rebuild the bundle: {sibling_tool('live_runner').rebuild_command(config)}")
            raise SystemExit(1) from None
        hosting.register_refresh = refresh_before_preflight(config, args.environment, refresh_session())
        try:
            hosting.up(config, json.loads(args.approvals.read_text()) if args.approvals else {})
        except AwaitingApproval as stop:
            print(stop)
            raise SystemExit(2) from None  # the batch stops here until the owner approves this digest
        defer_verify, defer_smoke = deferred(hosting, config, args)
        verify_or_exit(hosting, config, [config['stacks']['identity'], args.stack], defer_smoke,
                       defer_verify=defer_verify)
    elif args.everything:
        teardown = sibling_tool('environment_teardown')
        try:
            # down without --execute only plans too: a deletion needs --execute and the reviewed plan's digest.
            hosting.full_teardown(config, execute=args.execute, confirm=args.confirm)
        except teardown.TeardownRefused as refused:
            print(f"REFUSED: {refused}")
            raise SystemExit(1) from None
    elif args.operation == 'down':
        hosting.down(config)
    elif args.operation == 'teardown-plan':
        hosting.show_teardown_plan(config)
    elif args.operation == 'stack-inputs':
        if not args.inputs:
            parser.error('stack-inputs requires --inputs (the file stack-step reads)')
        hosting.stack_inputs(config, args.inputs, args.step_inputs)
    elif args.operation == 'stack-step':
        approved = json.loads(args.approvals.read_text()).get(args.step, '') if args.approvals else args.approved_digest
        hosting.owner, hosting.inputs_path = args.owner, args.inputs
        if args.plan_only:
            hosting.plan_report = args.plan_report or hosting.bundle / 'plan-report.jsonl'
            status = hosting.stack_step(config, args.step, approved_digest='', check_only=True,
                                        inputs=json.loads(args.inputs.read_text()) if args.inputs else None)
            raise SystemExit(0 if status in ('checked', 'unchanged', 'busy') else 1)
        status = hosting.stack_step(
            config, args.step, approved_digest=approved,
            inputs=json.loads(args.inputs.read_text()) if args.inputs else None)
        if status not in ('applied', 'unchanged'):
            raise SystemExit(2)  # the batch stops here until the owner approves this digest (or runs an owner step)
        if args.owner:  # the live-check role's next plan-deploy or step refreshes the register and verifies
            return
        step = config['stack_steps'][args.step]
        defer_verify, defer_smoke = deferred(hosting, config, args)
        verify_or_exit(hosting, config, [step['stack']], defer_smoke, window=bool(step.get('window')),
                       defer_verify=defer_verify)
    else:
        getattr(hosting, args.operation.replace('-', '_'))()


if __name__ == '__main__':
    main()
