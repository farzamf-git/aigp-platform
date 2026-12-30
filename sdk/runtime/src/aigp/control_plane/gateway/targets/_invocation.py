"""Private steps shared by the inference, MCP and runtime target clients.

Each client authorizes the target, records the same evidence events, signs the
traced request with SigV4 and posts it within the target's invocation policy.
These helpers hold that sequence once. The module has no ``__all__`` on purpose:
it is not public API, and the clients keep their own public signatures.
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from aigp.control_plane.gateway.integrations.agentcore_identity import (
    TargetAuthorizationMode,
    TargetIdentityPolicy,
    authorize_target,
)
from aigp.control_plane.gateway.observability.telemetry import (
    GatewayEvidenceSink,
    emit_gateway_evidence,
)
from aigp.control_plane.gateway.targets.common import InvocationPolicy
from aigp.control_plane.gateway.transport.http import (
    GatewayHttpResponse,
    HttpTransport,
)
from aigp.control_plane.gateway.transport.signing import (
    RequestSigner,
    sign_gateway_request,
)
from aigp.control_plane.gateway.transport.wire import correlation_headers
from aigp.shared.identity import IdentityContext, IdentityService


def default_authorization_mode(identity_service: IdentityService | None) -> TargetAuthorizationMode:
    """Preflight in the application only when an identity service is wired."""

    if identity_service is not None:
        return TargetAuthorizationMode.APPLICATION_PREFLIGHT_AND_AGENTCORE
    return TargetAuthorizationMode.AGENTCORE_NATIVE


def default_policies(
    *,
    authorization_mode: TargetAuthorizationMode,
    action: str,
    resource_type: str,
    timeout: float,
    side_effecting: bool,
    idempotent: bool,
) -> dict[str, Any]:
    """Identity and invocation policies for a target built without a definition."""

    return {
        "identity": TargetIdentityPolicy(
            authorization_mode=authorization_mode,
            action=action,
            resource_type=resource_type,
        ),
        "invocation": InvocationPolicy(
            timeout_seconds=timeout,
            side_effecting=side_effecting,
            idempotent=idempotent,
        ),
    }


def authorize_with_evidence(
    evidence_sink: GatewayEvidenceSink | None,
    *,
    definition: Any,
    identity_service: IdentityService | None,
    identity: IdentityContext | None,
    journey: Any,
    operation: str,
    resource_id: str,
) -> Any:
    """Record target selection, authorize, and record the allow or deny decision."""

    emit_gateway_evidence(
        evidence_sink,
        "gateway.target.selected",
        definition=definition,
        identity=identity,
        journey=journey,
        attributes={"gateway.operation": operation},
    )
    try:
        decision = authorize_target(
            definition,
            identity_service=identity_service,
            identity=identity,
            resource_id=resource_id,
        )
    except Exception as exc:
        emit_gateway_evidence(
            evidence_sink,
            "authorization.denied",
            definition=definition,
            identity=identity,
            journey=journey,
            outcome="denied",
            decision_effect="deny",
            identity_overrides={
                "decision_ref": getattr(exc, "decision_id", None),
                "policy_mode": definition.identity.authorization_mode.value,
            },
        )
        raise
    emit_gateway_evidence(
        evidence_sink,
        "authorization.allowed",
        definition=definition,
        identity=identity,
        journey=journey,
        outcome="allowed",
        decision_effect="allow",
        identity_overrides={
            "decision_ref": getattr(decision, "decision_id", None),
            "policy_mode": definition.identity.authorization_mode.value,
        },
    )
    return decision


def emit_delegation_created(
    evidence_sink: GatewayEvidenceSink | None,
    *,
    definition: Any,
    identity: IdentityContext | None,
    journey: Any,
    decision: Any,
) -> None:
    """Record that identity is delegated to the target."""

    emit_gateway_evidence(
        evidence_sink,
        "identity.delegation.created",
        definition=definition,
        identity=identity,
        journey=journey,
        outcome="prepared",
        identity_overrides={"decision_ref": getattr(decision, "decision_id", None)},
    )


def signed_headers(
    *,
    base_headers: dict[str, str],
    url: str,
    body: bytes,
    region: str,
    signer: RequestSigner | None,
    journey_id: str | None,
    application_job_id: str | None,
    session_id: str | None = None,
) -> dict[str, str]:
    """Add trace correlation, then sign, so SigV4 covers the final headers."""

    traced = correlation_headers(
        base_headers=base_headers,
        session_id=session_id,
        journey_id=journey_id,
        application_job_id=application_job_id,
    )
    return sign_gateway_request(
        signer=signer,
        method="POST",
        url=url,
        body=body,
        region=region,
        headers=traced,
    )


def post_within_policy(
    http: HttpTransport,
    *,
    url: str,
    body: bytes,
    headers: Mapping[str, str],
    policy: InvocationPolicy,
) -> GatewayHttpResponse:
    """POST with the target's timeout and request and response size limits."""

    return http.post(
        url=url,
        body=body,
        headers=headers,
        timeout=policy.timeout_seconds,
        max_request_bytes=policy.max_request_bytes,
        max_response_bytes=policy.max_response_bytes,
    )
