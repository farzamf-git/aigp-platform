"""CTL-2: a Controller holding the hub scope reads its spoke's scope; no other scope inherits (live r2-a 2026-12-10)."""

from __future__ import annotations

from datetime import UTC, datetime
from types import SimpleNamespace

import pytest
from fastapi import HTTPException

from aigp.shared.identity import PrincipalIdentity, PrincipalType
from aigp_console_api.auth import ConsolePrincipal
from aigp_console_api.contracts import ScopeRef, ScopeType
from aigp_console_api.scope_access import scope_access
from aigp_console_api.spokes import SpokeRecord


def test_hub_grant_covers_its_recorded_spoke_scope_only(monkeypatch):
    monkeypatch.setenv("AIGP_CONSOLE_AUTH_MODE", "oidc")
    identity = PrincipalIdentity(principal_type=PrincipalType.HUMAN, subject_key="actor:admin",
                                 identity_provider="local", security_domain_id="domain:demo")
    domain = identity.security_domain_id

    def scope(ref, parent=None):
        return ScopeRef(scope_type=ScopeType.ORGANISATION, safe_ref=ref, display_name=ref, parent_ref=parent,
                        security_domain_ref=domain)

    spoke = SpokeRecord(spoke_id="probe", display_name="probe", scope_ref="spoke:probe", hub_scope_ref="hub:demo",
                        owner_ref="user:o", saga_ref="saga:1", created_by_ref="actor:admin",
                        created_at=datetime(2026, 11, 19, tzinfo=UTC))
    state = SimpleNamespace(scopes={"hub:demo": scope("hub:demo"), "spoke:probe": scope("spoke:probe", "hub:demo"),
                                    "spoke:other": scope("spoke:other", "hub:demo")},
                            spokes={"probe": spoke})
    access = scope_access(state, onboarding=None)
    admin = ConsolePrincipal(identity=identity, actions=frozenset({"control:read"}), scope_refs=frozenset({"hub:demo"}),
                             action_scope_refs={"control:read": frozenset({"hub:demo"})})
    access.authorize_scope(admin, "control:read", "spoke:probe")
    # The native routes name the hub "hub" (its audit chain, live W5c): its grant is the Control hub scope.
    monkeypatch.setenv("AIGP_GUARDRAILS", "hub:demo")
    access.authorize_scope(admin, "control:read", "hub")
    monkeypatch.delenv("AIGP_GUARDRAILS")
    with pytest.raises(HTTPException):  # no hub scope configured: "hub" is no registered scope
        access.authorize_scope(admin, "control:read", "hub")
    with pytest.raises(HTTPException) as unrecorded:  # a scope that only names the hub as parent is no spoke
        access.authorize_scope(admin, "control:read", "spoke:other")
    assert unrecorded.value.status_code == 403
    other = ConsolePrincipal(identity=identity, actions=frozenset({"control:read"}),
                             scope_refs=frozenset({"hub:other"}))
    with pytest.raises(HTTPException) as denied:
        access.authorize_scope(other, "control:read", "spoke:probe")
    assert denied.value.detail["code"] == "scope_denied"


def test_one_use_case_grant_covers_its_environment_scopes_and_unregistered_scopes_fail_closed(monkeypatch):
    monkeypatch.setenv("AIGP_CONSOLE_AUTH_MODE", "oidc")
    identity = PrincipalIdentity(principal_type=PrincipalType.HUMAN, subject_key="actor:operator",
                                 identity_provider="local", security_domain_id="domain:demo")

    def scope(ref, parent=None, environment=None):
        return ScopeRef(scope_type=ScopeType.APPLICATION, safe_ref=ref, display_name=ref, parent_ref=parent,
                        environment=environment, security_domain_ref=identity.security_domain_id)

    state = SimpleNamespace(spokes={}, scopes={
        "application:probe": scope("application:probe"),
        "application-environment:probe-demo": scope("application-environment:probe-demo", "application:probe",
                                                  "environment:demo"),
        "application-environment:other-demo": scope("application-environment:other-demo", "application:other",
                                                  "environment:demo")})
    access = scope_access(state, onboarding=None)
    operator = ConsolePrincipal(identity=identity, actions=frozenset({"execute:read"}),
                                scope_refs=frozenset({"application:probe", "application:unregistered"}))
    access.authorize_scope(operator, "execute:read", "application-environment:probe-demo")
    for ref in ("application-environment:other-demo", "application:unregistered"):
        assert not access.permitted_scope(operator, "execute:read", ref)
