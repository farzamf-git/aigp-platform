"""Full teardown of one environment: every stack, leftover and service object it created (``host.py down --everything``).

Plan first, always. ``plan`` reads AWS (CloudFormation, the tagging API, AgentCore, SSM and a few describes) and the
live-state register, and writes one plan file: every resource with its type, owner stack, the data it holds, the
delete action, and what the tool keeps, leaves to the owner or cannot classify. ``execute`` runs that exact reviewed
plan only with ``--confirm <environment>:<plan digest>``: it asserts the account and Region of the environment data
file, deletes in plan order (dependents first: Gateway targets before the Gateway, Runtimes before roles, stacks
before what they retain, KMS keys last), reads every deletion back, writes a receipt per deletion and stops at the
first failure (no retries). A re-run of the same plan skips what is already gone.

What it never deletes (owner decision 2026-12-22 14:31): the shared Cognito user pool, its domain and its users.
Anything the do-not-delete list holds that is not this environment's own (shared with other demos) is DECIDE: the
owner decides, this tool never deletes it. Untagged look-alikes (named like the environment, no tag, no stack) are
REVIEW: listed, never deleted. Protections (termination protection, DynamoDB deletion protection, S3 Object Lock,
an IAM policy attached outside the plan) make an item BLOCKED: execute refuses the whole plan until the owner
clears them and plans again. This tool never turns a protection off.

Every AWS client comes from ``clients(service)``; importing this module or building a plan from fakes makes no call.
"""
from __future__ import annotations

import fnmatch
import json
import time
from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

from apps.console.infra.tools import sibling_tool

SCHEMA = "aigp.environment-teardown-plan.v1"
DELETE, KEEP, DECIDE, BLOCKED, REVIEW, WITH_PARENT, EXPIRES = (
    "delete", "keep", "decide", "blocked", "review", "with-parent", "expires")
OWNER_DECISION = "owner decision 2026-12-22 14:31: the shared Cognito user pool and its existing users stay"
NEVER_DELETED = frozenset({"AWS::Cognito::UserPool", "AWS::Cognito::UserPoolDomain", "AWS::Cognito::UserPoolUser"})

# Error codes that mean "not there" on a describe (readback) call.
MISSING = frozenset({
    "ResourceNotFoundException", "NoSuchEntity", "NoSuchBucket", "ParameterNotFound", "NotFoundException",
    "RepositoryNotFoundException", "AWS.SimpleQueueService.NonExistentQueue", "QueueDoesNotExist",
    "StateMachineDoesNotExist", "TrailNotFoundException", "NotFound", "NoSuchKey"})


class TeardownRefused(ValueError):
    """The plan or the caller does not allow this teardown; nothing was deleted by the refusing check."""


def _code(error: Exception) -> str:
    return getattr(error, "response", {}).get("Error", {}).get("Code", "")


def _gone(call: Callable[[], Any]) -> bool:
    """True when the describe call says the resource does not exist."""
    try:
        call()
    except Exception as error:  # botocore ClientError; fakes raise the same shape
        if _code(error) in MISSING or "does not exist" in str(error):
            return True
        raise
    return False


def _pages(client, operation: str, key: str, **kwargs) -> list:
    """Every item of a paged list call (nextToken, NextToken or PaginationToken)."""
    items = []
    while True:
        page = getattr(client, operation)(**kwargs)
        items += page.get(key, [])
        name = next((name for name in ("nextToken", "NextToken", "PaginationToken") if page.get(name)), None)
        if name is None:
            return items
        kwargs[name] = page[name]


# ---------------------------------------------------------------------------------------------------------------
# Resource types: order rank, readback (state) and delete. ``state`` returns "present", "gone" or "pending-deletion".
# Ranks: AgentCore children and leftovers first, then budget actions, then stacks (topological inside), then what the
# stacks retain and every other leftover, IAM after its users, KMS last.
# ---------------------------------------------------------------------------------------------------------------

def _ac(clients):
    return clients("bedrock-agentcore-control")


def _reg(clients):
    """The GA Agent Registry is its own service (agent-registry-control), not bedrock-agentcore-control."""
    return clients("agent-registry-control")


def _short(value: str) -> str:
    """An ID from an ARN or a physical ID (the last path segment)."""
    return value.rsplit("/", 1)[-1]


def _present(gone: bool) -> str:
    return "gone" if gone else "present"


def _stack_state(clients, item):
    try:
        stacks = clients("cloudformation").describe_stacks(StackName=item["id"])["Stacks"]
    except Exception as error:
        if "does not exist" in str(error):
            return "gone"
        raise
    return "gone" if not stacks or stacks[0]["StackStatus"] == "DELETE_COMPLETE" else "present"


def _stack_delete(clients, item, settings):
    cfn = clients("cloudformation")
    cfn.delete_stack(StackName=item["id"], **({"RoleARN": item["role_arn"]} if item.get("role_arn") else {}))
    cfn.get_waiter("stack_delete_complete").wait(StackName=item["id"], WaiterConfig={
        "Delay": settings["stack_wait_delay_seconds"], "MaxAttempts": settings["stack_wait_attempts"]})


def _empty_bucket(s3, bucket):
    for page in s3.get_paginator("list_object_versions").paginate(Bucket=bucket):
        objects = [{"Key": item["Key"], "VersionId": item["VersionId"]}
                   for item in (*page.get("Versions", ()), *page.get("DeleteMarkers", ()))]
        for start in range(0, len(objects), 1000):
            s3.delete_objects(Bucket=bucket, Delete={"Objects": objects[start:start + 1000], "Quiet": True})


def _bucket_objects_state(clients, item):
    page = clients("s3").list_object_versions(Bucket=item["id"], MaxKeys=1)
    return "present" if page.get("Versions") or page.get("DeleteMarkers") else "gone"


def _role_delete(clients, item, _settings):
    iam, name = clients("iam"), _short(item["id"])
    for policy in _pages(iam, "list_attached_role_policies", "AttachedPolicies", RoleName=name):
        iam.detach_role_policy(RoleName=name, PolicyArn=policy["PolicyArn"])
    for policy in _pages(iam, "list_role_policies", "PolicyNames", RoleName=name):
        iam.delete_role_policy(RoleName=name, PolicyName=policy)
    for profile in _pages(iam, "list_instance_profiles_for_role", "InstanceProfiles", RoleName=name):
        iam.remove_role_from_instance_profile(InstanceProfileName=profile["InstanceProfileName"], RoleName=name)
    iam.delete_role(RoleName=name)


def _policy_delete(clients, item, _settings):
    iam = clients("iam")
    for version in iam.list_policy_versions(PolicyArn=item["id"])["Versions"]:
        if not version["IsDefaultVersion"]:
            iam.delete_policy_version(PolicyArn=item["id"], VersionId=version["VersionId"])
    iam.delete_policy(PolicyArn=item["id"])  # attached anywhere: DeleteConflict stops the run (never detached here)


def _queue_url(clients, item):
    return item["id"] if item["id"].startswith("https://") else \
        clients("sqs").get_queue_url(QueueName=_short(item["id"].replace(":", "/")))["QueueUrl"]


def _rule_parts(item):
    bus, _, name = item["id"].rpartition("|")
    return {"Name": name, **({"EventBusName": bus} if bus else {})}


def _rule_delete(clients, item, _settings):
    events, parts = clients("events"), _rule_parts(item)
    targets = [target["Id"] for target in _pages(events, "list_targets_by_rule", "Targets", Rule=parts["Name"],
                                                 **({"EventBusName": parts["EventBusName"]} if "EventBusName" in parts else {}))]
    if targets:
        events.remove_targets(Rule=parts["Name"], Ids=targets, **{k: v for k, v in parts.items() if k != "Name"})
    events.delete_rule(**parts)


