"""Pinned installed adapter authority and its installed-tree digest.

Only an immutable reviewed deployment artifact names adapters (host.py renders their IAM).
Browser payloads never choose imports, filesystem paths, credentials or clients.
"""

from __future__ import annotations

import sys
from typing import Annotated

from pydantic import Field, model_validator

from aigp.shared.config.canonical import canonical_bytes, content_digest
from aigp.shared.contracts import ImmutableSchema
from aigp_console_api.onboarding_contracts import ArtifactRef
from aigp_console_api.providers.aws.native_permissions import NativePermission

Ref = Annotated[str, Field(min_length=1, max_length=512)]
Digest = Annotated[str, Field(pattern=r"^sha256:[0-9a-f]{64}$")]
RESERVED_ROOTS = frozenset({"aigp_console_api", "aigp", "aigp_delivery",
                           "aigp_testing", "boto3", "botocore", "fastapi", "pydantic"})


class ApprovedInstallation(ImmutableSchema):
    distribution: str = Field(pattern=r"^[A-Za-z0-9][A-Za-z0-9_.-]{0,127}$")
    version: str = Field(min_length=1, max_length=128)
    tree_digest: Digest
    factory: str = Field(pattern=r"^[A-Za-z_][A-Za-z0-9_]*(?:\.[A-Za-z_][A-Za-z0-9_]*)*:[A-Za-z_][A-Za-z0-9_]*$")
    package_artifact_digest: Digest

    @model_validator(mode="after")
    def consumer_owned(self):
        root = self.factory.partition(":")[0].partition(".")[0]
        normalized = self.distribution.lower().replace("_", "-").replace(".", "-")
        if root in RESERVED_ROOTS or root in sys.stdlib_module_names or normalized in {
            "aigp-runtime", "aigp-delivery", "aigp-testing",
            "aigp-console-api", "boto3", "botocore", "fastapi", "pydantic",
        }:
            raise ValueError("Consumer adapters cannot replace platform, provider, or standard-library owners")
        return self


class ApprovedSourceSigner(ImmutableSchema):
    key_arn: str = Field(pattern=r"^arn:aws(?:-[^:]+)?:kms:[a-z0-9-]+:[0-9]{12}:key/[A-Za-z0-9-]+$")
    signer_ref: Ref
    builder_ref: Ref
    signing_algorithm: str = Field(pattern=r"^(ECDSA_SHA_256|RSASSA_PSS_SHA_256|RSASSA_PKCS1_V1_5_SHA_256)$")


class ApprovedSourcePolicy(ImmutableSchema):
    artifact_name: Ref
    signers: tuple[ApprovedSourceSigner, ...] = Field(min_length=1, max_length=8)
    build_type: Ref
    external_parameters: dict
    repository_uri: str = Field(min_length=1, max_length=2048)
    source_subject_ref: Ref
    source_inventory_ref: Ref
    schema_manifest: ArtifactRef
    source_model_attestation: ArtifactRef

    @model_validator(mode="after")
    def unique_signer_pairs(self):
        if len({(s.key_arn, s.signer_ref, s.builder_ref) for s in self.signers}) != len(self.signers):
            raise ValueError("Approved source signer pairs must be unique")
        canonical_bytes(self.external_parameters)
        return self


class ApprovedApplicationAdapter(ImmutableSchema):
    adapter_ref: Ref
    application_ref: Ref
    environment: str = Field(pattern=r"^environment:", max_length=512)
    scope_ref: Ref
    target_binding_ref: Ref
    account_id: str = Field(pattern=r"^[0-9]{12}$")
    region: str = Field(pattern=r"^[a-z0-9-]{3,32}$")
    installation: ApprovedInstallation
    source: ApprovedSourcePolicy
    allowed_actions: tuple[Ref, ...] = Field(min_length=1, max_length=64)
    allowed_owners: tuple[Ref, ...] = Field(min_length=1, max_length=29)
    allowed_purposes: tuple[str, ...] = Field(min_length=1, max_length=7)
    allowed_target_identities: tuple[Ref, ...] = Field(min_length=1, max_length=64)
    configuration: dict
    configuration_digest: Digest
    native_permissions: tuple[NativePermission, ...] = Field(default=(), max_length=32)

    @model_validator(mode="after")
    def bounded_authority(self):
        for values in (self.allowed_actions, self.allowed_owners, self.allowed_purposes,
                       self.allowed_target_identities):
            if len(values) != len(set(values)):
                raise ValueError("Approved adapter authority must not duplicate references")
        if set(self.allowed_purposes) - {
            "bootstrap", "contract_publication", "registration", "activation",
            "compensation", "retirement", "runtime_routing",
        }:
            raise ValueError("Adapter purpose is outside the fixed lifecycle protocol")
        if len({p.permission_ref for p in self.native_permissions}) != len(self.native_permissions):
            raise ValueError("Native permission references must be unique")
        for permission in self.native_permissions:
            for arn in permission.resource_arns:
                parts = arn.split(":", 5)
                if parts[4] != self.account_id or parts[3] != ("" if parts[2] == "iam" else self.region):
                    raise ValueError("Native permission target differs from approved account and Region")
        if self.configuration_digest != content_digest(self.configuration):
            raise ValueError("Approved adapter configuration differs from its content digest")
        if len(canonical_bytes(self.configuration)) > 256 * 1024:
            raise ValueError("Approved adapter configuration exceeds its bounded size")
        return self

