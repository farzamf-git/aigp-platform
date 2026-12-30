"""W5c: the Console journey of one use case through the API the UI calls, persona by persona (hermetic, dev auth).

Builder drafts the use case with its Gateway client ID (checked by one read), the Controller approves the record, the
Builder previews and submits both artifacts with the template text and deploy steps, the Controller (not the Builder)
checks and approves once, and Execute > Onboarding lists the approved plan with the kit's own steps. Every native
route is authorized on the use case's application scope (the one grant of its record).
"""
from __future__ import annotations

from types import SimpleNamespace

from fastapi import FastAPI
from fastapi.testclient import TestClient

from aigp_console_api.admin_routes import admin_router
from aigp_console_api.native_execute import HashChainAudit, NativeExecute
from aigp_console_api.native_execute_routes import native_execute_router
from aigp_console_api.native_routes import native_router
from aigp_console_api.native_wiring import approvals_from_state, binding_from
from aigp_console_api.providers.aws.gateway_client import GatewayClientReader, GatewayClientRefused
from aigp_console_api.scope_access import scope_access
from aigp_console_api.state import ConsoleState
from apps.console.api.tests.aws_shapes import shaped
from apps.console.api.tests.test_admin_routes import test_guard
from tests.support.live_values import require_live_files

require_live_files()  # demo.toml (via test_native_settings): absent from the public export
from apps.console.api.tests.test_native_settings import ARN, STACK, TEMPLATE  # noqa: E402

UC, APP = "use-case:simple-rag", "application:simple-rag"


@shaped("bedrock-agentcore-control")
class FakeGateway:
    def __init__(self):
        self.providers = []

    def get_gateway(self, **_):
        return {"authorizerConfiguration": {"customJWTAuthorizer": {"allowedScopes": ["aigp/invoke", "aigp/console"]}}}

    def create_oauth2_credential_provider(self, **kwargs):
        self.providers.append(kwargs)


@shaped("cognito-idp")
class FakeCognito:
    def __init__(self):
        self.created = []

    def create_user_pool_client(self, **kwargs):
        self.created.append(kwargs)
        return {"UserPoolClient": {"ClientId": "client1", "ClientSecret": "s3cret-value"}}

    def describe_user_pool_client(self, *, UserPoolId, ClientId):
        if ClientId != "client1":
            raise type("NotFound", (Exception,), {"response": {"Error": {"Code": "ResourceNotFoundException"}}})()
        return {"UserPoolClient": {"UserPoolId": UserPoolId, "ClientId": ClientId,
                                   "AllowedOAuthFlows": ["client_credentials"], "AllowedOAuthScopes": ["aigp/invoke"]}}


def persona(actions: str, subject: str, scopes: str = APP) -> dict:
    return {"X-AIGP-Actions": actions, "X-AIGP-Subject": subject, "X-AIGP-Scopes": scopes}


BUILDER = persona("build:read,build:edit", "actor:builder")
CONTROLLER = persona("control:read,control:draft,control:activate", "actor:controller")
EXECUTOR = persona("execute:read,execute:promote", "actor:executor")


def journey_app(monkeypatch):
    monkeypatch.setenv("AIGP_CONSOLE_AUTH_MODE", "development")
    monkeypatch.setenv("AIGP_HARDENING_MODE", "demo")
    state = ConsoleState()
    state.spokes["rag-team"] = SimpleNamespace(scope_ref="spoke:rag-team")  # New use case picks an existing spoke
    cognito, agentcore = FakeCognito(), FakeGateway()
    clients = GatewayClientReader(pool_id="us-west-2_pool", gateway_id="gw", console_scope="aigp/console",
                                  region="us-west-2", cognito=cognito, agentcore=agentcore)
    access = scope_access(state, None)
    approvals = approvals_from_state(state)
    execute = NativeExecute(object(), binding=binding_from(approvals, lambda: ARN, "engine"), audit=HashChainAudit(),
                            approvals=approvals, deploy_steps=lambda digest: state.native_candidates[digest].deploy_steps)
    app = FastAPI()
    app.include_router(admin_router(None, None, test_guard, state=state, gateway_clients=clients))
    app.include_router(native_router(state, access.authorize_scope, environ={"AIGP_GATEWAY_ARN": ARN},
                                     gateway_clients=clients))
    app.include_router(native_execute_router(execute, access, state=state))
    http = TestClient(app)
    http.app_clients = (cognito, agentcore)
    return http, state


