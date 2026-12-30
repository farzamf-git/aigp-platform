"""Actual HTTP authorization, CAS and persisted journeys; controlled providers only."""

from urllib.parse import quote

from fastapi import HTTPException
from fastapi.testclient import TestClient

from aigp_console_api.auth import resolve_principal
from aigp_console_api.main import create_app
from aigp_console_api.onboarding import service as service_module
from aigp_console_api.state import ConsoleState
from apps.console.api.tests.test_onboarding_lifecycle import (
    SCOPE,
    fixture_service,
)


def is_onboarding_surface(path):
    return path.startswith(("/v1/onboarding/", "/v1/operations/temporal/")) or path == "/v1/platform/services"


def test_every_new_route_denies_unauthenticated_http_before_accessing_provider(monkeypatch):
    """Independent transport inventory, including routes registered by APIRouter."""
    monkeypatch.setenv("AIGP_CONSOLE_AUTH_MODE", "development")
    service, repo, user, binding = fixture_service()
    monkeypatch.setattr(service_module, "service_from_environment", lambda state: service)
    app = create_app(ConsoleState())

    def denied():
        raise HTTPException(401, "Controlled unauthenticated caller")

    app.dependency_overrides[resolve_principal] = denied
    client = TestClient(app)
    before = dict(repo.records)
    touched = set()
    for path, operations in app.openapi()["paths"].items():
        if not is_onboarding_surface(path):
            continue
        actual = path
        for name in ("application_ref", "environment", "draft_ref", "plan_ref", "operation_ref",
                     "artifact_ref", "job_ref", "inventory_ref", "compilation_ref", "contract_ref",
                     "service_binding_ref", "namespace_binding_ref", "queue_binding_ref", "execution_binding_ref"):
            value = binding.application_ref if name == "application_ref" else (
                binding.environment if name == "environment" else "controlled:" + name)
            actual = actual.replace("{" + name + "}", quote(value, safe=""))
        for method in operations:
            if method.upper() not in {"GET", "POST", "PUT", "PATCH", "DELETE"}:
                continue
            response = client.request(method, actual, json={} if method != "get" else None,
                                      params={"application_ref": binding.application_ref,
                                              "environment": binding.environment,
                                              "scope_ref": SCOPE},
                                      headers={"Idempotency-Key": "controlled-denied"})
            assert response.status_code == 401, (method, path, response.text)
            touched.add((method.upper(), path))
    expected = {(method.upper(), path) for path, operations in app.openapi()["paths"].items()
                if is_onboarding_surface(path) for method in operations
                if method.upper() in {"GET", "POST", "PUT", "PATCH", "DELETE"}}
    assert touched == expected and touched  # every onboarding route, derived from the OpenAPI
    assert repo.records == before


def test_temporal_invalid_command_never_echoes_accidental_secret_or_records_it(monkeypatch):
    service, repo, user, binding = fixture_service()
    monkeypatch.setattr(service_module, "service_from_environment", lambda state: service)
    state = ConsoleState()
    app = create_app(state)
    app.dependency_overrides[resolve_principal] = lambda: user
    before = (dict(repo.records), repr(state))
    marker = "controlled-secret-value-DO-NOT-ECHO"
    response = TestClient(app).post(
        "/v1/operations/temporal/services/service:controlled/routing-plans",
        params={"application_ref": binding.application_ref, "environment": binding.environment},
        headers={"Idempotency-Key": "controlled-rejected-routing"},
        json={
            "schema_version": "aigp.onboarding.v1", "subject_ref": "service:controlled", "expected_revision": 1,
            "payload": {"namespace_binding_ref": "namespace:controlled", "worker_deployment_ref": "worker:controlled",
                        "candidate_ref": "candidate:controlled", "routing": {"mode": "current", "build_id": "build:controlled"},
                        "reason_code": "CANARY_CERTIFIED_RELEASE", "accidental_secret": marker},
        },
    )
    assert response.status_code == 422
    assert response.json() == {"detail": {
        "code": "temporal_field_invalid", "message": "One or more fields do not match the approved schema.",
        "retriable": False, "owning_capability": "temporal",
        "field_errors": [{"path": ["body", "payload", "[undeclared]"], "reason_code": "extra_forbidden"}],
    }}
    assert marker not in response.text and "accidental_secret" not in response.text
    assert (repo.records, repr(state)) == before
