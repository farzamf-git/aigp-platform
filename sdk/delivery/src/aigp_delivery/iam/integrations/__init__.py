"""Optional adapters connecting IAM to peer AIGP capabilities."""

from aigp_delivery.iam.integrations.identity import IdentitySessionEvidence

__all__ = [
    "IdentitySessionEvidence",
]