def draft(client_id: str) -> dict:
    return {"use_case": {"id": "simple-rag", "use_case_ref": UC, "application_ref": APP, "display_name": "simple-rag",
                         "try_agent_target": "kit:simplerag/main.py", "generator": "simple-rag",
                         "gateway_client_id": client_id, "spoke_ref": "spoke:rag-team",
                         "kit": {"repository": "https://github.com/example-org/simple-rag.git", "commit": "1" * 40,
                                 "path": "."}},
            "environments": ["demo"], "reason": "onboard simple-rag",
            "grants": {"application": ["console-builder", "console-admin", "console-operator"], "environment": []}}


def test_the_use_case_journey_from_new_use_case_to_the_onboarding_plan(monkeypatch):
    http, state = journey_app(monkeypatch)
    body = {"use_case_id": "simple-rag", "environment": "demo"}
    assert http.post("/v1/build/native/gateway-client", json=body, headers=CONTROLLER).status_code == 403
    created = http.post("/v1/build/native/gateway-client", json=body, headers=BUILDER)
    assert created.status_code == 201, created.text
    assert created.json() == {"client_name": "simple-rag-demo-caller", "client_id": "client1"}
    assert "s3cret-value" not in created.text  # the secret goes only into the Token Vault provider
    cognito, agentcore = http.app_clients
    assert cognito.created == [{"UserPoolId": "us-west-2_pool", "ClientName": "simple-rag-demo-caller",
                                "GenerateSecret": True, "AllowedOAuthFlows": ["client_credentials"],
                                "AllowedOAuthFlowsUserPoolClient": True, "AllowedOAuthScopes": ["aigp/invoke"]}]
    [provider] = agentcore.providers
    assert provider["name"] == "simple-rag-demo-caller" and provider["credentialProviderVendor"] == "CustomOauth2"
    config = provider["oauth2ProviderConfigInput"]["customOauth2ProviderConfig"]
    assert (config["clientId"], config["clientSecret"]) == ("client1", "s3cret-value")
    refused = http.post("/v1/admin/use-cases", json=draft("unknown1"), headers=BUILDER)
    assert refused.status_code == 422 and "No app client unknown1" in refused.text
    assert http.post("/v1/admin/use-cases", json=draft("client1"), headers=BUILDER).status_code == 201
    assert http.post("/v1/admin/use-cases/simple-rag/versions/1/approve", headers=BUILDER).status_code == 403
    assert http.post("/v1/admin/use-cases/simple-rag/versions/1/approve", headers=CONTROLLER).status_code == 200
    # Build prefills Name and Owner from the record: a Builder reads only the records of the use cases it builds.
    assert [item["use_case"]["id"] for item in http.get("/v1/admin/use-cases", headers=BUILDER).json()] == ["simple-rag"]
    assert http.get("/v1/admin/use-cases", headers=persona("build:read", "actor:z", "application:other")).json() == []

    needs = {"tools": ["simple-rag-agent___POST:/invocations"], "models": ["model-a"], "max_tokens": 1024, "rpm": 60,
             "tpm": 100000, "target_ref": "simple-rag:settings/gateway-target.json"}
    stack = STACK.model_dump(mode="json")
    preview = http.post("/v1/build/native/preview", json={"use_case_ref": UC, "needs": needs, "stack_artifact": stack},
                        headers=BUILDER)
    assert preview.status_code == 200, preview.text
    artifact = preview.json()["settings_artifact"]
    assert '"client1"' in artifact["cedar_policies"][0]["definition"]
    steps = [{"description": "deploy", "command": "aws cloudformation deploy --stack-name {{stack_name}} "
                                                  "--tags {{approved_tags}}"}]
    submitted = http.post("/v1/build/native/candidates", headers=BUILDER, json={
        "settings_artifact": artifact, "stack_artifact": stack, "stack_template": TEMPLATE, "deploy_steps": steps})
    assert submitted.status_code == 201, submitted.text
    listed = http.get(f"/v1/control/native/candidates?use_case_ref={UC}", headers=BUILDER)  # Build > Your builds
    assert [item["settings_artifact"]["digest"] for item in listed.json()] == [artifact["digest"]]
    other = http.get(f"/v1/control/native/candidates?use_case_ref={UC}",
                     headers=persona("control:read", "actor:x", scopes="application:other"))
    assert other.status_code == 403  # the grant is the record's application scope, nothing else

    check = http.post("/v1/control/native/checks", headers=CONTROLLER,
                      json={"use_case_ref": UC, "settings_artifact_digest": artifact["digest"]}).json()
    assert check["passed"] and {row["name"]: row["outcome"] for row in check["rows"]}["observability"] == "PASS"
    approval = http.post("/v1/control/native/approvals", headers=CONTROLLER, json={
        "use_case_ref": UC, "settings_artifact_digest": artifact["digest"], "stack_artifact": stack, "reason": "ok"})
    assert approval.status_code == 201, approval.text

    plans = http.get("/v1/execute/native/onboarding", headers=EXECUTOR).json()
    assert [plan["approval"]["use_case_ref"] for plan in plans] == [UC]
    assert plans[0]["commands"][0]["command"] == (f"aws cloudformation deploy --stack-name {STACK.stack_name} --tags "
                                                  f"aigp:use-case-ref={UC} aigp:approved-digest={STACK.template_digest}")
    assert [plan["approval"]["version"] for plan in http.get("/v1/execute/native/onboarding",
                                                              headers=CONTROLLER).json()] == [1]  # Resume needs it
    assert http.get("/v1/execute/native/onboarding",
                    headers=persona("execute:read", "actor:y", scopes="application:other")).json() == []

    # A passing Check it's live is recorded on the approved template, and the plan reads Onboarded from then on.
    from aigp_console_api import native_live_check
    from aigp_console_api.native_contracts import (
        NativeLiveCheckKind,
        NativeLiveCheckResult,
        NativeLiveCheckRow,
    )

    def every_row_passes(approval, settings, reads, legacy, actor, now, **_):
        rows = tuple(NativeLiveCheckRow(kind=kind, outcome="PASS", detail="live", observed_at=now)
                     for kind in NativeLiveCheckKind)
        return NativeLiveCheckResult(use_case_ref=UC, approval=approval, rows=rows, live=True, checked_by_ref=actor,
                                     checked_at=now)
    monkeypatch.setattr(native_live_check, "check_live", every_row_passes)
    assert plans[0]["onboarded_at"] is None
    assert http.post(f"/v1/execute/native/check-live/{UC}", headers=EXECUTOR).json()["live"] is True
    onboarded = http.get("/v1/execute/native/onboarding", headers=EXECUTOR).json()[0]["onboarded_at"]
    assert onboarded is not None  # the audit chain's recorded_at


def test_a_client_without_the_gateway_caller_scope_or_with_another_grant_is_refused():
    @shaped("cognito-idp")
    class Wrong(FakeCognito):
        def __init__(self, item):
            self.item = item

        def describe_user_pool_client(self, **kwargs):
            return {"UserPoolClient": {**super().describe_user_pool_client(**kwargs)["UserPoolClient"], **self.item}}

    for item, reason in (({"AllowedOAuthScopes": ["aigp/console"]}, "carries none"),
                         ({"AllowedOAuthFlows": ["code"]}, "client_credentials grant only")):
        reader = GatewayClientReader(pool_id="p", gateway_id="gw", console_scope="aigp/console", region="r",
                                     cognito=Wrong(item), agentcore=FakeGateway())
        try:
            reader.verify("client1")
        except GatewayClientRefused as error:
            assert reason in str(error)
        else:
            raise AssertionError("not refused")
