"""Controlled transport checks for independent reads across selected workspaces."""
from dataclasses import replace

import pytest

from aigp_console_api.contracts import ScopeRef
from aigp_console_api.operations_contracts import ResourceInstance
from apps.console.api.tests.test_enterprise_insights_http import (
    APP,
    ENV,
    RecordingInfrastructurePort,
    query,
    runtime_binding,
    use_principal,
)
from apps.console.api.tests.test_enterprise_insights_http import (
    native_http as base_native_http,
)
from apps.console.api.tests.test_onboarding_lifecycle import principal


@pytest.fixture
def native_http(monkeypatch):
    return base_native_http.__wrapped__(monkeypatch)


def test_selected_workspaces_keep_identical_resource_refs_in_separate_partitions(native_http):
    client, _, _, first, second = native_http
    use_principal(client, principal(
        actions="fleet:read,registry:read",
        scopes=f"{first.scope_ref},{second.scope_ref}",
    ))
    for binding, label in ((first, "Owned gateway"), (second, "Foreign gateway secret")):
        insight = client.get("/v1/operations/insights", params=query(binding))
        assert insight.status_code == 200, insight.text
        assert insight.json()["application_ref"] == binding.scope_ref
        assert {asset["application_ref"] for asset in insight.json()["assets"]["items"]} == {binding.scope_ref}
        detail = client.get("/v1/operations/resources/entry:gateway", params=query(binding))
        assert detail.status_code == 200, detail.text
        assert detail.json()["instance"]["label"] == label
        assert detail.json()["instance"]["application_ref"] == binding.scope_ref
        assert detail.json()["instance"]["environment"] == binding.environment
    # A remembered resource id does not supply its previously selected authority.
    assert client.get("/v1/operations/resources/entry:gateway").status_code == 404


def test_control_configuration_visibility_is_rechecked_for_each_selected_workspace(native_http):
    client, _, _, first, second = native_http
    user = principal(
        actions="fleet:read,registry:read,control:read",
        scopes=f"{first.scope_ref},{second.scope_ref}",
    )
    user = replace(user, action_scope_refs={
        "fleet:read": frozenset({first.scope_ref, second.scope_ref}),
        "registry:read": frozenset({first.scope_ref, second.scope_ref}),
        "control:read": frozenset({first.scope_ref}),
    })
    use_principal(client, user)
    for binding, can_inspect in ((first, True), (second, False)):
        response = client.get("/v1/operations/insights", params=query(binding))
        assert response.status_code == 200, response.text
        entry = next(row["instance"] for row in response.json()["assets"]["items"] if row["instance"])
        detail = client.get("/v1/operations/resources/entry:gateway", params=query(binding))
        assert detail.status_code == 200
        assert bool(entry["configuration"]) is can_inspect
        assert bool(detail.json()["instance"]["configuration"]) is can_inspect
        assert (detail.json()["instance"]["configuration_digest"] is not None) is can_inspect


def test_revoked_subset_member_cannot_reuse_prior_successful_reads_or_native_authority(native_http):
    client, _, service, first, second = native_http
    port = RecordingInfrastructurePort(runtime_binding(first, "runtime:first"),
                                       runtime_binding(second, "runtime:second"))
    service.runtime_observation_provider = port
    actions = "fleet:read,registry:read,health:read,observability:read"
    use_principal(client, principal(actions=actions, scopes=f"{first.scope_ref},{second.scope_ref}"))
    for binding in (first, second):
        assert client.get("/v1/operations/insights", params=query(binding)).status_code == 200
    assert [call["scope_ref"] for call in port.calls] == [first.scope_ref, second.scope_ref]
    use_principal(client, principal(actions=actions, scopes=first.scope_ref))
    for endpoint in ("/v1/operations/insights", "/v1/operations/dashboard",
                     "/v1/operations/resources/entry:gateway"):
        assert client.get(endpoint, params=query(second)).status_code == 403
    assert len(port.calls) == 2
    response = client.get("/v1/operations/insights", params=query(first))
    assert response.status_code == 200 and len(port.calls) == 3
    assert "Foreign gateway secret" not in response.text