def _appconfig_delete(clients, item, _settings):
    appconfig, app = clients("appconfig"), item["id"]
    for environment in _pages(appconfig, "list_environments", "Items", ApplicationId=app):
        appconfig.delete_environment(ApplicationId=app, EnvironmentId=environment["Id"])
    for profile in _pages(appconfig, "list_configuration_profiles", "Items", ApplicationId=app):
        for version in _pages(appconfig, "list_hosted_configuration_versions", "Items", ApplicationId=app,
                              ConfigurationProfileId=profile["Id"]):
            appconfig.delete_hosted_configuration_version(ApplicationId=app, ConfigurationProfileId=profile["Id"],
                                                          VersionNumber=version["VersionNumber"])
        appconfig.delete_configuration_profile(ApplicationId=app, ConfigurationProfileId=profile["Id"])
    appconfig.delete_application(ApplicationId=app)


def _key_state(clients, item):
    try:
        state = clients("kms").describe_key(KeyId=item["id"])["KeyMetadata"]["KeyState"]
    except Exception as error:
        if _code(error) in MISSING:
            return "gone"
        raise
    return "pending-deletion" if state in {"PendingDeletion", "PendingReplicaDeletion"} else "present"


def _secret_state(clients, item):
    try:
        secret = clients("secretsmanager").describe_secret(SecretId=item["id"])
    except Exception as error:
        if _code(error) in MISSING:
            return "gone"
        raise
    return "pending-deletion" if secret.get("DeletedDate") else "present"


def _budget_action(clients, item):
    account, budget, action = item["id"].split("|")
    return {"AccountId": account, "BudgetName": budget, "ActionId": action}


def _alarm_state(clients, item):
    return "present" if clients("cloudwatch").describe_alarms(AlarmNames=[item["id"]])["MetricAlarms"] else "gone"


def _pool(item):
    pool, _, name = item["id"].partition("/")
    return pool, name


TYPES: dict[str, dict] = {
    "AWS::BedrockAgentCore::GatewayTarget": {"rank": 10, "state": lambda c, i: _present(_gone(lambda: _ac(c).get_gateway_target(
        gatewayIdentifier=i["parent"], targetId=_short(i["id"])))), "delete": lambda c, i, s: _ac(c).delete_gateway_target(
        gatewayIdentifier=i["parent"], targetId=_short(i["id"]))},
    "AWS::BedrockAgentCore::RuntimeEndpoint": {"rank": 11, "state": lambda c, i: _present(_gone(lambda: _ac(c).get_agent_runtime_endpoint(
        agentRuntimeId=i["parent"], endpointName=_short(i["id"])))), "delete": lambda c, i, s: _ac(c).delete_agent_runtime_endpoint(
        agentRuntimeId=i["parent"], endpointName=_short(i["id"]))},
    "AWS::BedrockAgentCore::RegistryRecord": {"rank": 12, "state": lambda c, i: _present(_gone(lambda: _reg(c).get_registry_record(
        registryId=i["parent"], recordId=_short(i["id"])))), "delete": lambda c, i, s: _reg(c).delete_registry_record(
        registryId=i["parent"], recordId=_short(i["id"]))},
    "AWS::BedrockAgentCore::Policy": {"rank": 13, "state": lambda c, i: _present(_gone(lambda: _ac(c).get_policy(
        policyEngineId=i["parent"], policyId=_short(i["id"])))), "delete": lambda c, i, s: _ac(c).delete_policy(
        policyEngineId=i["parent"], policyId=_short(i["id"]))},
    "AWS::BedrockAgentCore::Gateway": {"rank": 20, "state": lambda c, i: _present(_gone(lambda: _ac(c).get_gateway(
        gatewayIdentifier=_short(i["id"])))), "delete": lambda c, i, s: _ac(c).delete_gateway(gatewayIdentifier=_short(i["id"]))},
    "AWS::BedrockAgentCore::Runtime": {"rank": 21, "state": lambda c, i: _present(_gone(lambda: _ac(c).get_agent_runtime(
        agentRuntimeId=_short(i["id"])))), "delete": lambda c, i, s: _ac(c).delete_agent_runtime(agentRuntimeId=_short(i["id"]))},
    "AWS::BedrockAgentCore::Memory": {"rank": 22, "state": lambda c, i: _present(_gone(lambda: _ac(c).get_memory(
        memoryId=_short(i["id"])))), "delete": lambda c, i, s: _ac(c).delete_memory(memoryId=_short(i["id"]))},
    "AWS::BedrockAgentCore::PolicyEngine": {"rank": 23, "state": lambda c, i: _present(_gone(lambda: _ac(c).get_policy_engine(
        policyEngineId=_short(i["id"])))), "delete": lambda c, i, s: _ac(c).delete_policy_engine(policyEngineId=_short(i["id"]))},
    "AWS::BedrockAgentCore::Registry": {"rank": 24, "state": lambda c, i: _present(_gone(lambda: _reg(c).get_registry(
        registryId=_short(i["id"])))), "delete": lambda c, i, s: _reg(c).delete_registry(registryId=_short(i["id"]))},
    "AWS::BedrockAgentCore::OAuth2CredentialProvider": {"rank": 25, "state": lambda c, i: _present(_gone(
        lambda: _ac(c).get_oauth2_credential_provider(name=_short(i["id"])))),
        "delete": lambda c, i, s: _ac(c).delete_oauth2_credential_provider(name=_short(i["id"]))},
    "AWS::BedrockAgentCore::ApiKeyCredentialProvider": {"rank": 25, "state": lambda c, i: _present(_gone(
        lambda: _ac(c).get_api_key_credential_provider(name=_short(i["id"])))),
        "delete": lambda c, i, s: _ac(c).delete_api_key_credential_provider(name=_short(i["id"]))},
    "AWS::BedrockAgentCore::WorkloadIdentity": {"rank": 26, "state": lambda c, i: _present(_gone(
        lambda: _ac(c).get_workload_identity(name=_short(i["id"])))),
        "delete": lambda c, i, s: _ac(c).delete_workload_identity(name=_short(i["id"]))},
    "AWS::Budgets::BudgetsAction": {"rank": 30, "state": lambda c, i: _present(_gone(
        lambda: c("budgets").describe_budget_action(**_budget_action(c, i)))),
        "delete": lambda c, i, s: c("budgets").delete_budget_action(**_budget_action(c, i))},
    # Stack-held buckets are emptied (every version and delete marker) just before the stacks go.
    "AIGP::S3::BucketObjects": {"rank": 35, "state": _bucket_objects_state,
                                "delete": lambda c, i, s: _empty_bucket(c("s3"), i["id"])},
    "AWS::CloudFormation::Stack": {"rank": 40, "state": _stack_state, "delete": _stack_delete},
    "AWS::Budgets::Budget": {"rank": 50, "state": lambda c, i: _present(_gone(lambda: c("budgets").describe_budget(
        AccountId=i["account"], BudgetName=i["id"]))), "delete": lambda c, i, s: c("budgets").delete_budget(
        AccountId=i["account"], BudgetName=i["id"])},
    "AWS::CloudWatch::Alarm": {"rank": 50, "state": _alarm_state,
                               "delete": lambda c, i, s: c("cloudwatch").delete_alarms(AlarmNames=[i["id"]])},
    "AWS::Events::Rule": {"rank": 50, "state": lambda c, i: _present(_gone(lambda: c("events").describe_rule(
        **_rule_parts(i)))), "delete": _rule_delete},
    "AWS::CloudTrail::Trail": {"rank": 50, "state": lambda c, i: _present(not c("cloudtrail").describe_trails(
        trailNameList=[i["id"]])["trailList"]), "delete": lambda c, i, s: c("cloudtrail").delete_trail(Name=i["id"])},
    "AWS::Lambda::EventSourceMapping": {"rank": 55, "state": lambda c, i: _present(_gone(
        lambda: c("lambda").get_event_source_mapping(UUID=i["id"]))),
        "delete": lambda c, i, s: c("lambda").delete_event_source_mapping(UUID=i["id"])},
    "AWS::StepFunctions::StateMachine": {"rank": 55, "state": lambda c, i: _present(_gone(
        lambda: c("stepfunctions").describe_state_machine(stateMachineArn=i["id"]))),
        "delete": lambda c, i, s: c("stepfunctions").delete_state_machine(stateMachineArn=i["id"])},
    "AWS::Lambda::Version": {"rank": 59, "state": lambda c, i: _present(_gone(lambda: c("lambda").get_function(
        FunctionName=i["id"]))), "delete": lambda c, i, s: c("lambda").delete_function(FunctionName=i["id"])},
    "AWS::Bedrock::GuardrailVersion": {"rank": 59, "state": lambda c, i: _present(_gone(lambda: c("bedrock").get_guardrail(
        guardrailIdentifier=i["id"].split("|")[0], guardrailVersion=i["id"].split("|")[1]))),
        "delete": lambda c, i, s: c("bedrock").delete_guardrail(guardrailIdentifier=i["id"].split("|")[0],
                                                                 guardrailVersion=i["id"].split("|")[1])},
    "AWS::Bedrock::Guardrail": {"rank": 60, "state": lambda c, i: _present(_gone(lambda: c("bedrock").get_guardrail(
        guardrailIdentifier=i["id"]))), "delete": lambda c, i, s: c("bedrock").delete_guardrail(guardrailIdentifier=i["id"])},
    "AWS::Lambda::Function": {"rank": 60, "state": lambda c, i: _present(_gone(lambda: c("lambda").get_function(
        FunctionName=i["id"]))), "delete": lambda c, i, s: c("lambda").delete_function(FunctionName=i["id"])},
    "AWS::SQS::Queue": {"rank": 60, "state": lambda c, i: _present(_gone(lambda: _queue_url(c, i))),
                        "delete": lambda c, i, s: c("sqs").delete_queue(QueueUrl=_queue_url(c, i))},
    "AWS::Events::EventBus": {"rank": 61, "state": lambda c, i: _present(_gone(lambda: c("events").describe_event_bus(
        Name=i["id"]))), "delete": lambda c, i, s: c("events").delete_event_bus(Name=i["id"])},
    "AWS::AppConfig::Application": {"rank": 65, "state": lambda c, i: _present(_gone(
        lambda: c("appconfig").get_application(ApplicationId=i["id"]))), "delete": _appconfig_delete},
    "AWS::DynamoDB::Table": {"rank": 70, "state": lambda c, i: _present(_gone(lambda: c("dynamodb").describe_table(
        TableName=i["id"]))), "delete": lambda c, i, s: c("dynamodb").delete_table(TableName=i["id"])},
    "AWS::S3::Bucket": {"rank": 70, "state": lambda c, i: _present(_gone(lambda: c("s3").head_bucket(Bucket=i["id"]))),
                        "delete": lambda c, i, s: (_empty_bucket(c("s3"), i["id"]), c("s3").delete_bucket(Bucket=i["id"]))},
    "AWS::ECR::Repository": {"rank": 70, "state": lambda c, i: _present(_gone(lambda: c("ecr").describe_repositories(
        repositoryNames=[i["id"]]))), "delete": lambda c, i, s: c("ecr").delete_repository(repositoryName=i["id"], force=True)},
    "AWS::Logs::LogGroup": {"rank": 70, "state": lambda c, i: _present(not [g for g in c("logs").describe_log_groups(
        logGroupNamePrefix=i["id"])["logGroups"] if g["logGroupName"] == i["id"]]),
        "delete": lambda c, i, s: c("logs").delete_log_group(logGroupName=i["id"])},
    "AWS::SSM::Parameter": {"rank": 70, "state": lambda c, i: _present(_gone(lambda: c("ssm").get_parameter(
        Name=i["id"]))), "delete": lambda c, i, s: c("ssm").delete_parameter(Name=i["id"])},
    "AWS::SecretsManager::Secret": {"rank": 70, "state": _secret_state, "delete": lambda c, i, s: c(
        "secretsmanager").delete_secret(SecretId=i["id"], RecoveryWindowInDays=s["secret_recovery_window_days"])},
    "AWS::Cognito::UserPoolClient": {"rank": 75, "state": lambda c, i: _present(_gone(
        lambda: c("cognito-idp").describe_user_pool_client(UserPoolId=_pool(i)[0], ClientId=_pool(i)[1]))),
        "delete": lambda c, i, s: c("cognito-idp").delete_user_pool_client(UserPoolId=_pool(i)[0], ClientId=_pool(i)[1])},
    "AWS::Cognito::UserPoolResourceServer": {"rank": 75, "state": lambda c, i: _present(_gone(
        lambda: c("cognito-idp").describe_resource_server(UserPoolId=_pool(i)[0], Identifier=_pool(i)[1]))),
        "delete": lambda c, i, s: c("cognito-idp").delete_resource_server(UserPoolId=_pool(i)[0], Identifier=_pool(i)[1])},
    "AWS::Cognito::UserPoolGroup": {"rank": 75, "state": lambda c, i: _present(_gone(
        lambda: c("cognito-idp").get_group(UserPoolId=_pool(i)[0], GroupName=_pool(i)[1]))),
        "delete": lambda c, i, s: c("cognito-idp").delete_group(UserPoolId=_pool(i)[0], GroupName=_pool(i)[1])},
    "AWS::IAM::Role": {"rank": 80, "state": lambda c, i: _present(_gone(lambda: c("iam").get_role(
        RoleName=_short(i["id"])))), "delete": _role_delete},
    # Permissions boundaries are managed policies: they go after every role (rank 80) that names them.
    "AWS::IAM::ManagedPolicy": {"rank": 85, "state": lambda c, i: _present(_gone(lambda: c("iam").get_policy(
        PolicyArn=i["id"]))), "delete": _policy_delete},
    "AWS::KMS::Alias": {"rank": 90, "state": lambda c, i: _present(not [a for a in c("kms").list_aliases()["Aliases"]
                                                                        if a["AliasName"] == i["id"]]),
                        "delete": lambda c, i, s: c("kms").delete_alias(AliasName=i["id"])},
    "AWS::KMS::Key": {"rank": 95, "state": _key_state, "delete": lambda c, i, s: c("kms").schedule_key_deletion(
        KeyId=i["id"], PendingWindowInDays=s["kms_pending_window_days"])},
}

