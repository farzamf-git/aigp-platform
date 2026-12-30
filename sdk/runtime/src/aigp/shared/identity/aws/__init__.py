"""Compatibility facade for Identity AWS and AgentCore adapters."""

from aigp.shared.identity.integrations.agentcore.token_vault import (
    Oauth2CredentialProviderManager,
    WorkloadIdentityManager,
)
from aigp.shared.identity.integrations.aws import (
    DynamoDBAuthorityTransactionWriter,
    InMemoryRunAuthorityStore,
)
from aigp.shared.identity.integrations.aws.audit import FirehoseAuditSink
from aigp.shared.identity.integrations.aws.clients import AwsClientOptions
from aigp.shared.identity.integrations.aws.dynamodb import (
    DynamoDBAuditOutboxSink,
    DynamoDBRunAuthorityStore,
)
from aigp.shared.identity.integrations.aws.sigv4 import sign_request
from aigp.shared.identity.integrations.aws.verified_permissions import (
    VerifiedPermissionsAuthorizer,
)
from aigp.shared.identity.integrations.aws.workload import AwsWorkloadResolver

__all__ = [
    "AwsClientOptions",
    "AwsWorkloadResolver",
    "DynamoDBAuditOutboxSink",
    "DynamoDBAuthorityTransactionWriter",
    "DynamoDBRunAuthorityStore",
    "FirehoseAuditSink",
    "InMemoryRunAuthorityStore",
    "Oauth2CredentialProviderManager",
    "VerifiedPermissionsAuthorizer",
    "WorkloadIdentityManager",
    "sign_request",
]
