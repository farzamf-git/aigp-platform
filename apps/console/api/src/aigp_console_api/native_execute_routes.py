"""Native Execute (P6) and Check it's live / metrics (P7) routes. Execute agents (deployment_planning, iam_review,
observability_triage) run at their journey step: advisory only, SSE when asked (``Accept: text/event-stream``).
"""
from __future__ import annotations

import json
import time
from datetime import UTC, datetime, timedelta
from typing import Annotated, Literal

from fastapi import APIRouter, Depends, Header, HTTPException, Query
from fastapi.responses import StreamingResponse

from aigp_console_api import audit_chain, registry_visibility
from aigp_console_api.auth import ConsolePrincipal, resolve_principal
from aigp_console_api.build_review_routes import HelperAgentRequest, Proposal, run_helper_agent
from aigp_console_api.native_contracts import (
    ForbidAction,
    NativeAskRequest,
    NativeLiveCheckResult,
    NativeMetricsRead,
    NativeOnboardingPlan,
    NativeRollbackRequest,
    PauseForbidRequest,
    PauseForbidState,
    SettingsSaveResult,
    StackDeployState,
)
from aigp_console_api.native_execute import forbid_labels
from aigp_console_api.providers.aws.native_agentcore import policy_block_rows, span_decisions

Principal = Annotated[ConsolePrincipal, Depends(resolve_principal)]
Ref = Annotated[str, Query(min_length=1, max_length=512, pattern=r"\S")]


EXECUTE_AGENTS = {"onboarding": ("deployment_planning", "iam_review"), "check-live": ("observability_triage",),
                  "pause": ("observability_triage",)}
METRICS_WINDOW = timedelta(hours=24)  # Policy decisions and throttles: today's traffic, not only the last hour


def _sse(events):
    return "".join(f"event: {name}\ndata: {json.dumps(body, default=str)}\n\n" for name, body in events)


