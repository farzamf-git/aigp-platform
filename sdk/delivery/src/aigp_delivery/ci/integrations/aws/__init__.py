"""Optional AWS-native adapters for governed CI supply chains."""

from aigp_delivery.ci.integrations.aws.assume_role import (
    AssumeRoleHop,
    RefreshableAssumedRoleChain,
)
from aigp_delivery.ci.integrations.aws.oci import image_specs_from_requirements

__all__ = [
    "AssumeRoleHop",
    "RefreshableAssumedRoleChain",
    "image_specs_from_requirements",
]