TYPES["AWS::AgentRegistry::Registry"] = TYPES["AWS::BedrockAgentCore::Registry"]  # the GA registry's own type
# Deleted by AWS with their parent (the Gateway, the bucket): listed, nothing to call.
WITH_PARENT_TYPES = {"AWS::BedrockAgentCore::GatewayRateLimit": "goes with its Gateway",
                     "AWS::S3::BucketPolicy": "goes with its bucket"}

# ARN "<service>:<resource type>" -> (CloudFormation type, how the ID is read from the ARN resource part).
ARN_TYPES = {
    "lambda:function": ("AWS::Lambda::Function", lambda r: r.split(":")[1]),
    "states:stateMachine": ("AWS::StepFunctions::StateMachine", None),  # None: the ARN is the ID
    "dynamodb:table": ("AWS::DynamoDB::Table", lambda r: r.split("/")[1]),
    "kms:key": ("AWS::KMS::Key", lambda r: r.split("/")[1]),
    "logs:log-group": ("AWS::Logs::LogGroup", lambda r: r.split(":", 1)[1].removesuffix(":*")),
    "ecr:repository": ("AWS::ECR::Repository", lambda r: r.split("/", 1)[1]),
    "events:rule": ("AWS::Events::Rule", lambda r: "|".join(r.split("/", 1)[1].rsplit("/", 1))),
    "events:event-bus": ("AWS::Events::EventBus", lambda r: r.split("/", 1)[1]),
    "appconfig:application": ("AWS::AppConfig::Application", lambda r: r.split("/")[1]),
    "ssm:parameter": ("AWS::SSM::Parameter", lambda r: "/" + r.split("/", 1)[1]),
    "secretsmanager:secret": ("AWS::SecretsManager::Secret", None),
    "cloudwatch:alarm": ("AWS::CloudWatch::Alarm", lambda r: r.split(":", 1)[1]),
    "cloudtrail:trail": ("AWS::CloudTrail::Trail", None),
    "budgets:budget": ("AWS::Budgets::Budget", lambda r: r.split("/")[1]),
    "iam:role": ("AWS::IAM::Role", lambda r: r.rsplit("/", 1)[1]),
    "iam:policy": ("AWS::IAM::ManagedPolicy", None),
    "s3:": ("AWS::S3::Bucket", lambda r: r),
    "sqs:": ("AWS::SQS::Queue", lambda r: r),
    "bedrock-agentcore:gateway": ("AWS::BedrockAgentCore::Gateway", lambda r: r.split("/")[1]),
    "bedrock-agentcore:runtime": ("AWS::BedrockAgentCore::Runtime", lambda r: r.split("/")[1]),
    "bedrock-agentcore:memory": ("AWS::BedrockAgentCore::Memory", lambda r: r.split("/")[1]),
    "bedrock-agentcore:policy-engine": ("AWS::BedrockAgentCore::PolicyEngine", lambda r: r.split("/")[1]),
    "bedrock-agentcore:registry": ("AWS::BedrockAgentCore::Registry", lambda r: r.split("/")[1]),
    "cognito-idp:userpool": ("AWS::Cognito::UserPool", lambda r: r.split("/")[1]),
}