def test_visible_build_workspace_does_not_become_operational_through_all_selection(native_http):
    client, _, service, first, second = native_http
    port = RecordingInfrastructurePort(runtime_binding(first, "runtime:first"),
                                       runtime_binding(second, "runtime:second"))
    service.runtime_observation_provider = port
    user = principal(
        actions="build:read,fleet:read,registry:read,health:read,observability:read",
        scopes=f"{first.scope_ref},{second.scope_ref}",
    )
    user = replace(user, action_scope_refs={
        "build:read": frozenset({first.scope_ref}),
        "fleet:read": frozenset({second.scope_ref}),
        "registry:read": frozenset({second.scope_ref}),
        "health:read": frozenset({first.scope_ref, second.scope_ref}),
        "observability:read": frozenset({first.scope_ref, second.scope_ref}),
    })
    use_principal(client, user)
    scopes = client.get("/v1/scopes")
    assert scopes.status_code == 200
    assert {row["safe_ref"] for row in scopes.json()} == {first.scope_ref, second.scope_ref}
    for endpoint in ("/v1/operations/insights", "/v1/operations/dashboard",
                     "/v1/operations/resources/entry:gateway"):
        assert client.get(endpoint, params=query(first)).status_code == 403
    assert port.calls == []
    response = client.get("/v1/operations/insights", params=query(second))
    assert response.status_code == 200, response.text
    assert [call["scope_ref"] for call in port.calls] == [second.scope_ref]


def legacy_rows(state):
    other_app = "application:other-legacy"
    state.scopes[other_app] = ScopeRef(
        scope_type="application", safe_ref=other_app, display_name="Other legacy application",
        security_domain_ref="security-domain:local", environment=ENV,
    )
    for resource_ref, app in (("resource:legacy-first", APP), ("resource:legacy-second", other_app)):
        state.configured_resources[resource_ref] = ResourceInstance(
            resource_ref=resource_ref, application_ref=app, environment=ENV,
            capability="gateway", group_id="control_plane", label="Shared display label",
            instance_kind="registered-resource", status="configured", status_source="adopter:inventory",
            configuration={"private_owner_binding": app}, configuration_digest="sha256:" + "a" * 64,
        )
    return other_app


def test_legacy_resource_inspector_queries_do_not_substitute_another_selected_application(native_http):
    client, state, _, _, _ = native_http
    other_app = legacy_rows(state)
    use_principal(client, principal(actions="fleet:read", scopes=f"{APP},{other_app},{ENV}"))
    for resource_ref, app in (("resource:legacy-first", APP), ("resource:legacy-second", other_app)):
        response = client.get(f"/v1/operations/resources/{resource_ref}",
                              params={"application_ref": app, "environment": ENV})
        assert response.status_code == 200, response.text
        assert response.json()["instance"]["application_ref"] == app
        assert response.json()["instance"]["configuration"] == {}
        wrong_app = other_app if app == APP else APP
        wrong = client.get(f"/v1/operations/resources/{resource_ref}",
                           params={"application_ref": wrong_app, "environment": ENV})
        assert wrong.status_code == 404


@pytest.mark.parametrize("endpoint", [
    "/v1/operations/insights", "/v1/operations/dashboard",
    "/v1/operations/resources/resource:legacy-first",
])
def test_legacy_pair_cannot_union_different_read_actions_across_selected_workspaces(native_http, endpoint):
    client, state, _, _, _ = native_http
    other_app = legacy_rows(state)
    user = principal(actions="fleet:read,execute:read", scopes=f"{APP},{other_app},{ENV}")
    user = replace(user, action_scope_refs={
        "fleet:read": frozenset({APP, other_app}),
        "execute:read": frozenset({ENV}),
    })
    use_principal(client, user)
    assert client.get(endpoint, params={"application_ref": APP, "environment": ENV}).status_code == 403

