"""One Controller approval for a new use case: the drafter builds on the pending record with build actions only, and
the candidate approval approves the record in the same write (one audit record). Hermetic: no AWS client."""
from __future__ import annotations

import json
from datetime import UTC, datetime

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from aigp.shared.identity import PrincipalIdentity, PrincipalType
from aigp_console_api import settings_runner
from aigp_console_api import use_case_registry as registry
from aigp_console_api.auth import ConsolePrincipal, resolve_principal
from aigp_console_api.contracts import ScopeRef, ScopeType
from aigp_console_api.native_routes import native_router
from aigp_console_api.scope_access import scope_access
from aigp_console_api.spokes import SpokeRecord
from aigp_console_api.state import ConsoleState
from apps.console.api.tests.support.identity_directory import FakeDirectory
from tests.support.live_values import require_live_files

require_live_files()  # demo.toml (via test_native_settings): absent from the public export
from apps.console.api.tests.test_native_settings import (  # noqa: E402
    ARN,
    CONFIG,
    NEEDS,
    STACK,
    STS,
    TEMPLATE,
    UC,
    FakeAppConfig,
)

DOMAIN = "domain:demo"
BUILD = ("build:read", "build:edit", "build:submit-ci")
# The builder's role also holds execute actions: a pending record must still refuse them.
ROLES = {"console-builder": [*BUILD, "execute:read", "execute:promote"], "other-builders": list(BUILD),
         "console-controller": ["control:read", "control:activate"]}


def person(subject, roles, actions, scopes=(), domain=DOMAIN):
    identity = PrincipalIdentity(principal_type=PrincipalType.HUMAN, subject_key=subject, identity_provider="local",
                                 security_domain_id=domain, roles=roles)
    return ConsolePrincipal(identity=identity, actions=frozenset(actions), scope_refs=frozenset(scopes))


DRAFTER = person("builder-1", ("console-builder",), ROLES["console-builder"])
CONTROLLER = person("controller-1", ("console-controller",), ROLES["console-controller"], ("hub:demo",))


@pytest.fixture
def directory():
    return FakeDirectory({"controller-1": ["console-controller"], "builder-1": ["console-builder"]})


@pytest.fixture
def world(monkeypatch, directory, hub_edition):
    caller = {"principal": DRAFTER}
    monkeypatch.setenv("AIGP_CONSOLE_AUTH_MODE", "oidc")
    monkeypatch.setenv("AIGP_CONSOLE_ROLE_ACTIONS", json.dumps(ROLES))
    monkeypatch.setenv("AIGP_HARDENING_MODE", "production")  # two approvers: the drafter never approves
    hub_edition["UseCaseApprovers"] = "2"  # the verified head's edition decides, not the mode
    monkeypatch.setenv("AIGP_GATEWAY_ARN", ARN)
    monkeypatch.setattr("aigp_console_api.native_routes._actor_name", lambda principal, request: None)  # no JWT here
    # The verified claims name the caller; the directory holds each person's current groups (current_actor).
    monkeypatch.setattr("aigp_console_api.admin_routes._gateway_claims",
                        lambda request: {"username": caller["principal"].identity.subject_key,
                                         "sub": "sub-" + caller["principal"].identity.subject_key})
    state = ConsoleState()
    for ref, parent in (("hub:demo", None), ("spoke:team-a", "hub:demo")):
        state.scopes[ref] = ScopeRef(scope_type=ScopeType.ORGANISATION, safe_ref=ref, display_name=ref,
                                     parent_ref=parent, security_domain_ref=DOMAIN)
    state.spokes["team-a"] = SpokeRecord(spoke_id="team-a", display_name="Team A", scope_ref="spoke:team-a",
                                         hub_scope_ref="hub:demo", owner_ref="user:o", saga_ref="saga:1",
                                         created_by_ref="actor:controller-1",
                                         created_at=datetime(2026, 12, 1, tzinfo=UTC))
    body = registry.PrepareUseCase.model_validate({
        "use_case": {"id": "simple-rag", "use_case_ref": UC, "application_ref": "application:simple-rag",
                     "display_name": "Simple RAG", "try_agent_target": "kit:dev/RuntimeTarget.Name",
                     "generator": "aigp-simple-rag-kit-v1", "spoke_ref": "spoke:team-a", "gateway_client_id": "client1",
                     "kit": {"repository": "https://github.com/example-org/simple-rag.git", "commit": "1" * 40,
                             "path": "kit"}},
        "environments": ["demo"], "grants": {"application": ["console-builder"], "environment": []}, "reason": "new"})
    registry.prepare(state, body, DRAFTER.identity.subject_key)
    access = scope_access(state, onboarding=None)
    app = FastAPI()
    app.include_router(native_router(state, access.authorize_scope, directory=directory))
    app.dependency_overrides[resolve_principal] = lambda: caller["principal"]
    return state, access, caller, TestClient(app)


