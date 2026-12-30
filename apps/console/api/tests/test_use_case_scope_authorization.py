"""One permission per use case: reads need the registered use-case scope, never an onboarding allocation.

These keep the rules of the former allocated-authority tests on the registered scope model (decision 2 and 21).
"""
from dataclasses import replace
from datetime import timedelta
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient

from aigp.shared.identity import DecisionEffect
from aigp_console_api.adoption import apply_adoption_bundle
from aigp_console_api.auth import resolve_principal
from aigp_console_api.contracts import ReviewProjection, ScopeRef, utc_now
from aigp_console_api.onboarding import service as service_module
from aigp_console_api.state import ConsoleState
from apps.console.api.tests.support.adoption import sample_adoption as adoption_factory
from apps.console.api.tests.test_onboarding_lifecycle import fixture_service, principal

APP, ENV_SCOPE, OTHER = "application:probe", "application-environment:probe-demo", "application:second"


def use_case_scope(ref, domain, *, parent=None, environment=None):
    return ScopeRef(scope_type="application", safe_ref=ref, display_name=ref, parent_ref=parent,
                    environment=environment, security_domain_ref=domain)


@pytest.fixture
def registered(monkeypatch):
    for name in ("AIGP_CONSOLE_IDENTITY_DIRECTORY_ENABLED", "AIGP_CONSOLE_ADOPTION_FACTORY",
                 "AIGP_CONSOLE_ONBOARDING_FACTORY", "AIGP_CONSOLE_ASSISTANT_MODEL_ID"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("AIGP_CONSOLE_AUTH_MODE", "api_gateway")
    service, repo, _, _ = fixture_service()
    monkeypatch.setattr(service_module, "service_from_environment", lambda _: service)
    state = ConsoleState()
    apply_adoption_bundle(state, adoption_factory())
    holder = [principal(actions="control:read", scopes=APP)]
    domain = holder[0].identity.security_domain_id
    for scope in (use_case_scope(APP, domain), use_case_scope(OTHER, domain),
                  use_case_scope(ENV_SCOPE, domain, parent=APP, environment="environment:demo")):
        state.scopes[scope.safe_ref] = scope
    holder[0] = replace(holder[0], action_scope_refs={"control:read": holder[0].scope_refs})
    from aigp_console_api.main import create_app
    app = create_app(state)
    app.dependency_overrides[resolve_principal] = lambda: holder[0]
    reads = []
    original_list, original_get = repo.list, repo.get
    monkeypatch.setattr(repo, "list", lambda *a, **k: reads.append(a) or original_list(*a, **k))
    monkeypatch.setattr(repo, "get", lambda *a, **k: reads.append(a) or original_get(*a, **k))
    return TestClient(app), state, repo, holder, reads


def grant(holder, actions, scopes):
    holder[0] = replace(holder[0], actions=frozenset(actions), scope_refs=frozenset(scopes),
                        action_scope_refs={action: frozenset(scopes) for action in actions})


def read_configuration(client, ref=APP):
    return client.get("/v1/control/profiles", params={"scope_ref": ref})


def test_use_case_grant_reads_without_onboarding_records_or_state_mutation(registered):
    client, state, repo, _, reads = registered
    scopes, stored = dict(state.scopes), dict(repo.records)
    response = read_configuration(client)
    assert response.status_code == 200, response.text
    assert state.scopes == scopes and repo.records == stored and reads == []


def test_governance_read_uses_the_same_use_case_authority(registered):
    client, _, _, holder, _ = registered
    grant(holder, {"governance:read"}, {APP})
    response = client.get("/v1/enterprise/governance", params={"application_ref": APP})
    assert response.status_code == 200, response.text
    assert response.json()["application_ref"] == APP


def test_missing_grant_or_another_actions_grant_never_elevates(registered):
    client, _, _, holder, _ = registered
    grant(holder, {"control:read"}, {OTHER})
    assert read_configuration(client).status_code == 403
    holder[0] = replace(holder[0], actions=frozenset({"control:read", "governance:read"}),
                        scope_refs=frozenset({APP}),
                        action_scope_refs={"control:read": frozenset(), "governance:read": frozenset({APP})})
    assert read_configuration(client).status_code == 403


@pytest.mark.parametrize("wildcard", ["actions", "scopes"])
def test_wildcards_do_not_manufacture_an_unregistered_use_case(registered, wildcard):
    client, _, _, holder, reads = registered
    updates = {"actions": frozenset({"*"})} if wildcard == "actions" else {"scope_refs": frozenset({"*"})}
    holder[0] = replace(holder[0], **updates, action_scope_refs=None)
    assert read_configuration(client, "application:unregistered").status_code in {403, 404}
    assert reads == []


def test_foreign_security_domain_on_either_side_is_denied(registered):
    client, state, _, holder, _ = registered
    holder[0] = replace(holder[0], identity=holder[0].identity.model_copy(
        update={"security_domain_id": "security-domain:foreign"}))
    assert read_configuration(client).status_code == 403
    grant(holder, {"control:read"}, {OTHER})
    holder[0] = replace(holder[0], identity=holder[0].identity.model_copy(
        update={"security_domain_id": state.scopes[APP].security_domain_ref}))
    state.scopes[OTHER] = use_case_scope(OTHER, "security-domain:foreign")
    assert read_configuration(client, OTHER).status_code == 403


def test_current_policy_denial_overrides_the_use_case_grant(registered):
    client, _, _, holder, _ = registered

    class DenyPolicy:
        def authorize(self, request):
            return SimpleNamespace(decision_id="decision:current", effect=DecisionEffect.DENY)

    holder[0] = replace(holder[0], policy_authorizer=DenyPolicy())
    assert read_configuration(client).status_code == 403


def test_one_use_case_grant_never_authorizes_another_use_case(registered):
    client, _, _, holder, _ = registered
    assert read_configuration(client, OTHER).status_code == 403
    grant(holder, {"control:read"}, {APP, OTHER})
    assert read_configuration(client, OTHER).status_code == 200
    grant(holder, {"control:read"}, {OTHER})
    assert read_configuration(client).status_code == 403


def test_revocation_and_a_changed_scope_deny_the_next_request(registered):
    client, state, _, holder, _ = registered
    assert read_configuration(client).status_code == 200
    state.scopes[APP] = use_case_scope(APP, "security-domain:foreign")
    assert read_configuration(client).status_code == 403
    state.scopes[APP] = use_case_scope(APP, holder[0].identity.security_domain_id)
    grant(holder, {"control:read"}, set())
    assert read_configuration(client).status_code == 403


def test_review_inventory_never_grants_an_unregistered_environment_or_decisions(registered):
    client, state, _, holder, _ = registered
    grant(holder, {"fleet:read"}, {APP})
    for ref, scope in (("review:owned-app", APP), ("review:unbound-env", "environment:demo"),
                       ("review:foreign-app", "application:foreign")):
        state.reviews[ref] = ReviewProjection(review_ref=ref, scope_ref=scope, state="pending",
            task_type="release-exception", created_at=utc_now(),
            expires_at=utc_now() + timedelta(minutes=5), payload_ref="payload:" + ref)
    response = client.get("/v1/operations/hitl", params={"application_ref": APP})
    assert response.status_code == 200, response.text
    assert [item["review"]["review_ref"] for item in response.json()] == ["review:owned-app"]
    assert response.json()[0]["can_decide"] is False
    assert client.get("/v1/operations/hitl", params={"environment": "environment:demo"}).status_code == 403
    assert client.get("/v1/operations/hitl", params={"application_ref": APP,
                                                     "environment": "environment:demo"}).status_code == 403
