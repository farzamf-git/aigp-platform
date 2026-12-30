"""Platform observability view, findings and the Executor's telemetry views (plan WP OBS-1)."""
from __future__ import annotations

import os
from datetime import UTC, datetime, timedelta
from typing import Annotated

from botocore.exceptions import BotoCoreError, ClientError
from fastapi import APIRouter, Depends, Header, HTTPException, Path, Query, Request
from pydantic import AwareDatetime

from aigp_console_api import observability_plane as plane
from aigp_console_api.auth import ConsolePrincipal, resolve_principal
from aigp_console_api.build_review_routes import HelperAgentRequest, Proposal, run_helper_agent
from aigp_console_api.integrations.dispatch import dispatcher_from_environment
from aigp_console_api.observability_contracts import (
    ConversationView,
    Finding,
    FindingRequest,
    NativeLink,
    PlatformLogPage,
    PlatformView,
    TelemetryViewsApply,
    TelemetryViewsPlan,
    TelemetryViewsResult,
)

Principal = Annotated[ConsolePrincipal, Depends(resolve_principal)]
MAX_WINDOW = timedelta(hours=24)  # one Logs Insights scan per page stays bounded
PENDING = frozenset({"open", "pending", "escalated"})


def observability_router(state, *, insights, authorized_applications, authorize_scope,
                         native_traffic=None) -> APIRouter:
    """``insights(principal, application_ref)`` is the Console's per-application Enterprise insights read;
    ``native_traffic`` (native_traffic.NativeTrafficReader) gives a native use case's Runtime traces."""
    # Full paths, no prefix: route audits read included routes as written.
    router = APIRouter(tags=["Observer"])

    def view(principal, action, lob=None, use_case=None) -> PlatformView:
        principal.require(action)
        config = plane.ObserverConfig.from_environment()
        refs = authorized_applications(principal, action)
        # A use case's environment child scope is its routing scope, not a second use case.
        scopes = [state.scopes[ref] for ref in refs if ref in state.scopes
                  and not (state.scopes[ref].environment and state.scopes[ref].parent_ref in refs)]

        def insight_for(ref):
            try:
                return insights(principal, ref)
            except HTTPException as error:
                if error.status_code != 403:
                    raise
                return None

        def pending(ref):
            return sum(1 for review in state.reviews.values() if review.scope_ref == ref and review.state in PENDING)

        def native_lob(ref):
            # A native use case's line of business is the spoke its record names (its display name when known).
            record = native_traffic.record(ref) if native_traffic is not None else None
            spoke_ref = record.use_case.spoke_ref if record is not None else None
            spoke = state.spokes.get(spoke_ref.removeprefix("spoke:")) if spoke_ref else None
            return spoke.display_name if spoke else spoke_ref

        def native_traces(ref):
            # Called only for a permitted row, after its insights read fetched (and cached) the same traffic.
            traffic = native_traffic.read(ref, None) if native_traffic is not None else None
            return traffic.trace_refs if traffic is not None else ()

        return plane.platform_view(scopes, insight_for, state.application_ownership, pending, config,
                                   lob=lob, use_case=use_case, lob_of=native_lob, traces_for=native_traces)

    @router.get("/v1/observer/platform", response_model=PlatformView)
    def observer_platform(principal: Principal, lob: str | None = Query(default=None, max_length=256),
                          use_case: str | None = Query(default=None, max_length=512)):
        return view(principal, "fleet:read", lob, use_case)

    @router.get("/v1/observer/trace-link", response_model=NativeLink)
    def observer_trace_link(principal: Principal, trace: str = Query(min_length=1, max_length=256)):
        principal.require("fleet:read")
        config = plane.ObserverConfig.from_environment()
        if config.region is None:
            raise HTTPException(503, "No AWS Region is configured, so the X-Ray link is unavailable.")
        link = plane.trace_link(config, trace)
        if link is None:
            raise HTTPException(422, "Enter an X-Ray trace ID or a W3C traceparent.")
        return link

    @router.get("/v1/observer/session-link", response_model=NativeLink)
    def observer_session_link(principal: Principal, runtime: str = Query(min_length=1, max_length=256),
                              session_id: str = Query(min_length=1, max_length=128)):
        """The AgentCore Observability console view of one Runtime session; a link only, no AWS call."""
        principal.require("fleet:read")
        config = plane.ObserverConfig.from_environment()
        if config.region is None:
            raise HTTPException(503, "No AWS Region is configured, so the AgentCore session link is unavailable.")
        try:
            return plane.agentcore_session_link(config, runtime, session_id)
        except ValueError as error:
            raise HTTPException(422, str(error)) from error

    @router.get("/v1/observe/conversations/{session_id}", response_model=ConversationView)
    def observe_conversation(principal: Principal, session_id: str = Path(pattern=r"^[A-Za-z0-9-]{1,128}$"),
                             hours: int = Query(default=24, ge=1, le=168)):
        """DR16: every hop of one session (spans, Runtime, interceptor join lines, invocations) in time order."""
        principal.require("fleet:read")
        from aigp_console_api.providers.aws import conversations as provider

        reader = provider.conversations_from_environment()
        if reader is None:
            raise HTTPException(503, "The conversation view is not configured for this Console.")
        now = datetime.now(UTC)
        try:
            return reader.conversation(session_id, now - timedelta(hours=hours), now)
        except provider.ConversationQueryError as error:
            raise HTTPException(504, str(error)) from error

    @router.get("/v1/observe/platform/logs", response_model=PlatformLogPage)
    def observe_platform_logs(principal: Principal, start: AwareDatetime | None = Query(default=None),
                              end: AwareDatetime | None = Query(default=None),
                              use_case: str | None = Query(default=None, max_length=512),
                              limit: int = Query(default=20, ge=1, le=50),
                              cursor: str | None = Query(default=None, pattern=r"^[0-9]{1,4}$"),
                              blocked_only: bool = Query(default=False)):
        """Platform logs and traces across use cases (Gateway, Runtime, interceptor, invocation, aws/spans): the DR16
        two-step query over a time window, one page of traces, allowlisted fields. Read only. ``blocked_only``: only
        traces the Gateway denied and only their blocked events; with one use case in the reader's ``execute:read``
        scope, each blocked row carries ``caller`` (the Gateway token's username or client id, else "Unknown")."""
        principal.require("fleet:read")

        def permitted(action):  # either ref form (application:<id> or the native use-case:<id>), one rule
            try:
                authorize_scope(principal, action, use_case)
            except HTTPException as error:
                if error.status_code != 403:
                    raise
                return False
            return True

        # The use-case read the rest of the Dashboard uses (execute:read on the use case) also opens its logs.
        if use_case is not None and not (permitted("fleet:read") or permitted("execute:read")):
            raise HTTPException(403, "The use case is not in your fleet:read or execute:read scope.")
        now = datetime.now(UTC)
        end = end or now
        start = start or end - timedelta(hours=1)
        if not start < end <= now + timedelta(minutes=5) or end - start > MAX_WINDOW:
            raise HTTPException(422, "The window needs start before end, end not in the future, at most 24 hours.")
        from aigp_console_api.providers.aws import conversations as provider

        reader = provider.conversations_from_environment()
        if reader is None:
            raise HTTPException(503, "The platform log view is not configured for this Console.")
        try:
            return reader.platform(start, end, use_case=use_case.split(":", 1)[-1] if use_case else None,
                                   offset=int(cursor or 0), limit=limit, blocked_only=blocked_only,
                                   with_caller=use_case is not None and permitted("execute:read"))
        except provider.ConversationQueryError as error:
            raise HTTPException(504, str(error)) from error
        except ValueError as error:
            raise HTTPException(422, str(error)) from error
        except ClientError as error:  # the AWS answer, unmasked (code and message)
            raise HTTPException(502, f"{error.response['Error'].get('Code')}: {error.response['Error'].get('Message')}") from error
        except BotoCoreError as error:
            raise HTTPException(502, str(error)) from error

    # T7.10: the Observability triage helper agent; it explains findings and never changes, revokes or resolves anything.
    @router.post("/v1/observer/triage", response_model=Proposal)
    def observability_triage(request: HelperAgentRequest, principal: Principal, http: Request) -> Proposal:
        return run_helper_agent("observability_triage", request, principal, state=state,
                                authorize_scope=authorize_scope, http=http)

    @router.post("/v1/observer/findings", response_model=Finding, status_code=201)
    def raise_finding(request: FindingRequest, principal: Principal,
                      idempotency_key: Annotated[str | None, Header(min_length=1, max_length=512)] = None):
        principal.require("findings:raise")
        authorization = authorize_scope(principal, "findings:raise", request.application_ref)
        if not idempotency_key:
            raise HTTPException(400, "Idempotency-Key is required.")
        return plane.raise_finding(state, request, actor=principal.identity.subject_key,
            authorization=authorization, dispatcher=dispatcher_from_environment(), key=idempotency_key)

    @router.get("/v1/observer/findings", response_model=list[Finding])
    def list_findings(principal: Principal, application_ref: str | None = Query(default=None, max_length=512)):
        principal.require("fleet:read")
        allowed = authorized_applications(principal, "fleet:read")
        return sorted((finding for finding in state.findings.values() if finding.application_ref in allowed
                       and application_ref in (None, finding.application_ref)),
                      key=lambda finding: finding.raised_at, reverse=True)

    @router.get("/v1/execute/telemetry-views", response_model=TelemetryViewsPlan)
    def telemetry_views(principal: Principal):
        rows = view(principal, "execute:read").rows
        return plane.telemetry_views(rows, state.application_ownership, plane.ObserverConfig.from_environment())

    @router.post("/v1/execute/telemetry-views", response_model=TelemetryViewsResult)
    def create_telemetry_views(request: TelemetryViewsApply, principal: Principal):
        principal.require("execute:prepare")
        config = plane.ObserverConfig.from_environment()
        plan = plane.telemetry_views(view(principal, "execute:read").rows, state.application_ownership, config)
        if plan.digest != request.expected_digest:
            raise HTTPException(409, "The telemetry views changed. Review the plan again.")
        if os.getenv("AIGP_OBSERVER_DASHBOARDS") != "cloudwatch":
            raise HTTPException(503, "CloudWatch dashboards are not enabled for this Console.")
        from aigp_console_api.providers.aws import observability as provider

        writer = provider.dashboard_writer()
        for dashboard in plan.dashboards:
            writer.put(dashboard.name, dashboard.body)
        names = tuple(dashboard.name for dashboard in plan.dashboards)
        base = plane.console_base(config.region, config)
        return TelemetryViewsResult(digest=plan.digest, dashboards=names, links=tuple(
            NativeLink(kind="metrics", label=name, url=f"{base}#dashboards/dashboard/{name}") for name in names))

    return router


__all__ = ["observability_router"]
