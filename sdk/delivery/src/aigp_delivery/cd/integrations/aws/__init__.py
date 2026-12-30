"""AWS-owned continuous-delivery adapters."""

from aigp_delivery.cd.integrations.aws.kms_signing import (
    AwsKmsManifestSigner,
    AwsKmsManifestVerifier,
)

__all__ = [
    "AwsKmsManifestSigner",
    "AwsKmsManifestVerifier",
]