def native_execute_router(execute=None, access=None, *, reads=None, legacy=None, state=None,
                          clock=lambda: datetime.now(UTC), deployer=None) -> APIRouter:
    """``execute``: native_execute.NativeExecute (None: 503); ``access``: the Console's scope checks; ``reads``:
    native_agentcore.AgentCoreReads (None: rows UNKNOWN); ``legacy``: live_onboarding.LiveOnboarding."""
    router = APIRouter(tags=["Native enforcement"])

    def onboarded(plan):
        """The plan, marked Onboarded when a passing Check it's live was recorded on its approved template."""
        if state is None:
            return plan
        digest = plan.approval.stack_artifact.template_digest
        passed = [record.recorded_at for record in audit_chain.chain(state, plan.approval.use_case_ref).records
                  if record.action == "onboarding.live" and record.subject_ref == digest]
        return plan.model_copy(update={"onboarded_at": passed[-1]}) if passed else plan

    def need(principal, action: str, scope: str):
        principal.require(action)
        if access is None:
            raise HTTPException(503, "Scope checks are not configured for this Console.")
        access.authorize_scope(principal, action, scope)
        if execute is None:
            raise HTTPException(503, "Native Execute is not configured (AIGP_HUB_GATEWAY_ID, AIGP_POLICY_ENGINE).")

    def read_action(principal) -> str:
        """The Controller reads Native use cases (Candidate reviews, for Resume) with control:read alone."""
        return "control:read" if "control:read" in principal.actions and "execute:read" not in principal.actions \
            else "execute:read"

    @router.get("/v1/execute/native/pause", response_model=PauseForbidState)
    def pause_state(use_case_ref: Ref, principal: Principal, action: ForbidAction = ForbidAction.PAUSE,
                    tool_name: str | None = Query(None, min_length=1, max_length=256)):
        """Whether one forbid of the use case is live (PAUSED), being applied (PENDING) or unknown."""
        need(principal, read_action(principal), use_case_ref)
        return execute.state(use_case_ref, action, tool_name)

    @router.post("/v1/execute/native/forbids", response_model=PauseForbidState)
    def write_forbid(body: PauseForbidRequest, principal: Principal):
        """Executor: pause, drain or disable one tool (one Cedar forbid, PENDING until ACTIVE, audited)."""
        need(principal, "execute:resilience", body.use_case_ref)
        return execute.forbid(body, principal.identity.subject_key)

    @router.post("/v1/execute/native/forbids/resume", response_model=PauseForbidState)
    def resume(body: PauseForbidRequest, principal: Principal):
        """Controller only: delete the forbid (Human review resumes an automatic pause), audited."""
        need(principal, "control:activate", body.use_case_ref)
        return execute.resume(body, principal.identity.subject_key)

    @router.get("/v1/execute/native/onboarding", response_model=list[NativeOnboardingPlan])
    def onboarding_plans(principal: Principal):
        """Execute > Onboarding (and the Controller's Native use cases, for Resume): the newest approved plan of every
        use case the caller may read."""
        action = read_action(principal)
        principal.require(action)
        if access is None or execute is None:
            raise HTTPException(503, "Native Execute is not configured (AIGP_HUB_GATEWAY_ID, AIGP_POLICY_ENGINE).")
        refs = sorted({item.use_case_ref for item in (state.native_approvals.values() if state else ())
                       if item.use_case_ref.startswith("use-case:")})
        return [onboarded(execute.plan(ref)) for ref in refs if access.permitted_scope(principal, action, ref)]

    @router.get("/v1/execute/native/onboarding/{use_case_ref}", response_model=NativeOnboardingPlan)
    def onboarding_plan(use_case_ref: str, principal: Principal, version: int | None = Query(None, ge=1)):
        """Both approved artifacts, their digests and the exact commands (v<N-1> for a rollback redeploy)."""
        need(principal, "execute:read", use_case_ref)
        return onboarded(execute.plan(use_case_ref, version))

    def deploy_target(principal, action: str, use_case_ref: str):
        """The newest approval, its candidate and a StackDeploy as the executor (None: 503)."""
        need(principal, action, use_case_ref)
        if deployer is None:
            raise HTTPException(503, "Deploy approved stack is not configured (AIGP_CONSOLE_ACCOUNT_ID)")
        approved = execute.approvals(use_case_ref)
        if not approved:
            raise HTTPException(404, "No approved artifacts for this use case: nothing is allowed to deploy.")
        approval = approved[-1][0]
        return approval, state.native_candidates.get(approval.settings_artifact_digest), deployer(use_case_ref)

    def deploying(call):
        from aigp_console_api.native_deploy import DeployRefused

        try:
            return call()
        except DeployRefused as error:
            raise HTTPException(409, str(error)) from error
        except Exception as error:  # the AWS error verbatim; nothing is hidden or retried
            raise HTTPException(502, f"{type(error).__name__}: {error}"[:2048]) from error

    @router.get("/v1/execute/native/deploys/{use_case_ref}", response_model=StackDeployState)
    def deploy_state(use_case_ref: str, principal: Principal):
        """Deploy approved stack: the change set and the stack, as the executor reads them."""
        approval, candidate, deploy = deploy_target(principal, "execute:read", use_case_ref)
        return deploying(lambda: deploy.state(approval, candidate))

    @router.post("/v1/execute/native/deploys/{use_case_ref}/change-set", response_model=StackDeployState)
    def deploy_change_set(use_case_ref: str, principal: Principal, poll: bool = False):
        """Create the change set from the approved template (its SHA-256 must be the approved digest). A new model
        route answers ``route_pending`` first; call again with ``poll=true`` until the change set is created."""
        approval, candidate, deploy = deploy_target(principal, "execute:promote", use_case_ref)
        return deploying(lambda: deploy.create_change_set(approval, candidate, poll))

    @router.post("/v1/execute/native/deploys/{use_case_ref}/execute", response_model=StackDeployState)
    def deploy_execute(use_case_ref: str, principal: Principal):
        """Execute the change set the Executor reviewed."""
        approval, _candidate, deploy = deploy_target(principal, "execute:promote", use_case_ref)
        return deploying(lambda: deploy.execute(approval))

    @router.post("/v1/execute/native/deploys/{use_case_ref}/retire", response_model=StackDeployState)
    def deploy_retire(use_case_ref: str, principal: Principal):
        """Retire an older generation: delete its stack, then mark its record retired (audited). The record stays."""
        from aigp_console_api import use_case_registry

        approval, _candidate, deploy = deploy_target(principal, "execute:promote", use_case_ref)
        use_case_id = use_case_ref.removeprefix("use-case:")
        if state is None:
            raise HTTPException(503, "Console state is not configured.")
        use_case_registry.retire_check(state, use_case_id)  # refuse before any delete
        result = deploying(lambda: deploy.retire(approval))
        use_case_registry.retire(state, use_case_id, principal.identity.subject_key, approval.stack_artifact.stack_name)
        return result

    @router.post("/v1/execute/native/ask/{use_case_ref}")
    def ask(use_case_ref: str, body: NativeAskRequest, principal: Principal) -> dict:
        """One question through the Gateway as the use case's caller client; the answer as the agent gave it."""
        approval, _candidate, deploy = deploy_target(principal, "execute:promote", use_case_ref)
        record = state.use_cases.get(use_case_ref.removeprefix("use-case:"))
        settings = execute.approvals(use_case_ref)[-1][1]
        if record is None or not record.use_case.gateway_client_id or settings.gateway_target is None:
            raise HTTPException(409, "The use case names no Gateway caller client or target")
        from aigp.shared.identity.authentication.cognito import cognito_pool

        environ = execute.environ
        gateway = execute.client.gateway()["gatewayUrl"] if hasattr(execute.client, "gateway") else ""
        return deploying(lambda: deploy.ask(pool_id=cognito_pool(environ.get("AIGP_CONSOLE_JWT_ISSUER", "")).pool_id,
                                            client_id=record.use_case.gateway_client_id, gateway_url=gateway,
                                            target=settings.gateway_target.name, question=body.question,
                                            max_tokens=body.max_tokens))

    def cap_probe(use_case_ref: str, settings):
        """Check it's live's route cap row: one question as the caller client with the given max_tokens."""
        record = state.use_cases.get(use_case_ref.removeprefix("use-case:")) if state is not None else None
        if settings.model_route is None or deployer is None or record is None or settings.gateway_target is None \
                or not record.use_case.gateway_client_id:
            return None
        from aigp.shared.identity.authentication.cognito import cognito_pool

        def probe(max_tokens: int) -> dict:
            environ = execute.environ
            gateway = execute.client.gateway()["gatewayUrl"] if hasattr(execute.client, "gateway") else ""
            return deployer(use_case_ref).ask(
                pool_id=cognito_pool(environ.get("AIGP_CONSOLE_JWT_ISSUER", "")).pool_id,
                client_id=record.use_case.gateway_client_id, gateway_url=gateway,
                target=settings.gateway_target.name, question="Route cap check: answer OK.", max_tokens=max_tokens)
        return probe

    @router.get("/v1/control/native/registry-record/{use_case_ref}")
    def registry_record(use_case_ref: str, principal: Principal) -> dict:
        """Control > Registry: the stack-owned Agent Registry record of a native use case (GetRegistryRecord, the
        same read as Check it's live's registry-record row); 404 when the approved stack owns none yet."""
        need(principal, "control:read", use_case_ref)
        approved = execute.approvals(use_case_ref)
        if not approved or reads is None:
            raise HTTPException(404, "No approved stack for this use case")
        try:
            record = reads.registry_record(approved[-1][0].stack_artifact.stack_name)
        except Exception as error:  # the AWS error verbatim
            raise HTTPException(502, f"{type(error).__name__}: {error}"[:2048]) from error
        if record is None:
            raise HTTPException(404, "The approved stack owns no Agent Registry record")
        return {key: record.get(key) for key in ("name", "recordId", "recordArn", "registryArn", "status",
                                                 "description", "recordType", "updatedAt")}

    @router.get("/v1/control/native/policies/{use_case_ref}")
    def live_policies(use_case_ref: str, principal: Principal) -> list[dict]:
        """Control > Policies and Guardrails: each approved Cedar policy and guardrail rule as AgentCore Policy holds it
        now (ListPolicies, GetPolicy): its live status and Cedar text; a policy not on the engine reads MISSING."""
        need(principal, "control:read", use_case_ref)
        approved = execute.approvals(use_case_ref)
        if not approved or reads is None:
            raise HTTPException(404, "No approved settings for this use case")
        try:
            live = reads.policies()
        except Exception as error:  # the AWS error verbatim
            raise HTTPException(502, f"{type(error).__name__}: {error}"[:2048]) from error
        settings = approved[-1][1]
        return [{"name": spec.name, "kind": kind, "status": (live.get(spec.name) or {}).get("status") or "MISSING",
                 "statement": (live.get(spec.name) or {}).get("statement")}
                for kind, specs in (("cedar", settings.cedar_policies), ("guardrail", settings.guardrail_rules))
                for spec in specs]

    @router.get("/v1/control/native/catalogue")
    def catalogue(principal: Principal) -> list[dict]:
        """Control > Catalogue: the Agent Registry record each approved native use case's stack owns (GetRegistryRecord),
        one row per record with its spoke, filtered by registry_visibility (the caller's readable scopes and the
        allowed record kinds). A record that cannot be read is a row with its error, never left out silently."""
        principal.require("control:read")
        if access is None or execute is None or state is None:
            raise HTTPException(503, "Native Execute is not configured (AIGP_HUB_GATEWAY_ID, AIGP_POLICY_ENGINE).")
        try:
            kinds = registry_visibility.allowed_kinds(state)
        except registry_visibility.RegistryKindsInvalid as error:
            raise HTTPException(503, str(error)) from error
        refs = sorted({item.use_case_ref for item in state.native_approvals.values()
                       if item.use_case_ref.startswith("use-case:")
                       and access.permitted_scope(principal, "control:read", item.use_case_ref)})
        rows, unreadable = [], []
        for ref in refs:
            head = state.use_cases.get(ref.removeprefix("use-case:"))
            spoke = head.use_case.spoke_ref if head is not None else None
            approved = execute.approvals(ref)
            try:
                record = reads.registry_record(approved[-1][0].stack_artifact.stack_name) if approved and reads else None
            except Exception as error:  # the AWS error verbatim, on the row
                record = {"error": f"{type(error).__name__}: {error}"[:2048]}
            if record is None:
                continue
            if "error" in record:
                unreadable.append({"name": None, "record_type": None, "use_case": ref, "spoke": spoke, "status": None,
                                   "updated_at": None, "record": record})
                continue
            rows.append({"name": record.get("name"), "record_type": record.get("recordType"),
                         "use_case": ref, "spoke": spoke, "status": record.get("status"),
                         "updated_at": record.get("updatedAt"),
                         "record": record})
        visible = registry_visibility.visible_records(rows, scopes=refs, hub_scope_ref=None, kinds=kinds)
        return [{key: value for key, value in item.items() if key != "signature"} for item in visible] + unreadable

    @router.post("/v1/execute/native/rollback", response_model=SettingsSaveResult)
    def rollback(body: NativeRollbackRequest, principal: Principal):
        """Run the v<N-1> settings artifact; the stack is redeployed from GET onboarding?version=N-1."""
        need(principal, "execute:resilience", body.use_case_ref)
        return execute.rollback(body, principal.identity.subject_key)

    @router.post("/v1/execute/native/check-live/{use_case_ref}", response_model=NativeLiveCheckResult)
    def check_live(use_case_ref: str, principal: Principal):
        """Native Check it's live: every row against the approved artifacts; unknown is fail."""
        from aigp_console_api.native_live_check import check_live as run_check

        need(principal, "execute:read", use_case_ref)
        approved = execute.approvals(use_case_ref)
        if not approved:
            raise HTTPException(404, "No approved artifacts for this use case.")
        approval, settings = approved[-1]
        probe = cap_probe(use_case_ref, settings)
        from aigp_console_api.control_sets import in_effect

        try:
            controls = in_effect(state, use_case_ref) if state is not None else None
        except LookupError:
            controls = None  # the rows say UNKNOWN
        result = run_check(approval, settings, reads, legacy, principal.identity.subject_key, clock(),
                           controls=controls, **({"cap_probe": probe} if probe else {}))
        if result.live and state is not None:  # Onboarded: the passing check is the audit record of it
            audit_chain.append(state, scope_ref=use_case_ref, action="onboarding.live",
                               subject_ref=approval.stack_artifact.template_digest,
                               actor_ref=principal.identity.subject_key,
                               payload={"approval_version": approval.version, "checked_at": str(result.checked_at)})
        return result

    @router.get("/v1/execute/native/metrics", response_model=NativeMetricsRead)
    def metrics(use_case_ref: Ref, principal: Principal):
        """Policy Allow/Deny outcomes (one per question, over the target and its model-route calls) and Gateway
        throttles of a use case in the last 24 hours, counted from the Gateway's AgentCore spans (native_agentcore.span_decisions: the Gateway metrics name no client and an HTTP
        target's requests no tool). ``policy_blocks``: the per-Policy CloudWatch counts of the use case (policy_block_rows), its Execute
        forbids (pause, drain, disable-tool) as kind "tool"."""
        need(principal, read_action(principal), use_case_ref)
        end = clock()
        start = end - METRICS_WINDOW
        base = {"use_case_ref": use_case_ref, "window_start": start, "window_end": end, "observed_at": end}
        binding = execute.binding(use_case_ref) if reads is not None else None
        if binding is None:
            return NativeMetricsRead(status="unavailable", reason="no AgentCore reads or approved binding", **base)
        try:
            sums = span_decisions(reads.gateway_spans(start, end), binding.target_name)
        except Exception as error:  # the AWS error verbatim; unknown, never 0
            return NativeMetricsRead(status="unavailable", reason=f"{type(error).__name__}: {error}", **base)
        if sums is None:
            return NativeMetricsRead(status="unavailable", reason="The Gateway wrote no span to aws/spans in the last "
                                     "24 hours: no traffic and tracing off look the same, so the counts are unknown",
                                     **base)
        try:  # read apart: a CloudWatch fault leaves the span counts standing and the blocks unknown, never 0
            approved = execute.approvals(use_case_ref)
            forbids = forbid_labels(use_case_ref, approved[-1][1]) if approved else {}
            blocks = {"policy_blocks": policy_block_rows(reads.policy_metric_sums(start, end), use_case_ref, forbids)}
        except Exception as error:
            blocks = {"policy_blocks_reason": f"{type(error).__name__}: {error}"}
        return NativeMetricsRead(status="available", allow_decisions=sums["AllowDecisions"],
                                 deny_decisions=sums["DenyDecisions"],
                                 no_determining_policies=sums["NoDeterminingPolicies"], throttles=sums["Throttles"],
                                 **blocks, **base)

    @router.post("/v1/execute/native/agents/{step}/{agent_id}", response_model=Proposal, responses={
        200: {"content": {"text/event-stream": {"schema": {"type": "string"}}}}})
    def execute_agent(step: Literal["onboarding", "check-live", "pause"], agent_id: str, body: HelperAgentRequest,
                      principal: Principal, accept: Annotated[str | None, Header()] = None):
        """One advisory agent at its Execute step. SSE events step/token/final/error with
        ``Accept: text/event-stream``, else the Proposal JSON. shortcut: the one-shot runner (P5's streaming runner
        is not on main yet), so a stream carries only ``final`` or ``error``; switch to the streaming runner then."""
        if agent_id not in EXECUTE_AGENTS[step]:
            raise HTTPException(404, f"{agent_id} does not run at Execute {step}")
        if access is None:
            raise HTTPException(503, "Scope checks are not configured for this Console.")
        started = time.monotonic()
        stream = "text/event-stream" in (accept or "")
        try:
            proposal = run_helper_agent(agent_id, body, principal, state=state, authorize_scope=access.authorize_scope)
        except HTTPException as error:
            if not stream or error.status_code in {401, 403}:
                raise
            return StreamingResponse(iter([_sse([("error", {"reason": str(error.detail)})])]),
                                     media_type="text/event-stream")
        if not stream:
            return proposal
        final = {"proposal": proposal.model_dump(mode="json"),
                 "duration_ms": int((time.monotonic() - started) * 1000), "trace_url": None}
        return StreamingResponse(iter([_sse([("final", final)])]), media_type="text/event-stream")

    return router


__all__ = ["native_execute_router"]
