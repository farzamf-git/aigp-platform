"""Read-only AWS describes for Check it's live (roadmap 3.L): the use case's stacks, their resources' encryption,
their roles' allowed actions and the hub Gateway targets.

Every call is a describe, list or get; nothing is created or changed. boto3 is imported lazily and each client is
injectable (``client_factory(service)``), so tests pass fakes and importing this module makes no AWS client. A failed
call raises ``LiveReadUnavailable`` with the AWS error as AWS gave it; the check turns it into UNKNOWN. Gateway
targets are the ``live_reads`` reader, so Check it's live and the Execute reads apply the same rules.
"""
from __future__ import annotations

import json
from collections.abc import Callable
from urllib.parse import unquote

from aigp_console_api.providers.aws.live_reads import (
    GatewayTargetsReader,
    LiveReadUnavailable,
)
from aigp_console_api.providers.aws.live_reads import _client as aws_client

# Resource types whose encryption the check reads, and how (roadmap 3.L: Memory, DynamoDB, CloudWatch Logs, S3).
ENCRYPTED_TYPES = ("AWS::BedrockAgentCore::Memory", "AWS::DynamoDB::Table", "AWS::Logs::LogGroup", "AWS::S3::Bucket")


class AwsLiveCheckReader:
    """The describes Check it's live needs, one client per service."""

    def __init__(self, *, region: str | None = None, client_factory: Callable[[str], object] | None = None) -> None:
        self._region, self._factory, self._clients = region, client_factory, {}

    def _client(self, service: str):
        if service not in self._clients:
            self._clients[service] = aws_client(service, self._factory(service) if self._factory else None, self._region)
        return self._clients[service]

    def _call(self, service: str, operation: str, **arguments):
        try:
            return getattr(self._client(service), operation)(**arguments)
        except Exception as error:  # any AWS or client fault is evidence missing, never a pass
            raise LiveReadUnavailable(f"{service} {operation}: {error}") from error

    def _pages(self, service: str, operation: str, key: str, token: str = "NextToken", **arguments) -> list:
        items, next_token = [], None
        while True:
            response = self._call(service, operation, **arguments, **({token: next_token} if next_token else {}))
            items.extend(response.get(key) or ())
            next_token = response.get(token)
            if not next_token:
                return items

    def stacks(self, prefix: str, tag_key: str, tag_value: str) -> list[dict]:
        """Live stacks named ``<prefix>*`` that carry the use-case tag (both must hold)."""
        return [stack for stack in self._pages("cloudformation", "describe_stacks", "Stacks")
                if stack.get("StackName", "").startswith(prefix) and stack.get("StackStatus") != "DELETE_COMPLETE"
                and {"Key": tag_key, "Value": tag_value} in (stack.get("Tags") or [])]

    def resources(self, stack_name: str) -> list[dict]:
        """Every resource of one stack (type and physical ID)."""
        return self._pages("cloudformation", "list_stack_resources", "StackResourceSummaries", StackName=stack_name)

    def encryption(self, resource_type: str, physical_id: str) -> str | None:
        """The KMS key that encrypts the resource, or None when it is not KMS-encrypted."""
        if resource_type == "AWS::BedrockAgentCore::Memory":
            memory = self._call("bedrock-agentcore-control", "get_memory", memoryId=physical_id.rsplit("/", 1)[-1])
            return (memory.get("memory") or {}).get("encryptionKeyArn")
        if resource_type == "AWS::DynamoDB::Table":
            table = self._call("dynamodb", "describe_table", TableName=physical_id)["Table"]
            sse = table.get("SSEDescription") or {}
            return sse.get("KMSMasterKeyArn") if sse.get("Status") == "ENABLED" and sse.get("SSEType") == "KMS" else None
        if resource_type == "AWS::Logs::LogGroup":
            groups = self._pages("logs", "describe_log_groups", "logGroups", logGroupNamePrefix=physical_id)
            group = next((item for item in groups if item.get("logGroupName") == physical_id), None)
            if group is None:
                raise LiveReadUnavailable(f"logs DescribeLogGroups: no log group named {physical_id}")
            return group.get("kmsKeyId")
        if resource_type == "AWS::S3::Bucket":
            rules = self._call("s3", "get_bucket_encryption", Bucket=physical_id)[
                "ServerSideEncryptionConfiguration"]["Rules"]
            keys = [rule.get("ApplyServerSideEncryptionByDefault") or {} for rule in rules]
            return next((item.get("KMSMasterKeyID") or item["SSEAlgorithm"] for item in keys
                         if item.get("SSEAlgorithm") in {"aws:kms", "aws:kms:dsse"}), None)
        raise ValueError(f"no encryption read for {resource_type}")

    def role_statements(self, role_name: str) -> list[dict]:
        """Every statement of the role's inline and attached policies."""
        documents = [self._call("iam", "get_role_policy", RoleName=role_name, PolicyName=name)["PolicyDocument"]
                     for name in self._pages("iam", "list_role_policies", "PolicyNames", token="Marker",
                                             RoleName=role_name)]
        for attached in self._pages("iam", "list_attached_role_policies", "AttachedPolicies", token="Marker",
                                    RoleName=role_name):
            arn = attached["PolicyArn"]
            version = self._call("iam", "get_policy", PolicyArn=arn)["Policy"]["DefaultVersionId"]
            documents.append(self._call("iam", "get_policy_version", PolicyArn=arn,
                                        VersionId=version)["PolicyVersion"]["Document"])
        statements = []
        for document in documents:
            if isinstance(document, str):  # boto3 decodes it; a raw read is URL-encoded JSON
                document = json.loads(unquote(document))
            found = document.get("Statement") or []
            statements.extend(found if isinstance(found, list) else [found])
        return statements

    def gateway_targets(self, gateway_id: str) -> list[dict]:
        """The hub Gateway's targets (``GatewayTargetsReader``: name, status, targetId)."""
        return GatewayTargetsReader(client=self._client("bedrock-agentcore-control")).targets(gateway_id)


__all__ = ["ENCRYPTED_TYPES", "AwsLiveCheckReader"]