def arn_type(arn: str) -> tuple[str, str] | None:
    """(CloudFormation type, delete ID) of an ARN, or None when the tool cannot classify it (REVIEW)."""
    parts = arn.split(":", 5)
    if len(parts) < 6:
        return None
    service, resource = parts[2], parts[5]
    kind = resource.split("/", 1)[0].split(":", 1)[0] if service not in {"s3", "sqs"} else ""
    if service == "budgets" and "/action/" in resource:
        _, budget, _, action = resource.split("/")
        return "AWS::Budgets::BudgetsAction", f"{parts[4]}|{budget}|{action}"
    if service == "bedrock-agentcore" and resource.count("/") > 1:
        return None  # a sub-resource (endpoint, target): listed under its parent
    if service == "appconfig" and resource.count("/") > 1:
        return None
    entry = ARN_TYPES.get(f"{service}:{kind}")
    if entry is None:
        return None
    cfn_type, read = entry
    return cfn_type, (read(resource) if read else arn)


# ---------------------------------------------------------------------------------------------------------------
# Discovery (read-only) and classification.
# ---------------------------------------------------------------------------------------------------------------

def settings(config: dict) -> dict:
    """The environment data file's [teardown.everything] (every wait and window is data, none is a literal here)."""
    values = config.get("teardown", {}).get("everything")
    if not values:
        raise TeardownRefused(f"{config['environment']} has no [teardown.everything] table in its data file")
    return values


def environment_stack_names(config: dict) -> set[str]:
    """Every stack the data file names: [stacks], [stack_steps], [teardown] and each use case's stage stacks."""
    live_state = sibling_tool("live_state")
    return {*config.get("stacks", {}).values(), *(step["stack"] for step in config.get("stack_steps", {}).values()),
            *config.get("teardown", {}).get("stateless", ()), *live_state.stage_stack_names(config)}


def do_not_delete(config: dict, pool_id: str | None, path: Path | None = None) -> list[dict]:
    """The do-not-delete list with {pool_id} resolved, each item marked as this environment's own or shared."""
    live_state = sibling_tool("live_state")
    path = path or live_state.DO_NOT_DELETE
    items = json.loads(path.read_text(encoding="utf-8"))["items"]
    own = f"aigp-{config['environment']}"
    resolved = []
    for item in items:
        text = json.loads(json.dumps(item).replace("{pool_id}", pool_id or "<no-pool>"))
        text["own"] = text.get("owner") == own or f"/{own}-" in text["match"] or f":{own}-" in text["match"]
        resolved.append(text)
    return resolved


def decisions(config: dict, pool_id: str | None) -> list[dict]:
    """The owner's per-resource decisions ([[teardown.everything.decisions]]: match glob, action keep or delete,
    why), {pool_id} resolved. They override the do-not-delete list and the DECIDE and REVIEW rules; they never make
    the shared pool, its domain or a user deletable, and a protection still blocks."""
    rows = []
    for row in settings(config).get("decisions", ()):
        if row["action"] not in {KEEP, DELETE}:
            raise TeardownRefused(f"decision {row['match']}: action must be keep or delete, not {row['action']}")
        rows.append({**row, "match": row["match"].replace("{pool_id}", pool_id or "<no-pool>")})
    return rows


def _decided(rows: list[dict], *refs: str) -> dict | None:
    return next((row for row in rows if any(ref and fnmatch.fnmatchcase(ref, row["match"]) for ref in refs)), None)


def _protected_by(entries: list[dict], *refs: str) -> dict | None:
    for entry in entries:
        if any(ref and fnmatch.fnmatchcase(ref, entry["match"]) for ref in refs) and not any(
                ref and fnmatch.fnmatchcase(ref, other) for ref in refs for other in entry.get("except", ())):
            return entry
    return None


def _stack_retained(template: dict) -> dict[str, dict]:
    return {name: resource for name, resource in (template.get("Resources") or {}).items()
            if str(resource.get("DeletionPolicy", "")).startswith("Retain")}


def _template(cfn, name):
    body = cfn.get_template(StackName=name, TemplateStage="Original")["TemplateBody"]
    if isinstance(body, dict):
        return body
    import yaml  # templates use CloudFormation short tags; only DeletionPolicy and PendingWindowInDays are read

    class _Loader(yaml.SafeLoader):
        pass

    _Loader.add_multi_constructor("!", lambda loader, suffix, node: None)
    return yaml.load(body, Loader=_Loader) or {}  # noqa: S506 - SafeLoader subclass that drops intrinsic tags


def _data(clients, cfn_type: str, ident: str) -> tuple[dict, list[str]]:
    """What a resource holds and which protections block its delete (read-only)."""
    data, protections = {}, []
    if cfn_type == "AWS::S3::Bucket":
        s3, versions, markers = clients("s3"), 0, 0
        for page in s3.get_paginator("list_object_versions").paginate(Bucket=ident):
            versions += len(page.get("Versions", ()))
            markers += len(page.get("DeleteMarkers", ()))
        data = {"object_versions": versions, "delete_markers": markers}
        try:
            lock = s3.get_object_lock_configuration(Bucket=ident).get("ObjectLockConfiguration", {})
        except Exception as error:
            if _code(error) not in {"ObjectLockConfigurationNotFoundError", *MISSING}:
                raise
            lock = {}
        if lock.get("ObjectLockEnabled") == "Enabled":
            protections.append("S3 Object Lock is on: locked versions cannot be deleted before their retention ends")
    elif cfn_type == "AWS::DynamoDB::Table":
        table = clients("dynamodb").describe_table(TableName=ident)["Table"]
        data = {"items": table.get("ItemCount"), "bytes": table.get("TableSizeBytes")}
        if table.get("DeletionProtectionEnabled"):
            protections.append(f"DynamoDB deletion protection is on: the owner turns it off (aws dynamodb update-table "
                               f"--table-name {ident} --no-deletion-protection-enabled), then plans again")
    elif cfn_type == "AWS::Logs::LogGroup":
        groups = [g for g in clients("logs").describe_log_groups(logGroupNamePrefix=ident)["logGroups"]
                  if g["logGroupName"] == ident]
        data = {"stored_bytes": groups[0].get("storedBytes")} if groups else {}
    elif cfn_type == "AWS::ECR::Repository":
        data = {"images": len(_pages(clients("ecr"), "list_images", "imageIds", repositoryName=ident))}
    elif cfn_type == "AWS::KMS::Key":
        data = {"key_state": clients("kms").describe_key(KeyId=ident)["KeyMetadata"]["KeyState"]}
    return data, protections


def _policy_attachments(clients, arn: str) -> list[str]:
    iam = clients("iam")
    entities = iam.list_entities_for_policy(PolicyArn=arn)
    boundary = iam.list_entities_for_policy(PolicyArn=arn, PolicyUsageFilter="PermissionsBoundary")
    return sorted({*(f"role/{r['RoleName']}" for r in entities.get("PolicyRoles", ()) + boundary.get("PolicyRoles", ())),
                   *(f"user/{u['UserName']}" for u in entities.get("PolicyUsers", ()) + boundary.get("PolicyUsers", ())),
                   *(f"group/{g['GroupName']}" for g in entities.get("PolicyGroups", ()))})


