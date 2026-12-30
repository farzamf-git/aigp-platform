"""AWS-owned certification adapters for managed evidence representations."""

from aigp_testing.integrations.aws.transaction_search import (
    normalize_transaction_search_span_rows,
)

__all__ = [
    "normalize_transaction_search_span_rows",
]
