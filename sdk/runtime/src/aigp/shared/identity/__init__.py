"""Reusable identity and authorization primitives for agentic applications."""

from aigp.shared.identity.actors.models import (
    ActorBinding,
    AgentIdentity,
    WorkloadIdentity,
    WorkloadKind,
)
from aigp.shared.identity.audit.evidence import (
    IdentityEvidenceProvider,
    IdentityEvidencePublisher,
)
from aigp.shared.identity.audit.models import AuditEvent
from aigp.shared.identity.authentication.claims import (
    OidcClaimNormalizer,
    StaticSecurityDomainMapper,
)
from aigp.shared.identity.authentication.models import (
    AuthenticationEvidence,
    IdentityProviderKind,
    PrincipalIdentity,
    PrincipalType,
)
from aigp.shared.identity.authentication.oidc import OidcTokenVerifier
from aigp.shared.identity.authorization.models import (
    AuthorizationDecision,
    AuthorizationRequest,
    DecisionEffect,
    InvocationContext,
    ResourceContext,
)
from aigp.shared.identity.authorization.requirements import TargetIdentityRequirements
from aigp.shared.identity.authorization.service import (
    AuthorizationRoute,
    CompositeAuthorizer,
    ContextAuthorizer,
    IdentityService,
    RoutingAuthorizer,
    RunAuthorityAuthorizer,
    StaticAuthorizer,
)
from aigp.shared.identity.config import (
    BaseAuthConfig,
    BaseOidcAuthConfig,
    BaseWorkloadAuthConfig,
    EnforcementMode,
    IdentityConfig,
)
from aigp.shared.identity.context import (
    IdentityContext,
    current_identity,
    identity_scope,
)
from aigp.shared.identity.delegation.models import (
    ActorPermissionScope,
    ActorScopedGrant,
    AuthorityStatus,
    JobIdentity,
    RunAuthority,
)
from aigp.shared.identity.delegation.restoration import (
    AuthorityIdentityResolver,
    delegated_authority_principal,
)
from aigp.shared.identity.delegation.system import (
    SystemAuthorityPolicy,
    SystemWorkloadAuthorityScope,
)
from aigp.shared.identity.errors import (
    AuthenticationError,
    AuthorityResolutionError,
    AuthorizationDenied,
    IdentityError,
)
from aigp.shared.identity.integrations.gateway.actions import TOOL_INVOKE_ACTION

__all__ = [
    "ActorBinding",
    "ActorPermissionScope",
    "ActorScopedGrant",
    "AgentIdentity",
    "AuditEvent",
    "AuthenticationError",
    "AuthenticationEvidence",
    "AuthorityIdentityResolver",
    "AuthorityResolutionError",
    "AuthorityStatus",
    "AuthorizationDecision",
    "AuthorizationDenied",
    "AuthorizationRequest",
    "AuthorizationRoute",
    "BaseAuthConfig",
    "BaseOidcAuthConfig",
    "BaseWorkloadAuthConfig",
    "CompositeAuthorizer",
    "ContextAuthorizer",
    "DecisionEffect",
    "EnforcementMode",
    "IdentityConfig",
    "IdentityContext",
    "IdentityError",
    "IdentityEvidenceProvider",
    "IdentityEvidencePublisher",
    "IdentityProviderKind",
    "IdentityService",
    "InvocationContext",
    "JobIdentity",
    "OidcClaimNormalizer",
    "OidcTokenVerifier",
    "PrincipalIdentity",
    "PrincipalType",
    "ResourceContext",
    "RoutingAuthorizer",
    "RunAuthority",
    "RunAuthorityAuthorizer",
    "StaticAuthorizer",
    "StaticSecurityDomainMapper",
    "SystemAuthorityPolicy",
    "SystemWorkloadAuthorityScope",
    "TOOL_INVOKE_ACTION",
    "TargetIdentityRequirements",
    "WorkloadIdentity",
    "WorkloadKind",
    "current_identity",
    "delegated_authority_principal",
    "identity_scope",
]
