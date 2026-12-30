"""Compatibility exports must use Identity's canonical auth configuration."""

from aigp.shared.config import BaseCognitoAuthConfig as ConfigCognito
from aigp.shared.identity.config import BaseCognitoAuthConfig as IdentityCognito


def test_cognito_configuration_has_one_canonical_class() -> None:
    assert ConfigCognito is IdentityCognito
