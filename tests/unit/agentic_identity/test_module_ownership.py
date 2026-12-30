"""Identity ownership paths, configuration, and compatibility contracts."""

import importlib
import sys

import pytest

import aigp.shared.identity
from aigp.shared.identity.config import (
    BaseAuthConfig,
    BaseOidcAuthConfig,
    BaseWorkloadAuthConfig,
)


def test_owner_local_auth_configuration_is_exported_from_identity() -> None:
    assert aigp.shared.identity.BaseAuthConfig is BaseAuthConfig
    assert aigp.shared.identity.BaseOidcAuthConfig is BaseOidcAuthConfig
    assert aigp.shared.identity.BaseWorkloadAuthConfig is BaseWorkloadAuthConfig


def test_owner_local_auth_configuration_preserves_provider_defaults() -> None:
    entra = BaseOidcAuthConfig(provider="entra_id")
    cognito = BaseOidcAuthConfig(provider="cognito")

    assert entra.subject_claim == "oid"
    assert entra.client_claim == "azp"
    assert entra.provider_tenant_claim == "tid"
    assert entra.roles_claim == "roles"
    assert cognito.subject_claim == "sub"
    assert cognito.client_claim == "client_id"
    assert cognito.provider_tenant_claim == "tenant_id"
    assert cognito.roles_claim == "cognito:groups"


def test_owner_local_auth_configuration_preserves_fail_closed_profiles() -> None:
    with pytest.raises(ValueError, match="auth.jwt.enabled"):
        BaseAuthConfig(enabled=True, mode="oidc", jwt={"enabled": False})
    with pytest.raises(ValueError, match="allowed_workload_ids"):
        BaseAuthConfig(
            enabled=True,
            mode="workload",
            workload={"enabled": True, "security_domain_id": "internal"},
        )


def test_provider_neutral_model_import_does_not_eagerly_load_boto3() -> None:
    previous = sys.modules.pop("boto3", None)
    try:
        importlib.reload(
            importlib.import_module("aigp.shared.identity.authentication.models")
        )
        assert "boto3" not in sys.modules
    finally:
        if previous is not None:
            sys.modules["boto3"] = previous
