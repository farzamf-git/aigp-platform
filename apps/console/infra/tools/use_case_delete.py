"""Delete one use case fully, so its journey can run again from a clean state (``aigp_deploy delete-use-case``).

Plan first. ``plan`` reads AWS and the Console's state and lists everything the use case owns, in delete order:

1. its Cedar policies (the ``aigp_usecase_<id>_`` prefix, and Execute forbids naming its client) and its client's
   entries in the Gateway rate limits (a limit left empty is deleted with them);
1b. its own application inference profile slots in the model routes stack (``Route<N>UseCase<M>`` holding its ID):
   one routes-stack update empties them, which deletes its profiles and takes them off their route targets (the
   routes stay, and the slots are free for the next use case);
2. every stack tagged ``aigp:use-case-ref=<ref>`` (its Runtime, Gateway target, knowledge base, log deliveries), then
   what those stacks retain (bucket objects and versions, the bucket, the use-case key: scheduled for deletion);
3. the Runtime's own log groups and any other resource carrying the tag;
4. the Cognito app client the printed command created (only the record's client, only when its name is the printed
   one; anything else in the shared pool is never in the plan);
5. the AppConfig hosted versions whose content names the use case (except the one a profile's current deployment
   serves: it is kept and listed as left), and its Build bundle (every version of
   ``native/<id>/`` in the Console's bundle bucket);
6. the Console records: candidates, Build evidence, settings changes, approvals, the use-case record versions and their scopes.

It never plans the shared pool, the Gateway, the policy engine or another use case's resource. ``execute`` asks for
the use-case ref typed back, deletes in order with the existing teardown handlers (environment_teardown.TYPES), reads
each item back, stops at the first failure (no retry), and appends one ``use-case.delete`` record to the use case's
audit chain, which is kept. boto3 is imported lazily; every client comes from ``clients(service)``.
"""
from __future__ import annotations

import hashlib
import json
import time
from collections.abc import Callable
from typing import Any

from aigp_console_api import native_model_routes
from aigp_console_api.gateway_binding import GatewayRecord
from aigp_console_api.native_deploy import caller_name
from aigp_console_api.onboarding.use_case_binding import USE_CASE_TAG
from apps.console.infra.tools import environment_teardown as teardown
from apps.console.infra.tools import environments, wiring_preflight

TAG = USE_CASE_TAG
FORBID_PREFIX = "aigp_forbid_"
# Types a use case never owns: a tagged one of these refuses the whole plan.
SHARED_TYPES = frozenset({"AWS::Cognito::UserPool", "AWS::Cognito::UserPoolDomain", "AWS::BedrockAgentCore::Gateway",
                          "AWS::BedrockAgentCore::PolicyEngine"})
RETAINED_TYPES = {"AWS::S3::Bucket", "AWS::KMS::Key", "AWS::Logs::LogGroup"}
CONSOLE_RANK, APPCONFIG_RANK, RATE_RANK, ROUTE_SLOT_RANK = 100, 78, 14, 30
ROUTE_SLOT = "AIGP::ModelRoutes::UseCaseSlot"


class DeleteRefused(ValueError):
    """The plan or the run stopped; the reason says what, and nothing after it ran."""


def _item(rank: int, kind: str, ident: str, why: str, **extra) -> dict:
    return {"rank": rank, "type": kind, "id": ident, "why": why, **extra}


# --- the kinds environment_teardown.TYPES has no handler for -------------------------------------------------------

def _rate_entries(clients, item) -> list:
    limit = clients("bedrock-agentcore-control").get_gateway_rate_limit(gatewayIdentifier=item["parent"],
                                                                         rateLimitId=item["id"])
    return limit.get("entries") or []


def _mine(entry: dict, client_id: str) -> bool:
    return client_id in (entry.get("dimensions") or {}).values()


def _rate_state(clients, item):
    try:
        entries = _rate_entries(clients, item)
    except Exception as error:
        if teardown._code(error) in teardown.MISSING:
            return "gone"
        raise
    return "present" if any(_mine(entry, item["client"]) for entry in entries) else "gone"


def _rate_delete(clients, item, _settings):
    control = clients("bedrock-agentcore-control")
    rest = [entry for entry in _rate_entries(clients, item) if not _mine(entry, item["client"])]
    if rest:
        control.update_gateway_rate_limit(gatewayIdentifier=item["parent"], rateLimitId=item["id"], entries=rest)
    else:  # UpdateGatewayRateLimit refuses an empty entries list; the settings run creates the limit again
        control.delete_gateway_rate_limit(gatewayIdentifier=item["parent"], rateLimitId=item["id"])