def stack_order(config: dict, stacks: dict[str, dict], imports: dict[str, set[str]], roles: dict[str, str]) -> list[str]:
    """Stacks consumers first. Hard edges (a cycle among them refuses): a stack whose export another imports
    (``imports``: exporter -> importers, live), the stack holding a stack's CloudFormation service role (``roles``:
    stack -> owner stack of its RoleARN, live), [teardown] depends_on, and a stage stack before its use case's key
    stack. Soft edges: the [stack_steps] from_outputs and inputs_from "output:" reads. Those are deploy order and
    cycle by design (demo 2026-12-22: the Gateway role and foundation read each other across bootstrap, pinned and
    final steps), so each is added only when it makes no cycle, the last steps of the file first (the wiring now
    live). Ties break by name."""
    names = set(stacks)
    needs: dict[str, set[str]] = {name: set() for name in names}  # consumer -> producers it reads

    def reaches(start, goal):
        seen, todo = set(), [start]
        while todo:
            name = todo.pop()
            if name == goal:
                return True
            if name not in seen:
                seen.add(name)
                todo += needs[name]
        return False

    def edge(consumer, producer, *, soft=False):
        if consumer in names and producer in names and consumer != producer:
            if not (soft and reaches(producer, consumer)):
                needs[consumer].add(producer)

    for consumer, producers in config.get("teardown", {}).get("depends_on", {}).items():
        for producer in producers:
            edge(consumer, producer)
    live_state = sibling_tool("live_state")
    for use_case in config.get("teardown", {}).get("use_cases", {}):
        key = live_state.use_case_key_step(config, use_case)[1]["stack"]
        for stage in live_state.stage_stacks(config, use_case).values():
            edge(stage, key)
    for exporter, importers in imports.items():
        for importer in importers:
            edge(importer, exporter)
    for stack, owner in roles.items():
        edge(stack, owner)

    def resolve():
        result, left = [], set(names)
        while left:
            # Deletable now: no remaining stack still reads it.
            ready = sorted(name for name in left if not any(name in needs[other] for other in left))
            if not ready:
                raise TeardownRefused(f"Stack dependency cycle among {sorted(left)} in the live imports, service "
                                      "roles, [teardown] depends_on or stage-to-key edges; fix the environment data")
            result += ready
            left -= set(ready)
        return result

    resolve()  # the hard edges alone must resolve
    for step in reversed(list(config.get("stack_steps", {}).values())):
        for value in (*step.get("from_outputs", {}).values(), *step.get("inputs_from", {}).values()):
            if isinstance(value, str) and ("/" in value) and not value.startswith(("live:", "hub:", "value:")):
                edge(step["stack"], value.removeprefix("output:").split("/", 1)[0], soft=True)
    return resolve()


