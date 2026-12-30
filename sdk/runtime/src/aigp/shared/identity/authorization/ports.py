"""Provider-neutral resource-authorization ports."""

from typing import Protocol, runtime_checkable

from aigp.shared.identity.authorization.models import (
    AuthorizationDecision,
    AuthorizationRequest,
)


@runtime_checkable
class Authorizer(Protocol):
    def authorize(self, request: AuthorizationRequest) -> AuthorizationDecision:
        """Return an allow/deny decision; do not raise for a normal deny."""