def _version_parts(item):
    application, profile, version = item["id"].split("/")
    return {"ApplicationId": application, "ConfigurationProfileId": profile, "VersionNumber": int(version)}


def _console_state(state):
    def check(_clients, item):
        kind, key = item["id"].split(" ", 1)
        return "present" if any(found == key for found in getattr(state, kind)) else "gone"

    def delete(_clients, item, _settings):
        kind, key = item["id"].split(" ", 1)
        del getattr(state, kind)[key]
    return {"state": check, "delete": delete}


def _bundle_parts(item):
    bucket, _, prefix = item["id"].partition("/")
    return bucket, prefix


def _bundle_versions(clients, item) -> list[dict]:
    bucket, prefix = _bundle_parts(item)
    found = []
    for page in clients("s3").get_paginator("list_object_versions").paginate(Bucket=bucket, Prefix=prefix):
        found += [{"Key": v["Key"], "VersionId": v["VersionId"]}
                  for v in (*page.get("Versions", ()), *page.get("DeleteMarkers", ()))]
    return found


def _bundle_delete(clients, item, _settings):
    bucket, versions = _bundle_parts(item)[0], _bundle_versions(clients, item)
    for start in range(0, len(versions), 1000):
        clients("s3").delete_objects(Bucket=bucket, Delete={"Objects": versions[start:start + 1000], "Quiet": True})


def _slot_state(clients, item):
    """present while the slot holds the use case or the routes stack is still updating (its profile not yet gone)."""
    stack = clients("cloudformation").describe_stacks(StackName=item["config"]["stack_name"])["Stacks"][0]
    held = native_model_routes.use_case_id(item["use_case"]) == next(
        (p.get("ParameterValue", "") for p in stack.get("Parameters") or () if p["ParameterKey"] == item["slot"]), "")
    return "present" if held or stack["StackStatus"].endswith(native_model_routes.BUSY) else "gone"


def _slot_delete(clients, item, _settings):
    try:
        native_model_routes.release(clients("cloudformation"), item["config"], item["use_case"])
    except native_model_routes.RouteRefused as error:
        raise DeleteRefused(str(error)) from error


def _bucket_state(clients, item):
    # HeadBucket answers a bare "404" for a deleted bucket (no NoSuchBucket code): that is gone, not an error.
    try:
        clients("s3").head_bucket(Bucket=item["id"])
    except Exception as error:
        if teardown._code(error) in {"404", "NoSuchBucket"}:
            return "gone"
        raise
    return "present"


def handlers(state) -> dict:
    return {**teardown.TYPES,
            "AWS::S3::Bucket": {**teardown.TYPES["AWS::S3::Bucket"], "state": _bucket_state},
            "AIGP::Gateway::RateEntries": {"state": _rate_state, "delete": _rate_delete},
            "AIGP::AppConfig::HostedVersion": {
                "state": lambda c, i: teardown._present(teardown._gone(
                    lambda: c("appconfig").get_hosted_configuration_version(**_version_parts(i)))),
                "delete": lambda c, i, s: c("appconfig").delete_hosted_configuration_version(**_version_parts(i))},
            "AIGP::Console::Record": _console_state(state),
            ROUTE_SLOT: {"state": _slot_state, "delete": _slot_delete},
            "AIGP::S3::BundleObjects": {"state": lambda c, i: "present" if _bundle_versions(c, i) else "gone",
                                        "delete": _bundle_delete}}


# --- the plan --------------------------------------------------------------------------------------------------------

def hosted_settings(clients, console_stack: str) -> dict:
    """The Console API's hosted settings (the Gateway, the policy engine, the AppConfig settings route)."""
    value = clients("ssm").get_parameter(Name=f"/aigp/console/{console_stack}/agents")["Parameter"]["Value"]
    return json.loads(value)


def bundle_bucket_of(clients, console_stack: str) -> str:
    """The Console API's AIGP_NATIVE_BUNDLE_BUCKET (a function environment value, not a hosted setting)."""
    try:
        variables = (clients("lambda").get_function_configuration(FunctionName=f"{console_stack}-api")
                     .get("Environment") or {}).get("Variables") or {}
    except Exception as error:
        if teardown._code(error) in teardown.MISSING:
            return ""
        raise
    return variables.get("AIGP_NATIVE_BUNDLE_BUCKET", "")


