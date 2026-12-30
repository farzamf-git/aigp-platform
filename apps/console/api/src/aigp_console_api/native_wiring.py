"""Composition for native Execute and Check it's live: the hosted wiring from the environment, or None.

The approved (approval, settings artifact) pairs come from lane P5's records: ``state.native_approvals``
("<use_case_ref>@<version>") and the settings artifacts they name in ``state.settings_changes`` (by digest). A use case's binding is derived from its newest approved settings artifact: the Gateway target name and the
client IDs of its ``$.context.jwt.client_id`` rate-limit entries (the ``*`` default entry names no client).
"""
from __future__ import annotations

from aigp_console_api import audit_chain, gateway_binding, native_model_routes
from aigp_console_api.native_execute import NativeExecute, UseCaseBinding

CLIENT_KEY = "$.context.jwt.client_id"


def approvals_from_state(state):
    def approvals(use_case_ref: str):
        found = sorted((item for item in state.native_approvals.values() if item.use_case_ref == use_case_ref),
                       key=lambda item: item.version)
        return tuple((item, state.settings_changes[item.settings_artifact_digest]) for item in found
                     if item.settings_artifact_digest in state.settings_changes)
    return approvals


def binding_from(approvals, gateway_arn, policy_engine_id):
    """``gateway_arn()`` reads the one Gateway's ARN (GetGateway) only when a binding is needed; ``policy_engine_id()``
    reads the engine per use (the active record, 60 s cache), so a swap-engine reaches a warm Lambda."""
    def binding(use_case_ref: str) -> UseCaseBinding | None:
        approved = approvals(use_case_ref)
        if not approved:
            return None
        settings = approved[-1][1]
        clients = sorted({value for limit in settings.rate_limits if CLIENT_KEY in limit.dimension_keys
                          for entry in limit.entries
                          if (value := entry.values[limit.dimension_keys.index(CLIENT_KEY)]) != "*"})
        return UseCaseBinding(gateway_arn=gateway_arn(), policy_engine_id=policy_engine_id(),
                              client_ids=tuple(clients), target_name=settings.gateway_target.name)
    return binding


class StateAudit:
    """P5's create-only SHA-256 audit chain, one chain per use case (the scope a settings run verifies)."""

    def __init__(self, state) -> None:
        self.state = state

    def append(self, *, action, subject_ref, actor_ref, payload):
        return audit_chain.append(self.state, scope_ref=subject_ref, action=action, subject_ref=subject_ref,
                                  actor_ref=actor_ref, payload=payload)


def settings_runner_for(state, environ, applier=None):
    """Rollback re-runs an approved artifact through P5's settings runner (assert account, digest, StartDeployment)."""
    from fastapi import HTTPException

    from aigp_console_api import settings_runner

    def run(use_case_ref: str, digest: str, actor: str):
        artifact = state.settings_changes[digest]
        try:
            config = settings_runner.config_from_environment(environ)
            appconfig, sts = settings_runner.clients(config, environ)
            return settings_runner.run(state, artifact, appconfig=appconfig, sts=sts, config=config, actor=actor,
                                       applier=applier(use_case_ref) if applier else None)
        except settings_runner.RunRefused as error:
            raise HTTPException(409, str(error)) from error
    return run


def native_execute_from_environment(state, environ, *, runner=None, audit=None) -> NativeExecute | None:
    from aigp_console_api.providers.aws.native_agentcore import agentcore_reads_from_environment

    reads = agentcore_reads_from_environment(environ)
    if reads is None:
        return None
    approvals = approvals_from_state(state)
    return NativeExecute(reads, binding=binding_from(approvals, lambda: reads.gateway()["gatewayArn"],
                                                     lambda: reads.policy_engine_id),
                         audit=audit or StateAudit(state), approvals=approvals,
                         runner=runner or settings_runner_for(
                             state, environ, getattr(deployer_from_environment(state, environ), "applier", None)),
                         environ=environ,
                         deploy_steps=lambda digest: getattr(state.native_candidates.get(digest), "deploy_steps", ()),
                         placeholders=lambda ref: placeholders(state, environ, ref))


