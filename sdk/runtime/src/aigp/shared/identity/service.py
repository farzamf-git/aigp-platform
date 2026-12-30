"""Compatibility facade for the authorization service."""

from aigp.shared.identity.authorization.service import (
    AuthorizationRoute,
    CompositeAuthorizer,
    ContextAuthorizer,
    IdentityService,
    NullAuditSink,
    NullMetricSink,
    RoutingAuthorizer,
    RunAuthorityAuthorizer,
    StaticAuthorizer,
    new_decision_id,
)

__all__ = [
    "AuthorizationRoute",
    "CompositeAuthorizer",
    "ContextAuthorizer",
    "IdentityService",
    "NullAuditSink",
    "NullMetricSink",
    "RoutingAuthorizer",
    "RunAuthorityAuthorizer",
    "StaticAuthorizer",
    "new_decision_id",
]
