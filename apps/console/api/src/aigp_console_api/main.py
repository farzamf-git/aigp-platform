"""FastAPI entry point for the AIGP Console."""

from __future__ import annotations

import math
import os
from typing import Annotated

import uvicorn
from fastapi import Depends, FastAPI
from fastapi.encoders import jsonable_encoder
from fastapi.exceptions import RequestValidationError
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse
from mangum import Mangum

from aigp_console_api import (
    enterprise,
)
from aigp_console_api.adoption import apply_configured_adoption
from aigp_console_api.auth import ConsolePrincipal, development_auth, resolve_principal
from aigp_console_api.integrations import dispatcher_from_environment
from aigp_console_api.services import BuildService, ControlService, ExecuteService
from aigp_console_api.state import ConsoleState, state_from_environment
from aigp_console_api.work import load_extension

Principal = Annotated[ConsolePrincipal, Depends(resolve_principal)]




def create_app(state: ConsoleState | None = None) -> FastAPI:
    """Build the Console FastAPI app and wire its routers."""
    from aigp_console_api.authorization_configuration import validate_configured_authorization
    from aigp_console_api.hosted_settings import apply_hosted_settings

    apply_hosted_settings()
    validate_configured_authorization()
    state = state or state_from_environment()
    apply_configured_adoption(state)
    enterprise.seed_governance(state)
    dispatcher = dispatcher_from_environment()
    from aigp_console_api.control_bundles import publisher_from_environment
    from aigp_console_api.use_case_registry import RecordReader

    records = RecordReader(state)
    bundle_publisher = publisher_from_environment(record_keys=records.key_arns)
    control = ControlService(state, bundle_publisher=bundle_publisher)
    build = BuildService(state, dispatcher=dispatcher)
    execute = ExecuteService(state)
    # No route signs approvals since the deploy lifecycle left (5.6); a bad issuer reference still stops startup.
    if os.getenv("AIGP_CONSOLE_APPROVAL_ISSUER"):
        load_extension("AIGP_CONSOLE_APPROVAL_ISSUER")
    app = FastAPI(
        title="AIGP Console API",
        version="1.0.0",
        description="Control, Build, and Execute plane composition API.",
    )
    app.state.console_state = state
    app.state.use_case_records = records  # T8.5b: grants, try targets and keys from the registry records
    from aigp_console_api.onboarding.service import service_from_environment

    onboarding = service_from_environment(state)
    app.state.onboarding_service = onboarding  # temporal_routes reads it
    from aigp_console_api.temporal_routes import register_temporal_routes

    register_temporal_routes(app, state)

    @app.exception_handler(RequestValidationError)
    async def invalid_request(request, error):
        if request.url.path.startswith(("/v1/onboarding/", "/v1/operations/temporal/")):
            capability = "temporal" if request.url.path.startswith("/v1/operations/temporal/") else "onboarding"
            def field_path(item):
                parts = [str(part)[:128] for part in item["loc"]]
                boundary = 3 if parts[:2] == ["body", "payload"] else 2
                if item["type"] == "extra_forbidden":
                    parts[-1] = "[undeclared]"
                safe = parts[:boundary]
                if item["type"] == "extra_forbidden" and len(parts) > boundary:
                    safe.append("[undeclared]")
                return safe

            # New closed DTOs never echo submitted values (including accidental
            # secrets and rejected extra fields) into error payloads or helpers.
            return JSONResponse(status_code=422, content={"detail": {
                "code": capability + "_field_invalid",
                "message": "One or more fields do not match the approved schema.",
                "retriable": False, "owning_capability": capability,
                "field_errors": [
                    {"path": field_path(item),
                     "reason_code": item["type"]}
                    for item in error.errors()
                ],
            }})
        # Python's JSON decoder can accept non-finite numeric input. Keep its
        # rejection a client error instead of failing to serialize the error.
        def safe(value):
            if isinstance(value, float) and not math.isfinite(value):
                return str(value)
            if isinstance(value, dict):
                return {key: safe(item) for key, item in value.items()}
            if isinstance(value, (list, tuple)):
                return [safe(item) for item in value]
            return value

        return JSONResponse(status_code=422, content={"detail": safe(jsonable_encoder(error.errors()))})

    @app.middleware("http")
    async def private_response(request, call_next):
        response = await call_next(request)
        if request.url.path.startswith("/v1/"):
            response.headers["Cache-Control"] = "private, no-store"
        return response

    configured_origins = tuple(
        item.strip()
        for item in os.getenv("AIGP_CONSOLE_CORS_ORIGINS", "").split(",")
        if item.strip()
    )
    if development_auth():
        configured_origins = configured_origins or (
            "http://localhost:5173",
            "http://127.0.0.1:5173",
        )
    if configured_origins:
        app.add_middleware(
            CORSMiddleware,
            allow_origins=list(configured_origins),
            allow_credentials=False,
            allow_methods=["GET", "POST", "PATCH", "PUT"],
            allow_headers=[
                "Authorization",
                "Content-Type",
                "Idempotency-Key",
                "X-AIGP-Subject",
                "X-AIGP-Actions",
                "X-AIGP-Scopes",
            ],
        )

    from aigp_console_api.assistant_routes import assistant_router
    from aigp_console_api.build_routes import build_router
    from aigp_console_api.control_routes import control_router
    from aigp_console_api.enterprise_routes import enterprise_router
    from aigp_console_api.execute_routes import execute_router
    from aigp_console_api.job_routes import job_router
    from aigp_console_api.operations_routes import operations_reads, operations_router
    from aigp_console_api.scope_access import scope_access
    from aigp_console_api.session_routes import session_router

    access = scope_access(state, onboarding)
    authorize_scope, permitted_scope = access.authorize_scope, access.permitted_scope
    authorized_applications = access.authorized_applications
    from aigp_console_api.native_traffic import NativeTrafficReader
    from aigp_console_api.providers.aws.native_agentcore import agentcore_reads_from_environment

    native_traffic = NativeTrafficReader(state, agentcore_reads_from_environment(os.environ))
    reads = operations_reads(state, onboarding, access, native_traffic)
    selected_enterprise_insights = reads.selected_enterprise_insights
    # Core routes keep their original registration order: session, then the plane areas.
    app.include_router(session_router(state, onboarding, access))
    app.include_router(enterprise_router(state, access))
    app.include_router(control_router(state, access, control))
    app.include_router(build_router(state, access, build))
    from aigp_console_api.executor_routes import OverridesWriter, overrides_publisher

    overrides = OverridesWriter(state, execute, overrides_publisher())  # DR20: the one overrides write path
    execute_routes, execute_views = execute_router(state, access, reads)
    app.include_router(execute_routes)
    app.include_router(operations_router(state, onboarding, access, reads))
    app.include_router(assistant_router(app, state, onboarding, access, reads, execute_views))
    app.include_router(job_router(state, access))
    from aigp_console_api.live_read_routes import live_read_router

    app.include_router(live_read_router(state, access, onboarding))

    # Package route modules: one include line each, kept alphabetical (plan 8.4).
    from aigp_console_api.admin_routes import admin_router
    from aigp_console_api.automatic_pause import automatic_pause_router
    from aigp_console_api.build_review_routes import build_review_router
    from aigp_console_api.control_bundle_routes import control_bundle_router
    from aigp_console_api.control_set_routes import control_set_router, control_set_store
    from aigp_console_api.cost_estimate_routes import cost_estimate_router
    from aigp_console_api.cost_rows import StateCostRows
    from aigp_console_api.executor_routes import executor_router
    from aigp_console_api.native_routes import live_reader_from_environment, native_router
    from aigp_console_api.observability_routes import observability_router
    from aigp_console_api.policy_routes import (
        gateway_policy_router,
        pause_forbids_from_environment,
        policy_service_from_environment,
    )
    from aigp_console_api.providers.aws.admin_identity import (
        identity_admin_from_environment,
        settings_from_environment,
    )
    from aigp_console_api.providers.aws.gateway_client import gateway_client_reader_from_environment
    from aigp_console_api.providers.aws.use_case_resources import (
        use_case_resources_from_environment,
    )
    from aigp_console_api.qualification import registry_from_environment
    from aigp_console_api.qualification_routes import qualification_router
    from aigp_console_api.spoke_routes import spoke_router
    from aigp_console_api.spokes import SpokeService
    from aigp_console_api.value_owner_routes import value_owner_router

    identity_admin = identity_admin_from_environment()
    app.include_router(admin_router(identity_admin, settings_from_environment(), state=state,
                                    live_resources=use_case_resources_from_environment(),
                                    gateway_clients=gateway_client_reader_from_environment(),
                                    gateway=agentcore_reads_from_environment(os.environ)))
    from aigp_console_api.live_onboarding import approved_digests

    app.include_router(build_review_router(state, authorize_scope, authorized_scopes=authorized_applications,
                                           signed_digests=lambda use_case_ref: approved_digests(state, use_case_ref)))
    app.include_router(control_bundle_router(state, authorize_scope, control))
    app.include_router(cost_estimate_router(state, authorize_scope))
    policies = policy_service_from_environment(state)
    app.include_router(gateway_policy_router(authorize_scope, policies))
    from aigp_console_api.native_wiring import deployer_from_environment
    from aigp_console_api.providers.aws.native_bundle import native_bundle_store_from_environment

    native_deployer = deployer_from_environment(state, os.environ)
    from aigp_console_api.native_wiring import settings_runner_for

    # A hub or spoke save applies each member use case's settings as the executor (the save is the approval).
    control_store = control_set_store(state, authorize_scope, overrides)
    app.include_router(control_set_router(state, authorize_scope, overrides, store=control_store,
                                          run=settings_runner_for(state, os.environ, getattr(
                                              native_deployer, "applier", None)) if native_deployer else None))
    app.include_router(native_router(state, authorize_scope, live_reader=live_reader_from_environment(),
                                     gateway_clients=gateway_client_reader_from_environment(),
                                     bundles=native_bundle_store_from_environment(),
                                     applier=getattr(native_deployer, "applier", None), directory=identity_admin,
                                     control_store=control_store))
    app.include_router(observability_router(state, insights=selected_enterprise_insights,
        authorized_applications=authorized_applications, authorize_scope=authorize_scope,
        native_traffic=native_traffic))
    from aigp_console_api.providers.aws.spoke_groups import spoke_groups_from_environment

    app.include_router(qualification_router(state, authorize_scope, registry_from_environment()))
    spokes = SpokeService(state, groups=spoke_groups_from_environment())
    from aigp_console_api.live_onboarding import (
        live_onboarding_from_environment,
        live_onboarding_router,
    )

    live_onboarding = live_onboarding_from_environment(state, onboarding)
    forbids = pause_forbids_from_environment(policies)
    app.include_router(executor_router(state, authorize_scope, permitted_scope, execute, overrides,
                                       forbids=forbids, rollbacks=live_onboarding))
    app.include_router(live_onboarding_router(access, live_onboarding))
    from aigp_console_api.native_wiring import native_execute_from_environment
    from aigp_console_api.providers.aws.native_agentcore import agentcore_reads_from_environment

    native = native_execute_from_environment(state, os.environ)
    from aigp_console_api.native_execute_routes import native_execute_router
    app.include_router(native_execute_router(native, access, reads=agentcore_reads_from_environment(os.environ),
                                             legacy=live_onboarding, state=state, deployer=native_deployer))
    from aigp_console_api.hub_records import hub_records_from_environment
    app.include_router(hub_records_from_environment(state, access))
    app.include_router(automatic_pause_router(state, authorize_scope, permitted_scope, overrides, forbids,
                                              cost=StateCostRows(state)))
    app.include_router(spoke_router(spokes, authorize_scope))
    app.include_router(value_owner_router())
    return app


app = create_app()


def api_gateway_base_path() -> str:
    """Return the configured API Gateway stage prefix in Mangum form."""

    configured = os.getenv("AIGP_CONSOLE_API_BASE_PATH", "/").strip()
    if not configured or configured == "/":
        return "/"
    return f"/{configured.strip('/')}"


handler = Mangum(
    app,
    lifespan="off",
    api_gateway_base_path=api_gateway_base_path(),
)


def run() -> None:
    """Serve the app locally on 127.0.0.1."""
    uvicorn.run("aigp_console_api.main:app", host="127.0.0.1", port=int(os.getenv("AIGP_CONSOLE_PORT", "8080")), reload=False)


if __name__ == "__main__":
    run()


__all__ = ["api_gateway_base_path", "app", "create_app", "handler", "run"]