def preview_and_submit(http):
    preview = http.post("/v1/build/native/preview", json={"use_case_ref": UC, "needs": NEEDS.model_dump(mode="json"),
                                                          "stack_artifact": STACK.model_dump(mode="json")})
    assert preview.status_code == 200, preview.text
    artifact = preview.json()["settings_artifact"]
    submitted = http.post("/v1/build/native/candidates", json={
        "settings_artifact": artifact, "stack_template": TEMPLATE, "stack_artifact": STACK.model_dump(mode="json")})
    assert submitted.status_code == 201, submitted.text
    return artifact


def approve(http, artifact):
    return http.post("/v1/control/native/approvals", json={
        "use_case_ref": UC, "settings_artifact_digest": artifact["digest"], "reason": "both",
        "stack_artifact": STACK.model_dump(mode="json")})


def test_the_drafter_previews_and_submits_on_a_pending_record_with_build_actions_only(world):
    state, access, _caller, http = world
    assert "simple-rag" not in state.use_cases
    for action in BUILD:
        access.authorize_scope(DRAFTER, action, UC)
    preview_and_submit(http)
    assert "simple-rag" not in state.use_cases and not state.native_approvals  # building approves nothing


@pytest.mark.parametrize("who", ["another subject", "a group the record does not list", "another tenant"])
def test_a_non_drafter_another_group_or_another_tenant_is_refused(world, who):
    _state, access, caller, http = world
    other = {"another subject": person("builder-2", ("console-builder",), ROLES["console-builder"]),
             "a group the record does not list": person("builder-1", ("other-builders",), BUILD),
             "another tenant": person("builder-1", ("console-builder",), ROLES["console-builder"],
                                      domain="domain:other")}[who]
    assert not any(access.permitted_scope(other, action, UC) for action in BUILD)
    caller["principal"] = other
    assert http.post("/v1/build/native/preview", json={"use_case_ref": UC, "needs": NEEDS.model_dump(mode="json"),
                                                       "stack_artifact": STACK.model_dump(mode="json")}).status_code == 403


def test_a_record_whose_spoke_is_unknown_or_in_another_tenant_fails_closed(world):
    state, access, caller, _http = world
    spoke = state.scopes["spoke:team-a"]
    state.scopes["spoke:team-a"] = spoke.model_copy(update={"security_domain_ref": "domain:other"})
    assert not access.permitted_scope(DRAFTER, "build:read", UC)
    state.scopes["spoke:team-a"] = spoke
    del state.spokes["team-a"]  # the record names a spoke that is not registered
    assert not access.permitted_scope(DRAFTER, "build:read", UC)
    assert not access.permitted_scope(DRAFTER, "build:read", "use-case:unknown")


def test_execute_deploy_and_control_are_refused_on_a_pending_record(world):
    _state, access, caller, http = world
    artifact = preview_and_submit(http)
    for action in ("execute:read", "execute:promote", "control:read", "control:activate", "onboarding:manage"):
        assert not access.permitted_scope(DRAFTER, action, UC), action
    assert http.post("/v1/execute/native/settings-runs", json={
        "use_case_ref": UC, "settings_artifact_digest": artifact["digest"]}).status_code == 403
    assert approve(http, artifact).status_code == 403  # the drafter holds no control:activate
    executor = person("executor-1", ("console-builder",), ROLES["console-builder"], ("application:simple-rag",))
    caller["principal"] = executor
    assert http.post("/v1/execute/native/settings-runs", json={
        "use_case_ref": UC, "settings_artifact_digest": artifact["digest"]}).status_code == 403  # no scope yet