def placeholders(state, environ, use_case_ref: str) -> dict[str, str]:
    """The deploy-step values this Console knows besides the approval: the use case's environment and Gateway caller
    client, the Gateway, the Region and the shared pool. A value it does not know stays unfilled, and the plan then
    refuses to print the step."""
    from aigp.shared.identity.authentication.cognito import cognito_pool

    record = state.use_cases.get(use_case_ref.removeprefix("use-case:"))
    try:
        pool = cognito_pool(environ.get("AIGP_CONSOLE_JWT_ISSUER", "")).pool_id
    except ValueError:
        pool = ""
    active = gateway_binding.active_record(environ)
    gateway_id = gateway_binding.value(environ, "AIGP_HUB_GATEWAY_ID")
    known = {"{{environment}}": record.environments[0] if record and record.environments else "",
             "{{gateway_id}}": gateway_id, "{{region}}": environ.get("AWS_REGION", ""),
             # The kit's Runtime admits the active and the previous Gateway, so a swap needs no second kit deploy.
             "{{gateway_record}}": (environ.get(gateway_binding.PARAMETER_ENV) or "").strip() if active else "",
             "{{allowed_gateway_ids}}": ",".join(dict.fromkeys(filter(None, (
                 gateway_id, active.previous_gateway_id if active else "")))),
             "{{user_pool_id}}": pool, "{{gateway_client_id}}": (record.use_case.gateway_client_id or "") if record else "",
             # shortcut: the stage registries are listed in CD order; the demo environment acts as Prod, so the
             # last one. Name the stage per environment when an environment other than demo onboards.
             "{{registry_arn}}": ([*filter(None, environ.get("AIGP_AGENT_REGISTRY_ARNS", "").split(","))] or [""])[-1]}
    return {key: value for key, value in known.items() if value}


def deployer_from_environment(state, environ):
    """Deploy approved stack as aigp-<environment>-executor; None without the account (deploy answers 503)."""
    account, region = environ.get("AIGP_CONSOLE_ACCOUNT_ID", ""), environ.get("AWS_REGION", "")
    if not account or not region:
        return None
    from aigp_console_api.control_sets import in_effect
    from aigp_console_api.native_deploy import StackDeploy, executor_session_factory

    def values(use_case_ref: str) -> dict[str, str]:
        known = {key.strip("{}"): value for key, value in placeholders(state, environ, use_case_ref).items()}
        approvals = approvals_from_state(state)(use_case_ref)
        candidate = state.native_candidates.get(approvals[-1][0].settings_artifact_digest) if approvals else None
        bundle = candidate.bundle if candidate else None
        environment = known.get("environment", "")
        return {**known, "identity_stack": f"aigp-{environment}-identity",
                "permissions_boundary": f"arn:aws:iam::{account}:policy/aigp-{environment}-boundary",
                "bundle_bucket": environ.get("AIGP_NATIVE_BUNDLE_BUCKET", ""),
                **({"bundle_code_key": bundle.code_key, "bundle_code_version": bundle.code_version_id,
                    "bundle_documents_prefix": bundle.documents_prefix} if bundle else {})}

    def applier(use_case_ref: str):
        """The settings applier as the executor (no wait for ACTIVE: the run answers inside the API's 29 s)."""
        from aigp.shared.aws import sdk_config
        from aigp_console_api.settings_extension import Applier, engine_and_gateway

        record = state.use_cases.get(use_case_ref.removeprefix("use-case:"))
        environment = record.environments[0] if record and record.environments else ""
        ids = engine_and_gateway(environ)
        if ids is None:
            raise RuntimeError("AIGP_POLICY_ENGINE and AIGP_HUB_GATEWAY_ID must name the engine and the Gateway")
        session = executor_session_factory(f"arn:aws:iam::{account}:role/aigp-{environment}-executor", region)()
        return Applier(client=session.client("bedrock-agentcore-control", config=sdk_config(
            connect_timeout=3, read_timeout=10)), engine_id=ids[0], gateway_id=ids[1],
                       region=region, wait=False, gateway_arn=gateway_binding.value(environ, "AIGP_GATEWAY_ARN"))

    # Deep-link values for the deploy view. shortcut: both names follow the templates' own patterns (console.yaml
    # "<stack>-worker", shared-services.yaml "<GatewayName>-settings-apply", a Gateway ID is "<name>-<suffix>"); read
    # them from outputs if those patterns change.
    api, gateway = environ.get("AWS_LAMBDA_FUNCTION_NAME", ""), gateway_binding.value(environ, "AIGP_HUB_GATEWAY_ID")
    links = {"region": region, "worker_function": f"{api.removesuffix('-api')}-worker" if api.endswith("-api") else "",
             "settings_function": f"{gateway.rsplit('-', 1)[0]}-settings-apply" if "-" in gateway else ""}

    def deployer(use_case_ref: str):
        record = state.use_cases.get(use_case_ref.removeprefix("use-case:"))
        environment = record.environments[0] if record and record.environments else ""
        role = f"arn:aws:iam::{account}:role/aigp-{environment}-executor"
        return StackDeploy(session=executor_session_factory(role, region), values=values,
                           tags={"aigp:environment": environment, "aigp:project": "AIGP", "aigp:owner": "build",
                                 "aigp:managed-by": "cloudformation", "aigp:capability": "use-case",
                                 "aigp:stage": "prod"}, routes=native_model_routes.config_from_environment(environ),
                           controls=lambda ref: in_effect(state, ref), links=links)
    deployer.applier = applier
    return deployer


__all__ = ["StateAudit", "deployer_from_environment", "approvals_from_state", "settings_runner_for", "binding_from", "native_execute_from_environment"]