def discover(clients: Callable[[str], Any], config: dict, state, *, now: datetime,
             do_not_delete_path: Path | None = None) -> list[dict]:
    """Every resource the environment holds or left behind, classified (read-only). ``state`` is the live-state
    register (a fresh tag inventory is required: it carries the IAM roles and CloudTrail creations)."""
    live_state = sibling_tool("live_state")
    environment, account = config["environment"], config["account"]
    if state.tag_inventory_at is None or now - state.tag_inventory_at > live_state.DEFAULT_MAX_AGE:
        raise TeardownRefused(f"The tag inventory of {environment} is missing or stale; run live_state.py refresh "
                              f"--environment {environment} first")
    pool = state.shared_identity.get("pool")
    pool_id = pool.pool_id if pool else None
    protected = do_not_delete(config, pool_id, do_not_delete_path)
    owner_rows = decisions(config, pool_id)
    known = environment_stack_names(config)
    prefixes = (f"aigp-{environment}-", f"aigp_{environment}_", *(f"{p}-" for p in live_state.kit_prefixes(config)),
                *(f"{p}_" for p in live_state.kit_prefixes(config)))
    items: dict[str, dict] = {}

    def add(cfn_type, ident, *, source, action=DELETE, why="", arn=None, owner_stack=None, data=None,
            protections=(), created_here=False, **extra):
        key = f"{cfn_type}|{ident}"
        if key in items:
            return items[key]
        arn_account = arn.split(":")[4] if arn and arn.count(":") >= 5 else ""
        if cfn_type in NEVER_DELETED:
            action, why = KEEP, OWNER_DECISION
        elif action == DELETE and arn_account not in {"", account}:
            action, why = REVIEW, f"its ARN names account {arn_account}, not the environment's {account}"
        elif action == DELETE and cfn_type in WITH_PARENT_TYPES:
            action, why = WITH_PARENT, WITH_PARENT_TYPES[cfn_type]
        elif action == DELETE and cfn_type not in TYPES:
            action, why = REVIEW, f"cannot classify: no delete action for {cfn_type}"
        # Pool objects are matched as "<pool id>/<name>"; every other type by its ARN or ID only.
        pool_ref = ident if cfn_type.startswith("AWS::Cognito::") and "/" in ident else ""
        # A resource an environment stack's own template created (and retains) is the environment's.
        entry = None if created_here else _protected_by(protected, arn or "", ident, pool_ref)
        if action == DELETE and entry and not entry["own"]:
            action, why = DECIDE, f"do-not-delete item {entry['ref']}: shared with other demos or not this " \
                                  f"environment's; the owner decides (never deleted here)"
        notes = [f"do-not-delete item {entry['ref']} names it as {environment}'s own (owner {entry.get('owner', '-')}, "
                 f"until {entry.get('until', '-')}); a full teardown includes it"] if entry and entry["own"] else []
        decision = _decided(owner_rows, arn or "", ident, extra.get("name") or "")
        if decision and cfn_type not in NEVER_DELETED:
            if decision["action"] == KEEP:
                action, why = KEEP, decision["why"]
            elif action in {DELETE, DECIDE, REVIEW} and cfn_type in TYPES and arn_account in {"", account}:
                action, why = DELETE, decision["why"]
            notes.append(f"owner decision row {decision['match']}")
        if action == DELETE and protections:
            action, why = BLOCKED, "; ".join(protections)
        items[key] = {"key": key, "type": cfn_type, "id": ident, "arn": arn, "owner_stack": owner_stack,
                      "source": source, "action": action, "why": why, "data": data or {}, "notes": notes,
                      "account": account, **extra}
        return items[key]

    # 1. Stacks: named by the data file or tagged with the environment; look-alikes without either are REVIEW.
    cfn = clients("cloudformation")
    live_stacks, every_stack = {}, set()
    for summary in _pages(cfn, "list_stacks", "StackSummaries"):
        if summary["StackStatus"] == "DELETE_COMPLETE":
            continue
        name = summary["StackName"]
        every_stack.add(name)
        stack = cfn.describe_stacks(StackName=name)["Stacks"][0]
        tags = {tag["Key"]: tag["Value"] for tag in stack.get("Tags") or ()}
        chosen = _decided(owner_rows, stack["StackId"], name)
        if name in known or tags.get("aigp:environment") == environment or (chosen and chosen["action"] == DELETE):
            live_stacks[name] = stack
        elif name.startswith(prefixes):
            add("AWS::CloudFormation::Stack", name, source="name", action=REVIEW, arn=stack["StackId"],
                why="named like this environment but not in its data file and not tagged aigp:environment: review")
    stack_resources: dict[str, list[dict]] = {}
    roles: dict[str, str] = {}
    for name, stack in live_stacks.items():
        resources = _pages(cfn, "list_stack_resources", "StackResourceSummaries", StackName=name)
        stack_resources[name] = resources
    role_owner = {r.get("PhysicalResourceId"): name for name, resources in stack_resources.items()
                  for r in resources if r["ResourceType"] == "AWS::IAM::Role"}
    imports: dict[str, set[str]] = {}
    for export in _pages(cfn, "list_exports", "Exports"):
        exporter = next((n for n, s in live_stacks.items() if s["StackId"] == export["ExportingStackId"]), None)
        if exporter:
            try:
                imports[exporter] = set(_pages(cfn, "list_imports", "Imports", ExportName=export["Name"]))
            except Exception as error:
                if "is not imported by any stack" not in str(error):
                    raise
    for name, stack in live_stacks.items():
        role = stack.get("RoleARN")
        if role and _short(role) in role_owner:
            roles[name] = role_owner[_short(role)]
    order = stack_order(config, live_stacks, imports, roles)
    for index, name in enumerate(order):
        stack = live_stacks[name]
        protections = []
        if stack.get("EnableTerminationProtection"):
            protections.append(f"termination protection is on: the owner turns it off (aws cloudformation "
                               f"update-termination-protection --no-enable-termination-protection --stack-name {name})")
        policy = cfn.get_stack_policy(StackName=name).get("StackPolicyBody")
        template = _template(cfn, name)
        retained = _stack_retained(template)
        holds = []
        for resource in stack_resources[name]:
            logical, kind = resource["LogicalResourceId"], resource["ResourceType"]
            held = {"logical_id": logical, "type": kind, "physical_id": resource.get("PhysicalResourceId"),
                    "retained": logical in retained}
            if kind == "AWS::KMS::Key":
                held["pending_window_days"] = (template["Resources"][logical].get("Properties") or {}).get(
                    "PendingWindowInDays", 30)  # CloudFormation's default when the template sets none
            if kind in {"AWS::S3::Bucket", "AWS::DynamoDB::Table", "AWS::ECR::Repository", "AWS::Logs::LogGroup"} \
                    and resource.get("PhysicalResourceId") and resource.get("ResourceStatus") != "DELETE_COMPLETE":
                held["data"], blocking = _data(clients, kind, resource["PhysicalResourceId"])
                protections += [f"{logical}: {text}" for text in blocking]
            holds.append(held)
        pools = [held["physical_id"] for held in holds if held["type"] in NEVER_DELETED]
        stack_item = add("AWS::CloudFormation::Stack", name, source="stack" if name in known else "tag", arn=stack["StackId"],
            owner_stack=name, protections=protections, stack_index=index, role_arn=stack.get("RoleARN"),
            data={"status": stack["StackStatus"], "resources": len(holds)}, holds=holds,
            stack_policy=("present: a stack policy limits updates only, never DeleteStack" if policy else None))
        cognito = [held["logical_id"] for held in holds if held["type"].startswith("AWS::Cognito::")
                   and not held["retained"]]
        if pools:  # deleting the stack would delete a pool or its domain
            stack_item.update(action=KEEP, why=f"{OWNER_DECISION}: the stack holds {pools}")
        elif cognito and name not in known and stack_item["action"] == DELETE:
            # Owner decision 2026-12-22: every Cognito object of other demos stays; this stack's delete would take them.
            stack_item.update(action=DECIDE, why=f"not this environment's stack and it holds Cognito {cognito}; "
                                                 "delete it by hand with those retained, or keep it")
        for held in holds:
            physical = held["physical_id"]
            if not physical or stack_item["action"] in {DECIDE, KEEP}:
                continue  # a stack this tool does not delete keeps its contents too
            if held["type"] == "AWS::S3::Bucket" and not held["retained"] and held.get("data", {}).get("object_versions", 0) \
                    + held.get("data", {}).get("delete_markers", 0):
                add("AIGP::S3::BucketObjects", physical, source=f"stack {name}", owner_stack=name, stack_index=index,
                    why="CloudFormation deletes only an empty bucket: every version and delete marker goes first",
                    data=held["data"])
            if held["retained"]:
                ident = physical  # the delete ID for every type in TYPES, except the two completed below
                if held["type"] == "AWS::Cognito::UserPoolClient" and pool_id:
                    ident = f"{pool_id}/{physical}"
                if held["type"] == "AWS::Budgets::BudgetsAction":
                    ident = _budget_action_id(clients, account, physical)
                data, blocking = _data(clients, held["type"], ident) if held["type"] in {
                    "AWS::S3::Bucket", "AWS::DynamoDB::Table", "AWS::ECR::Repository", "AWS::Logs::LogGroup",
                    "AWS::KMS::Key"} else ({}, [])
                add(held["type"], ident, source=f"retained by stack {name}", owner_stack=name, data=data,
                    created_here=True,
                    protections=blocking, why=f"DeletionPolicy {retained[held['logical_id']].get('DeletionPolicy')} "
                                              f"keeps it after the stack; deleted after the stack")

    # 2. Leftovers by tag: aigp:environment=<environment> and not covered by a live stack of the plan.
    for item in _pages(clients("resourcegroupstaggingapi"), "get_resources", "ResourceTagMappingList",
                       TagFilters=[{"Key": "aigp:environment", "Values": [environment]}]):
        arn = item["ResourceARN"]
        tags = {tag["Key"]: tag["Value"] for tag in item.get("Tags") or ()}
        holder = tags.get("aws:cloudformation:stack-name")
        if ":cloudformation:" in arn or holder in live_stacks:
            continue  # the stack deletes it (or lists it as retained above)
        if holder in every_stack:
            typed = arn_type(arn)
            add(typed[0] if typed else "Unknown", typed[1] if typed else arn, source=f"tag, held by stack {holder}",
                arn=arn, action=DECIDE, why=f"held by stack {holder}, which this plan does not delete")
            continue
        _leftover(add, clients, arn, f"tag aigp:environment={environment}")

    # 3. Leftovers from the live-state register: IAM roles (not in the tagging API), the outside-stack inventory, keys.
    for record in state.tags.values():
        if record.stack in live_stacks or any(i.get("arn") == record.arn for i in items.values()):
            continue
        typed = arn_type(record.arn)
        if record.source == "cloudtrail":
            add(typed[0] if typed else "Unknown", typed[1] if typed else record.arn, source="register (CloudTrail)",
                action=REVIEW, arn=record.arn, why=f"only CloudTrail names it ({record.owner_evidence}): review")
        elif record.source == "iam":
            if record.tags.get("aigp:environment") == environment:
                _leftover(add, clients, record.arn, f"register: {record.owner_evidence}, tagged")
            else:
                add("AWS::IAM::Role", _short(record.arn), source="register (IAM role prefix)", action=REVIEW,
                    arn=record.arn, why=f"untagged role ({record.owner_evidence}) outside every stack: review")
    classes = {item["id"]: item for item in live_state.tag_policy()["outside_stacks"]}
    for record in state.outside_stacks.values():
        kind = classes.get(record.item_class, {}).get("discover", {}).get("kind")
        if kind == "cognito-users":
            add("AWS::Cognito::UserPoolUser", record.ref, source=f"register {record.item_class}", why=OWNER_DECISION)
        elif kind == "cognito-group":
            add("AWS::Cognito::UserPoolGroup", record.ref, source=f"register {record.item_class}", action=DECIDE,
                why=f"{record.ref} is a console-* group in the shared pool ({record.created_by}); other demos' "
                    f"users may be members: the owner decides (never deleted here)",
                data={"members": len(record.detail.get("members", ()))})
        elif kind in {"stage-stacks", "with-stack", "stack-buckets"} or record.ref.startswith("arn:aws:cloudformation"):
            continue  # stacks and their buckets are listed with the stacks
        elif record.teardown in {WITH_PARENT, EXPIRES}:
            add(f"outside-stack:{record.item_class}", record.ref, source=f"register {record.item_class}",
                action=record.teardown, why=record.how)
        elif record.item_class == "ecr-images" or kind == "stack-buckets":
            continue  # images go with their repository (force), objects with their bucket
        elif record.teardown == "retain" and f"aigp-{environment}" not in record.ref and not _decided(
                [row for row in owner_rows if row["action"] == DELETE], record.ref):
            add(f"outside-stack:{record.item_class}", record.ref, source=f"register {record.item_class}",
                action=DECIDE, why=f"{record.how} (not named as {environment}'s own; never deleted here)")
        else:
            _leftover(add, clients, record.ref, f"register {record.item_class}")
    for record in state.kms_keys.values():
        if record.owner == "aigp" and record.stack not in live_stacks and \
                record.key_state not in live_state.DELETING_KEY_STATES:
            _leftover(add, clients, record.arn, "register kms_keys (AIGP key outside every live stack)")

    # 4. SSM parameters under the environment's prefix that no live stack owns (host.py publishes stack outputs there).
    for parameter in _pages(clients("ssm"), "get_parameters_by_path", "Parameters", Path=config["ssm_prefix"],
                            Recursive=True):
        if state.ssm_parameters.get(parameter["Name"]) not in live_stacks:
            add("AWS::SSM::Parameter", parameter["Name"], source=f"SSM prefix {config['ssm_prefix']}")

    # 5. AgentCore: children of every Gateway, policy engine, registry and Runtime (dependents first), and untagged
    # look-alikes by name (REVIEW).
    _agentcore(add, clients, items, stack_resources, prefixes, owner_rows)

    # 5a. IAM roles outside every stack that an owner delete decision names (shared resources the owner removes).
    if any(row["action"] == DELETE for row in owner_rows):
        for page in clients("iam").get_paginator("list_roles").paginate():
            for role in page.get("Roles", ()):
                row = _decided(owner_rows, role["Arn"], role["RoleName"])
                held = any(role["RoleName"] == r.get("PhysicalResourceId") for res in stack_resources.values() for r in res)
                if row and row["action"] == DELETE and not held:
                    add("AWS::IAM::Role", role["RoleName"], source=f"owner decision {row['match']}", arn=role["Arn"])

    # 5b. A Lambda function a Cognito pool calls (a trigger) stays, with its role and the stack holding it:
    # deleting it breaks sign-in for every client of that pool.
    _keep_pool_triggers(clients, items, stack_resources)

    # 6. IAM policies attached to something outside the plan block (detaching would change a foreign principal).
    planned_roles = {f"role/{_short(i['id'])}" for i in items.values() if i["type"] == "AWS::IAM::Role"} | {
        f"role/{r['PhysicalResourceId']}" for res in stack_resources.values() for r in res
        if r["ResourceType"] == "AWS::IAM::Role" and r.get("PhysicalResourceId")}
    for item in items.values():
        if item["type"] == "AWS::IAM::ManagedPolicy" and item["action"] == DELETE:
            foreign = [name for name in _policy_attachments(clients, item["id"]) if name not in planned_roles]
            if foreign:
                item["action"], item["why"] = BLOCKED, f"attached (or a boundary) outside the plan: {foreign}; " \
                                                       f"the owner decides, nothing is detached"
    return list(items.values())


