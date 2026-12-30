"""Small adapters for application-owned and provider-owned context sources."""

from __future__ import annotations


class AllowAllContextAuthorizer:
    """Explicit local/testing authorizer; production should inject policy."""

    def authorize(self, manifest, fragment) -> bool:
        return True