def test_the_controller_reads_a_pending_record_on_its_spoke_scope_and_no_one_else_does(world):
    state, access, _caller, _http = world
    for ref in (UC, "application:simple-rag"):
        access.authorize_scope(CONTROLLER, "control:read", ref)  # LOG_ONLY findings, the evidence_review agent
        assert not access.permitted_scope(CONTROLLER, "control:activate", ref)  # reads only (approval: allow_review)
        assert not access.permitted_scope(DRAFTER, "control:read", ref)  # no control:read action
    outsider = person("controller-2", ("console-controller",), ROLES["console-controller"], ("hub:other",))
    assert not access.permitted_scope(outsider, "control:read", UC)  # no grant on the record's spoke or hub
    other_tenant = person("controller-1", ("console-controller",), ROLES["console-controller"], ("hub:demo",),
                          domain="domain:other")
    assert not access.permitted_scope(other_tenant, "control:read", UC)
    assert not access.permitted_scope(CONTROLLER, "control:read", "use-case:unknown")


def test_one_candidate_approval_approves_the_record_too_in_one_audit_record(world):
    state, access, caller, http = world
    artifact = preview_and_submit(http)
    caller["principal"] = CONTROLLER
    assert [item["settings_artifact"]["digest"] for item in http.get(
        f"/v1/control/native/candidates?use_case_ref={UC}").json()] == [artifact["digest"]]
    approval = approve(http, artifact)
    assert approval.status_code == 201, approval.text
    record = state.use_cases["simple-rag"]
    assert (record.status, record.prepared_by, record.approved_by) == ("approved", "builder-1", "controller-1")
    assert state.use_case_versions[registry.version_key("simple-rag", 1)].status == "approved"
    assert "application:simple-rag" in state.scopes  # the record's scopes, as the separate approval wrote them
    assert registry.RecordReader(state).group_scopes() == {"console-builder": ["application:simple-rag"]}
    [audit] = [item for key, item in state.audit_records.items() if key.startswith(UC)]
    payload = state.audit_payloads[audit.payload_digest].content
    assert payload["approval"]["settings_artifact_digest"] == artifact["digest"]
    assert payload["use_case_record"]["use_case"]["use_case_ref"] == UC and payload["use_case_record"]["version"] == 1
    # Approved: the pending path is gone; the record's grant holds the use case from now on.
    assert registry.pending_record(state, UC) is None and not access.permitted_scope(DRAFTER, "build:read", UC)


@pytest.mark.parametrize("stale", ["group removed", "directory unreadable"])
def test_a_stale_group_or_an_unreadable_directory_refuses_the_combined_approval(world, directory, stale):
    state, _access, caller, http = world
    artifact = preview_and_submit(http)
    caller["principal"] = CONTROLLER  # the token still carries console-controller
    if stale == "group removed":
        directory.groups["controller-1"] = []
    else:
        directory.broken = True
    assert approve(http, artifact).status_code == (403 if stale == "group removed" else 503)
    assert "simple-rag" not in state.use_cases and not state.native_approvals and not state.audit_records


def test_the_drafter_cannot_approve_its_own_record_through_the_candidate(world, directory):
    state, _access, caller, http = world
    artifact = preview_and_submit(http)
    caller["principal"] = person("builder-1", ("console-controller",), ROLES["console-controller"], ("hub:demo",))
    directory.groups["builder-1"] = ["console-controller"]
    assert approve(http, artifact).status_code == 403  # separation of duties, as the record approval
    assert "simple-rag" not in state.use_cases and not state.native_approvals


def test_the_settings_run_is_refused_until_both_record_and_candidate_are_approved(world):
    state, _access, _caller, http = world
    artifact = preview_and_submit(http)
    stored = state.settings_changes[artifact["digest"]]
    appconfig = FakeAppConfig()
    with pytest.raises(settings_runner.RunRefused, match="No approval"):  # record pending, candidate not approved
        settings_runner.run(state, stored, appconfig=appconfig, sts=STS, config=CONFIG, actor="actor:e")
    registry.approve(state, "simple-rag", 1, "controller-1", DOMAIN)  # the record alone (an earlier version path)
    with pytest.raises(settings_runner.RunRefused, match="No approval"):
        settings_runner.run(state, stored, appconfig=appconfig, sts=STS, config=CONFIG, actor="actor:e")
    assert appconfig.calls == []