def _keep_pool_triggers(clients, items, stack_resources):
    cognito = clients("cognito-idp")
    triggers: dict[str, str] = {}  # function name -> pool
    for pool in _pages(cognito, "list_user_pools", "UserPools", MaxResults=60):
        config = cognito.describe_user_pool(UserPoolId=pool["Id"])["UserPool"].get("LambdaConfig") or {}
        for value in config.values():
            arn = value.get("LambdaArn") if isinstance(value, dict) else value
            if isinstance(arn, str) and ":function:" in arn:
                triggers[arn.split(":function:", 1)[1].split(":", 1)[0]] = pool["Id"]
    if not triggers:
        return
    held = {r["PhysicalResourceId"]: stack for stack, res in stack_resources.items() for r in res
            if r["ResourceType"] == "AWS::Lambda::Function" and r.get("PhysicalResourceId") in triggers}
    names = {i["id"] for i in items.values() if i["type"] == "AWS::Lambda::Function" and i["id"] in triggers} | set(held)
    for name in names:
        why = f"Cognito trigger of pool {triggers[name]}: deleting it breaks sign-in ({OWNER_DECISION})"
        role = _short(clients("lambda").get_function(FunctionName=name)["Configuration"]["Role"])
        for item in items.values():
            if (item["type"] == "AWS::Lambda::Function" and item["id"] == name) or (
                    item["type"] == "AWS::IAM::Role" and _short(item["id"]) == role) or (
                    item["type"] == "AWS::CloudFormation::Stack" and item["id"] == held.get(name)) or (
                    held.get(name) and item.get("owner_stack") == held[name]):
                item.update(action=KEEP, why=why)


def _budget_action_id(clients, account, action_id):
    for action in _pages(clients("budgets"), "describe_budget_actions_for_account", "Actions", AccountId=account):
        if action["ActionId"] == action_id:
            return f"{account}|{action['BudgetName']}|{action_id}"
    return f"{account}|<unknown budget>|{action_id}"


def _leftover(add, clients, ref, source):
    typed = arn_type(ref) if ref.startswith("arn:") else None
    if typed is None:
        return add("Unknown", ref, source=source, action=REVIEW, arn=ref if ref.startswith("arn:") else None,
                   why="cannot classify this ARN or reference: review")
    cfn_type, ident = typed
    data, protections = _data(clients, cfn_type, ident) if cfn_type in {
        "AWS::S3::Bucket", "AWS::DynamoDB::Table", "AWS::ECR::Repository", "AWS::Logs::LogGroup",
        "AWS::KMS::Key"} else ({}, [])
    if cfn_type == "AWS::KMS::Key" and data.get("key_state") in {"PendingDeletion", "PendingReplicaDeletion"}:
        return add(cfn_type, ident, source=source, arn=ref, action=EXPIRES, data=data,
                   why="already pending deletion; KMS deletes it when the window ends")
    return add(cfn_type, ident, source=source, arn=ref, data=data, protections=protections)


AGENTCORE_LISTS = (  # (list operation, items key, CloudFormation type, id field, name field)
    ("list_gateways", "items", "AWS::BedrockAgentCore::Gateway", "gatewayId", "name"),
    ("list_agent_runtimes", "agentRuntimes", "AWS::BedrockAgentCore::Runtime", "agentRuntimeId", "agentRuntimeName"),
    ("list_memories", "memories", "AWS::BedrockAgentCore::Memory", "id", "id"),
    ("list_policy_engines", "policyEngines", "AWS::BedrockAgentCore::PolicyEngine", "policyEngineId", "name"),
    ("list_registries", "registries", "AWS::BedrockAgentCore::Registry", "registryId", "name"),
    ("list_oauth2_credential_providers", "credentialProviders", "AWS::BedrockAgentCore::OAuth2CredentialProvider",
     "name", "name"),
    ("list_api_key_credential_providers", "credentialProviders", "AWS::BedrockAgentCore::ApiKeyCredentialProvider",
     "name", "name"),
    ("list_workload_identities", "workloadIdentities", "AWS::BedrockAgentCore::WorkloadIdentity", "name", "name"),
)
CHILDREN = {  # parent type -> (list operation, parent argument, items key, child type, child id field)
    "AWS::BedrockAgentCore::Gateway": ("list_gateway_targets", "gatewayIdentifier", "items",
                                       "AWS::BedrockAgentCore::GatewayTarget", "targetId"),
    "AWS::BedrockAgentCore::PolicyEngine": ("list_policies", "policyEngineId", "policies",
                                            "AWS::BedrockAgentCore::Policy", "policyId"),
    "AWS::BedrockAgentCore::Registry": ("list_registry_records", "registryId", "registryRecords",
                                        "AWS::BedrockAgentCore::RegistryRecord", "recordId"),
    "AWS::BedrockAgentCore::Runtime": ("list_agent_runtime_endpoints", "agentRuntimeId", "runtimeEndpoints",
                                       "AWS::BedrockAgentCore::RuntimeEndpoint", "name"),
}