def gateway_and_engine(clients, settings: dict, environment: str) -> tuple[str, str]:
    """(Gateway id, engine id) from the active Gateway record (``[gateway] active_parameter``); a Console from before
    the record keeps them in its hosted settings, read only while the record parameter does not exist."""
    name = environments.load(environment)["gateway"]["active_parameter"]
    try:
        raw = clients("ssm").get_parameter(Name=name)["Parameter"]["Value"]
    except Exception as error:
        if teardown._code(error) != "ParameterNotFound":
            raise
        print(f"  {name} does not exist yet: the Gateway and engine come from the Console's hosted settings")
        return settings["AIGP_HUB_GATEWAY_ID"], settings["AIGP_POLICY_ENGINE"].split()[-1].rsplit("/", 1)[-1]
    record = GatewayRecord.parse(raw)
    return record.gateway_id, record.policy_engine_id


def _tagged_stacks(cfn, ref: str) -> list[dict]:
    return [stack for page in cfn.get_paginator("describe_stacks").paginate() for stack in page["Stacks"]
            if any(tag["Key"] == TAG and tag["Value"] == ref for tag in stack.get("Tags", ()))
            and stack["StackStatus"] != "DELETE_COMPLETE"]


def plan(clients: Callable[[str], Any], state, *, use_case_ref: str, console_stack: str, pool_id: str,
         environment: str) -> dict:
    """Every item the use case owns, in delete order; ``refused`` names anything that blocks the plan."""
    use_case_id = use_case_ref.removeprefix("use-case:")
    items, refused, left = [], [], []
    settings = hosted_settings(clients, console_stack)
    gateway_id, engine_id = gateway_and_engine(clients, settings, environment)
    versions = sorted((item for item in state.use_case_versions.values() if item.use_case.id == use_case_id),
                      key=lambda item: item.version)
    record = state.use_cases.get(use_case_id) or (versions[-1] if versions else None)
    client_id = record.use_case.gateway_client_id if record else None
    application_ref = record.use_case.application_ref if record else f"application:{use_case_id}"

    # 1. Cedar policies and the client's rate entries: traffic stops first.
    control = clients("bedrock-agentcore-control")
    prefix = f"aigp_usecase_{use_case_id.replace('-', '_')}_"
    for policy in teardown._pages(control, "list_policies", "policies", policyEngineId=engine_id):
        statement = ((policy.get("definition") or {}).get("cedar") or {}).get("statement", "")
        if policy["name"].startswith(prefix) or (policy["name"].startswith(FORBID_PREFIX) and client_id
                                                 and f'"{client_id}"' in statement):
            items.append(_item(13, "AWS::BedrockAgentCore::Policy", policy["policyId"], f"Cedar {policy['name']}",
                               parent=engine_id))
    if client_id:
        for limit in teardown._pages(control, "list_gateway_rate_limits", "rateLimits", gatewayIdentifier=gateway_id):
            if any(_mine(entry, client_id) for entry in limit.get("entries") or ()):
                items.append(_item(RATE_RANK, "AIGP::Gateway::RateEntries", limit["rateLimitId"],
                                   f"the entries of client {client_id}", parent=gateway_id, client=client_id))

    # 1b. Its own profile slots in the model routes stack (the routes and the other use cases' slots stay).
    route_profiles = set()
    routes_config = settings.get("AIGP_MODEL_ROUTES")
    routes_config = json.loads(routes_config) if isinstance(routes_config, str) else routes_config
    if routes_config:
        routes_stack = clients("cloudformation").describe_stacks(StackName=routes_config["stack_name"])["Stacks"][0]
        outputs = {item["OutputKey"]: item["OutputValue"] for item in routes_stack.get("Outputs") or ()}
        for slot in native_model_routes.held_slots(clients("cloudformation"), routes_config, use_case_ref):
            items.append(_item(ROUTE_SLOT_RANK, ROUTE_SLOT, f"{routes_config['stack_name']}/{slot}",
                               "its own profile on the model route", config=routes_config, slot=slot,
                               use_case=use_case_ref))
            route_profiles.add(outputs.get(f"{slot}ProfileArn"))

    # 2. Its stacks, then what they retain; the Runtime's own log groups.
    cfn, logs = clients("cloudformation"), clients("logs")
    stacks = _tagged_stacks(cfn, use_case_ref)
    owned = set()
    for stack in stacks:
        name = stack["StackName"]
        resources = teardown._pages(cfn, "list_stack_resources", "StackResourceSummaries", StackName=name)
        owned.update(item.get("PhysicalResourceId") for item in resources)
        items.append(_item(40, "AWS::CloudFormation::Stack", name, "the use case's stack"))
        retained = teardown._stack_retained(teardown._template(cfn, name))
        for resource in resources:
            physical, kind = resource.get("PhysicalResourceId"), resource["ResourceType"]
            if resource["LogicalResourceId"] in retained and physical:
                if kind in RETAINED_TYPES:
                    items.append(_item(teardown.TYPES[kind]["rank"], kind, physical, f"retained by {name}"))
                else:
                    left.append(f"{kind} {physical} (retained by {name}): no delete handler, left for the owner")
            if kind == "AWS::BedrockAgentCore::Runtime" and physical:
                runtime_id = physical.rsplit("/", 1)[-1]
                for group in teardown._pages(logs, "describe_log_groups", "logGroups",
                                             logGroupNamePrefix=f"/aws/bedrock-agentcore/runtimes/{runtime_id}"):
                    items.append(_item(70, "AWS::Logs::LogGroup", group["logGroupName"], f"logs of {runtime_id}"))

    # 3. Anything else carrying the tag (listed by the tagging API).
    tagging = clients("resourcegroupstaggingapi")
    for resource in teardown._pages(tagging, "get_resources", "ResourceTagMappingList",
                                    TagFilters=[{"Key": TAG, "Values": [use_case_ref]}]):
        if resource["ResourceARN"] in route_profiles:  # the routes stack's resource: its slot item deletes it
            continue
        typed = teardown.arn_type(resource["ResourceARN"])
        if typed is None:
            left.append(f"{resource['ResourceARN']}: tagged, type not classified, left for the owner")
            continue
        kind, ident = typed
        if kind in SHARED_TYPES:
            refused.append(f"{kind} {ident} carries {TAG}={use_case_ref} but is shared: fix its tag first")
        elif ident not in owned and kind in teardown.TYPES:
            items.append(_item(teardown.TYPES[kind]["rank"], kind, ident, "tagged with the use case"))

    # 4. The Gateway caller client the printed command created (by its recorded ID and printed name only).
    if client_id:
        try:
            name = clients("cognito-idp").describe_user_pool_client(UserPoolId=pool_id, ClientId=client_id)[
                "UserPoolClient"]["ClientName"]
        except Exception as error:
            if teardown._code(error) not in teardown.MISSING:
                raise
            name = None
        if name == caller_name(use_case_id, environment):
            items.append(_item(75, "AWS::Cognito::UserPoolClient", f"{pool_id}/{client_id}", f"app client {name}"))
        elif name is not None:
            left.append(f"app client {client_id} is named {name}, not the printed {caller_name(use_case_id, environment)}:"
                        " left for the owner")
    # 4b. The Token Vault credential provider the same printed command created for the agent (named as the client).
    provider = {"type": "AWS::BedrockAgentCore::OAuth2CredentialProvider", "id": caller_name(use_case_id, environment)}
    if teardown.TYPES[provider["type"]]["state"](clients, provider) == "present":
        items.append(_item(teardown.TYPES[provider["type"]]["rank"], provider["type"], provider["id"],
                           "the agent's Token Vault provider for its caller client"))

    # 5. AppConfig hosted versions whose content names the use case.
    appconfig_route = settings.get("AIGP_SETTINGS_APPCONFIG") or {}
    appconfig_route = json.loads(appconfig_route) if isinstance(appconfig_route, str) else appconfig_route
    appconfig = clients("appconfig")
    for key in ("settings_profile_id", "effective_profile_id", "flags_profile_id"):
        profile = appconfig_route.get(key)
        if not profile:
            continue
        application = appconfig_route["application_id"]
        # The version the profile's current deployment serves stays: deleting it leaves the deployment NotFound.
        current = wiring_preflight.latest_deployment(appconfig, application, appconfig_route["environment_id"],
                                                     profile) if appconfig_route.get("environment_id") else None
        served = str((current or {}).get("ConfigurationVersion", ""))
        for version in teardown._pages(appconfig, "list_hosted_configuration_versions", "Items",
                                       ApplicationId=application, ConfigurationProfileId=profile):
            number = version["VersionNumber"]
            content = appconfig.get_hosted_configuration_version(ApplicationId=application,
                                                                 ConfigurationProfileId=profile,
                                                                 VersionNumber=number)["Content"].read()
            try:
                named = json.loads(content).get("use_case_ref")
            except (ValueError, AttributeError):  # not one use case's document: never planned
                named = None
            if named == use_case_ref and str(number) == served:
                left.append(f"{key} version {number}: the current deployment serves it, kept")
            elif named == use_case_ref:
                items.append(_item(APPCONFIG_RANK, "AIGP::AppConfig::HostedVersion",
                                   f"{application}/{profile}/{number}", f"{key} version {number}"))

    # 5b. The use case's Build bundle (code zip and documents) in the Console's bundle bucket, every version.
    bundle_bucket = settings.get("AIGP_NATIVE_BUNDLE_BUCKET") or bundle_bucket_of(clients, console_stack)
    if bundle_bucket:
        bundle = _item(CONSOLE_RANK - 1, "AIGP::S3::BundleObjects", f"{bundle_bucket}/native/{use_case_id}/",
                       "the Build bundle (code zip, documents)")
        if _bundle_versions(clients, bundle):
            items.append(bundle)

    # 6. The Console records (the audit chain stays; execute appends the deletion record).
    def records(kind: str, keep: Callable[[str, Any], bool], why: str):
        mapping = getattr(state, kind)
        for key in [key for key in mapping if keep(key, mapping[key])]:
            items.append(_item(CONSOLE_RANK, "AIGP::Console::Record", f"{kind} {key}", why))

    records("native_candidates", lambda _key, item: item.settings_artifact.use_case_ref == use_case_ref, "candidate")
    records("native_approvals", lambda _key, item: item.use_case_ref == use_case_ref, "approval")
    records("native_evidence", lambda _key, item: item.use_case_ref == use_case_ref, "Build evidence")
    records("settings_changes", lambda _key, item: item.use_case_ref == use_case_ref, "settings change")
    records("use_cases", lambda key, _item: key == use_case_id, "use-case record (head)")
    records("use_case_versions", lambda _key, item: item.use_case.id == use_case_id, "use-case record version")
    records("binding_plans", lambda key, _item: key == use_case_id, "binding plan")
    records("scopes", lambda _key, item: application_ref in (item.safe_ref, item.parent_ref), "scope")

    ordered = sorted(items, key=lambda item: (item["rank"], item["type"], item["id"]))
    body = {"use_case_ref": use_case_ref, "delete": ordered, "left": sorted(left), "refused": refused}
    digest = "sha256:" + hashlib.sha256(json.dumps(body, sort_keys=True).encode()).hexdigest()
    return {**body, "digest": digest}


