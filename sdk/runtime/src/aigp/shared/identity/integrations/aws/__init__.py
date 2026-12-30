"""Optional AWS adapters for the Identity capability."""

from aigp.shared.identity.integrations.aws.dynamodb import (
    DynamoDBAuthorityTransactionWriter,
    InMemoryRunAuthorityStore,
)

__all__ = [
    "DynamoDBAuthorityTransactionWriter",
    "InMemoryRunAuthorityStore",
]