def _agentcore(add, clients, items, stack_resources, prefixes, owner_rows):
    def control_for(cfn_type):
        return _reg(clients) if "Registry" in cfn_type else _ac(clients)

    in_stacks = " ".join(str(r.get("PhysicalResourceId")) for res in stack_resources.values() for r in res)
    parents = [(i["type"], _short(i["id"]), i["action"]) for i in list(items.values()) if i["type"] in CHILDREN]
    parents += [(r["ResourceType"], _short(r["PhysicalResourceId"]), DELETE) for res in stack_resources.values()
                for r in res if r["ResourceType"] in CHILDREN and r.get("PhysicalResourceId")]
    for operation, key, cfn_type, id_field, name_field in AGENTCORE_LISTS:
        for entry in _pages(control_for(cfn_type), operation, key):
            ident, name = entry.get(id_field), entry.get(name_field) or ""
            if ident and ident not in in_stacks and f"{cfn_type}|{ident}" not in items and (
                    name.startswith(prefixes) or _decided(owner_rows, name, ident)):
                add(cfn_type, ident, source="AgentCore name", action=REVIEW,
                    arn=next((value for field, value in entry.items() if field.lower().endswith("arn")), None),
                    why=f"named like this environment ({name}) but in no stack and not tagged: review")
    for parent_type, parent_id, parent_action in dict.fromkeys(parents):
        if parent_action != DELETE:
            continue
        operation, argument, key, child_type, id_field = CHILDREN[parent_type]
        for child in _pages(control_for(child_type), operation, key, **{argument: parent_id}):
            if parent_type == "AWS::BedrockAgentCore::Runtime" and child.get(id_field) == "DEFAULT":
                continue  # the DEFAULT endpoint goes with its Runtime
            if child[id_field] not in in_stacks:
                add(child_type, child[id_field], source=f"child of {parent_type.rsplit('::', 1)[1]} {parent_id}",
                    parent=parent_id, why="dependents first: deleted before its parent")


# ---------------------------------------------------------------------------------------------------------------
# Plan and execute.
# ---------------------------------------------------------------------------------------------------------------

def _order_key(item):
    return (TYPES.get(item["type"], {"rank": 99})["rank"], item.get("stack_index", 0), item["type"], item["id"])


def _body_digest(plan: dict) -> str:
    return sibling_tool("live_state").digest({key: value for key, value in plan.items() if key != "digest"})


def build_plan(items: list[dict], config: dict, now: datetime) -> dict:
    """The ordered, digested plan: deletes in execution order, then what stays and why."""
    ordered = sorted(items, key=_order_key)
    deletes = [item for item in ordered if item["action"] == DELETE]
    for step, item in enumerate(deletes, 1):
        item["step"] = step
    plan = {"schema": SCHEMA, "environment": config["environment"], "account": config["account"],
            "region": config["region"], "created_at": now.isoformat(), "settings": settings(config),
            "delete": deletes,
            "blocked": [item for item in ordered if item["action"] == BLOCKED],
            "keep": [item for item in ordered if item["action"] == KEEP],
            "decide": [item for item in ordered if item["action"] == DECIDE],
            "review": [item for item in ordered if item["action"] == REVIEW],
            "left_to_aws": [item for item in ordered if item["action"] in {WITH_PARENT, EXPIRES}]}
    plan["digest"] = _body_digest(plan)
    return plan


def plan_text(plan: dict) -> str:
    """One line per resource: step, action, type, ID, owner stack, data, why; then the confirm token."""
    lines = [f"FULL TEARDOWN PLAN {plan['environment']} account {plan['account']} Region {plan['region']} "
             f"({plan['created_at']})"]
    for section in ("delete", "blocked", "keep", "decide", "review", "left_to_aws"):
        lines.append(f"\n{section.upper()} ({len(plan[section])})")
        for item in plan[section]:
            lines.append(f"  {item.get('step', '-'):>4} {item['action']:<11} {item['type']:<45} {item['id']}"
                         f"  stack={item.get('owner_stack') or '-'} data={json.dumps(item['data'])}"
                         + (f"  why={item['why']}" if item["why"] else "")
                         + "".join(f"\n{' ' * 10}note: {note}" for note in item.get("notes", ()))
                         + (f"\n{' ' * 10}stack policy: {item['stack_policy']}" if item.get("stack_policy") else ""))
    lines.append(f"\nCONFIRM {plan['environment']}:{plan['digest']}")
    if plan["blocked"]:
        lines.append("EXECUTE REFUSED until every BLOCKED item is cleared by the owner and the plan is made again")
    return "\n".join(lines)


def _caller_role(arn: str) -> str | None:
    return arn.split(":assumed-role/", 1)[1].split("/", 1)[0] if ":assumed-role/" in arn else None


def check_execute(plan: dict, config: dict, confirm: str | None, caller: dict, region: str, now: datetime) -> None:
    """Every refusal before the first deletion: digest, environment, account, Region, age, protections, caller."""
    if not confirm:
        raise TeardownRefused("execute needs --confirm <environment>:<plan digest> from a reviewed plan")
    if plan.get("schema") != SCHEMA or plan.get("digest") != _body_digest(plan):
        raise TeardownRefused("the plan file was changed after it was made (digest mismatch); make the plan again")
    if confirm != f"{config['environment']}:{plan['digest']}":
        raise TeardownRefused(f"--confirm {confirm} is not {config['environment']}:{plan['digest']}")
    if (plan["environment"], plan["account"], plan["region"]) != (config["environment"], config["account"], config["region"]):
        raise TeardownRefused("the plan is for another environment, account or Region than the environment data file")
    if caller["Account"] != config["account"] or region != config["region"]:
        raise TeardownRefused(f"caller account {caller['Account']} / Region {region} is not the environment's "
                              f"{config['account']} / {config['region']}")
    age = timedelta(hours=settings(config)["plan_max_age_hours"])
    if now - datetime.fromisoformat(plan["created_at"]) > age:
        raise TeardownRefused(f"the plan is older than {age}; make it again")
    if plan["blocked"]:
        raise TeardownRefused(f"{len(plan['blocked'])} BLOCKED item(s): the owner clears them, then plans again")
    role = _caller_role(caller["Arn"])
    if role and any(item["type"] == "AWS::IAM::Role" and _short(item["id"]) == role for item in plan["delete"]):
        raise TeardownRefused(f"the caller's role {role} is in the plan; run execute with the owner's own credentials")


def execute(plan: dict, config: dict, clients: Callable[[str], Any], *, confirm: str | None, caller: dict,
            region: str, receipt_path: Path, now: datetime, sleep: Callable[[float], None] = time.sleep) -> dict:
    """Delete the plan's items in order with readback and a receipt per item; stop at the first failure."""
    check_execute(plan, config, confirm, caller, region, now)
    values = settings(config)
    receipt = {"plan_digest": plan["digest"], "environment": plan["environment"], "account": caller["Account"],
               "region": region, "principal_arn": caller["Arn"], "deletions": []}
    if receipt_path.is_file():
        previous = json.loads(receipt_path.read_text(encoding="utf-8"))
        if previous.get("plan_digest") == plan["digest"]:
            receipt["deletions"] = previous["deletions"]  # a re-run of the same plan appends

    def write(entry):
        receipt["deletions"].append({**entry, "at": datetime.now(UTC).isoformat()})
        receipt_path.parent.mkdir(parents=True, exist_ok=True)
        receipt_path.write_text(json.dumps(receipt, indent=2, sort_keys=True), encoding="utf-8")

    for item in plan["delete"]:
        handler = TYPES[item["type"]]
        base = {"step": item["step"], "type": item["type"], "id": item["id"]}
        before = handler["state"](clients, item)
        if before in {"gone", "pending-deletion"}:
            write({**base, "result": f"already {before}", "readback": before})
            continue
        try:
            handler["delete"](clients, item, values)
        except Exception as error:  # verbatim, then stop: no retry, the owner reads it
            write({**base, "result": "delete-failed", "error": f"{type(error).__name__}: {error}"})
            raise TeardownRefused(f"step {item['step']} {item['type']} {item['id']} failed: {error}; nothing after "
                                  "it ran. Fix the cause, then run the same execute again (done steps are skipped)") from error
        after = "present"
        for _attempt in range(values["readback_attempts"]):  # readback polling, never a second delete call
            after = handler["state"](clients, item)
            if after != "present":
                break
            sleep(values["readback_delay_seconds"])
        write({**base, "result": "deleted" if after != "present" else "still-present", "readback": after})
        if after == "present":
            raise TeardownRefused(f"step {item['step']} {item['type']} {item['id']} still exists after its delete; "
                                  "stopped (no retry). Check it, then run the same execute again")
    return receipt


def plan_path(bundle: Path, environment: str) -> Path:
    return bundle / f"{environment}-full-teardown-plan.json"


def receipt_file(bundle: Path, environment: str) -> Path:
    return bundle / f"{environment}-full-teardown-receipt.json"
