"""Path-based AgentCore Runtime invocation through a no-protocol gateway."""

from __future__ import annotations

from typing import Any

from aigp.control_plane.gateway.errors import (
    GatewayAuthorizationError,
    GatewayProtocolError,
    GatewayTargetError,
)
from aigp.control_plane.gateway.integrations.agentcore_identity import (
    IdentityProvider,
    TargetAuthorizationMode,
    propagation_headers,
    resolve_identity,
)
from aigp.control_plane.gateway.observability.telemetry import (
    GatewayEvidenceSink,
    correlation_for,
    gateway_operation,
    journey_for,
)
from aigp.control_plane.gateway.targets._invocation import (
    authorize_with_evidence,
    default_authorization_mode,
    default_policies,
    emit_delegation_created,
    post_within_policy,
    signed_headers,
)
from aigp.control_plane.gateway.targets.common import (
    InvocationPolicy,
    invocation_envelope,
)
from aigp.control_plane.gateway.targets.runtime.definition import RuntimeTargetDefinition
from aigp.control_plane.gateway.transport.http import (
    HttpTransport,
    raise_for_gateway_status,
)
from aigp.control_plane.gateway.transport.signing import RequestSigner
from aigp.control_plane.gateway.transport.wire import (
    json_body,
    parse_json_or_sse,
    resolve_journey_id,
)
from aigp.shared.identity import IdentityContext, IdentityService
from aigp.shared.identity.context import current_identity
from aigp.shared.identity.propagation import propagation_payload
from aigp.shared.observability import Instrumentation


def a2a_invocation_url(gateway_url: str, target_name: str) -> str:
    """Compose ``/{target}/invocations`` from a bare or MCP-suffixed gateway URL."""

    HttpTransport.require_https(gateway_url)
    base = gateway_url.rstrip("/")
    if base.endswith("/mcp"):
        base = base[: -len("/mcp")].rstrip("/")
    return f"{base}/{target_name}/invocations"


_a2a_invocation_url = a2a_invocation_url


def _default_definition(
    target_name: str,
    timeout: float,
    authorization_mode: TargetAuthorizationMode,
) -> RuntimeTargetDefinition:
    return RuntimeTargetDefinition(
        name=target_name,
        **default_policies(
            authorization_mode=authorization_mode,
            action="gateway:runtime/invoke",
            resource_type="AgentRuntime",
            timeout=timeout,
            side_effecting=True,
            idempotent=False,
        ),
    )


def parse_runtime_response(content_type: str, text: str) -> dict[str, Any]:
    value = parse_json_or_sse(content_type, text)
    if not isinstance(value, dict):
        raise GatewayProtocolError("runtime target response must be a JSON object")
    return value


_parse_agent_response = parse_runtime_response


def invoke_runtime_via_gateway(
    gateway_url: str,
    target_name: str,
    payload: dict[str, Any],
    region: str,
    timeout: float = 120.0,
    *,
    session_id: str | None = None,
    journey_id: str | None = None,
    application_job_id: str | None = None,
    target_definition: RuntimeTargetDefinition | None = None,
    identity_service: IdentityService | None = None,
    identity: IdentityContext | None = None,
    identity_provider: IdentityProvider | None = None,
    signer: RequestSigner | None = None,
    transport: HttpTransport | None = None,
    instrumentation: Instrumentation | None = None,
    evidence_sink: GatewayEvidenceSink | None = None,
) -> dict[str, Any]:
    """Invoke a runtime target with contracts, identity, propagation, and tracing."""

    definition = target_definition or _default_definition(
        target_name,
        timeout,
        default_authorization_mode(identity_service),
    )
    resolved_identity = resolve_identity(identity, identity_provider)
    resolved_journey_id = resolve_journey_id(journey_id, application_job_id)
    with journey_for(resolved_journey_id) as journey:
        decision = authorize_with_evidence(
            evidence_sink,
            definition=definition,
            identity_service=identity_service,
            identity=resolved_identity,
            journey=journey,
            operation="runtime.invoke",
            resource_id=target_name,
        )
        envelope = invocation_envelope(
            definition,
            payload,
            correlation_id=resolved_journey_id,
        )
        wire_payload = dict(envelope.payload)
        if definition.identity.propagate_job_identity:
            identity_payload = propagation_payload(resolved_identity or current_identity())
            if identity_payload:
                wire_payload["_identity_context"] = identity_payload
                emit_delegation_created(
                    evidence_sink,
                    definition=definition,
                    identity=resolved_identity,
                    journey=journey,
                    decision=decision,
                )

        body = json_body(wire_payload)
        url = a2a_invocation_url(gateway_url, target_name)
        policy = definition.invocation
        http = transport or HttpTransport()

        with correlation_for(resolved_journey_id):
            return _invoke_authorized_runtime(
                definition=definition,
                resolved_identity=resolved_identity,
                instrumentation=instrumentation,
                url=url,
                session_id=session_id,
                journey_id=journey_id,
                application_job_id=application_job_id,
                body=body,
                region=region,
                signer=signer,
                http=http,
                policy=policy,
                target_name=target_name,
            )


def _invoke_authorized_runtime(
    *,
    definition: RuntimeTargetDefinition,
    resolved_identity: IdentityContext | None,
    instrumentation: Instrumentation | None,
    url: str,
    session_id: str | None,
    journey_id: str | None,
    application_job_id: str | None,
    body: bytes,
    region: str,
    signer: RequestSigner | None,
    http: HttpTransport,
    policy: InvocationPolicy,
    target_name: str,
) -> dict[str, Any]:
    """Execute an authorized runtime delegation."""

    with gateway_operation(
        instrumentation_instance=instrumentation,
        operation="runtime.invoke",
        definition=definition,
        endpoint=url,
        identity=resolved_identity,
        attributes={
            "gateway.session.present": bool(session_id),
        },
    ):
        base_headers = {
            "Content-Type": "application/json",
            "Accept": "application/json, text/event-stream",
            **propagation_headers(definition, resolved_identity),
        }
        headers = signed_headers(
            base_headers=base_headers,
            url=url,
            body=body,
            region=region,
            signer=signer,
            journey_id=journey_id,
            application_job_id=application_job_id,
            session_id=session_id,
        )
        response = post_within_policy(http, url=url, body=body, headers=headers, policy=policy)
        data = parse_runtime_response(
            response.headers.get("content-type", ""),
            response.text,
        )
        if response.status_code in {401, 403}:
            raise_for_gateway_status(
                response,
                f"runtime target {target_name!r} authorization failed",
                error_type=GatewayAuthorizationError,
            )
        if response.status_code == 424 and "error" in data:
            raise GatewayTargetError(
                f"runtime target {target_name!r} reported an application error"
            )
        raise_for_gateway_status(response, f"runtime target {target_name!r} failed")
        if "error" in data:
            raise GatewayTargetError(
                f"runtime target {target_name!r} reported an application error"
            )
        return data


__all__ = [
    "a2a_invocation_url",
    "invoke_runtime_via_gateway",
    "parse_runtime_response",
    "_a2a_invocation_url",
    "_parse_agent_response",
]