def plan_text(found: dict) -> str:
    lines = [f"Delete plan for {found['use_case_ref']} ({found['digest']}): {len(found['delete'])} items"]
    lines += [f"  {index:>3}. {item['type']} {item['id']} ({item['why']})"
              for index, item in enumerate(found["delete"], start=1)]
    lines += [f"  LEFT {line}" for line in found["left"]] + [f"  REFUSED {line}" for line in found["refused"]]
    return "\n".join(lines)


def execute(found: dict, clients: Callable[[str], Any], state, *, values: dict, actor: str,
            sleep: Callable[[float], None] = time.sleep) -> list[str]:
    """Delete in plan order and read each back; stop at the first failure; append the audit record at the end."""
    from aigp_console_api import audit_chain

    if found["refused"]:
        raise DeleteRefused("the plan is refused: " + "; ".join(found["refused"]))
    table, done = handlers(state), []
    for item in found["delete"]:
        handler, label = table[item["type"]], f"{item['type']} {item['id']}"
        if handler["state"](clients, item) in {"gone", "pending-deletion"}:
            done.append(f"already gone {label}")
            continue
        try:
            handler["delete"](clients, item, values)
        except Exception as error:  # verbatim, then stop: no retry
            raise DeleteRefused(f"{label} failed: {type(error).__name__}: {error}; nothing after it ran") from error
        after = "present"
        for _attempt in range(values["readback_attempts"]):
            after = handler["state"](clients, item)
            if after != "present":
                break
            sleep(values["readback_delay_seconds"])
        if after == "present":
            raise DeleteRefused(f"{label} still exists after its delete; stopped (no retry)")
        done.append(f"{after} {label}")
    audit_chain.append(state, scope_ref=found["use_case_ref"], action="use-case.delete",
                       subject_ref=found["use_case_ref"], actor_ref=actor,
                       payload={"plan_digest": found["digest"], "deleted": done, "left": found["left"]})
    return done


__all__ = ["DeleteRefused", "execute", "handlers", "plan", "plan_text"]
