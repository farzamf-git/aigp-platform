"""Hub records (Control > Catalogue): written only when they meet the hub record design, and only hub records."""
from __future__ import annotations

from types import SimpleNamespace

from fastapi import FastAPI
from fastapi.testclient import TestClient

from aigp.shared.identity import PrincipalIdentity, PrincipalType
from aigp_console_api import hub_records
from aigp_console_api.auth import ConsolePrincipal, resolve_principal

HUB = "scope:hub"


class FakeControl:
    """The AgentRegistryControlPlane calls hub_records makes, in memory."""

    def __init__(self):
        self.records = {"rec-h": {"name": "aigp.search", "customMetadata": {"use_case": HUB}},
                        "rec-u": {"name": "simple-rag.agent", "customMetadata": {"use_case": "use-case:simple-rag"}}}
        self.created, self.deleted, self.lifecycle = [], [], []

    def get_record(self, registry_id, record_id): return self.records[record_id]
    def delete_record(self, registry_id, record_id): self.deleted.append(record_id)
    def submit_for_approval(self, registry_id, record_id): self.lifecycle.append(("submit", record_id))
    def update_status(self, registry_id, record_id, *, status, reason): self.lifecycle.append((status, record_id))
    def client(self):
        return SimpleNamespace(create_registry_record=lambda **params: self.created.append(params) or {"recordId": "new"})


def test_a_hub_record_is_created_only_when_it_meets_the_design_and_only_hub_records_are_removed(monkeypatch):
    controls = {"registry.record.name_prefix": "aigp.", "registry.record.required_fields": ["Description"]}
    monkeypatch.setattr(hub_records, "_controls", lambda _state: controls)
    monkeypatch.setattr(hub_records.registry_visibility, "required_metadata", lambda *_a: ("owner", "use_case"))
    control = FakeControl()
    access = SimpleNamespace(authorize_scope=lambda principal, action, scope: None)
    app = FastAPI()
    app.include_router(hub_records.hub_records_router(object(), access, control=control,
                                                      registries=lambda: {"dev": "reg-1"}, hub_scope_ref=HUB))
    identity = PrincipalIdentity(principal_type=PrincipalType.HUMAN, subject_key="actor:x",
                                 identity_provider="local", security_domain_id="security-domain:reference")
    app.dependency_overrides[resolve_principal] = lambda: ConsolePrincipal(
        identity, frozenset({"control:read", "control:write"}), frozenset({HUB}))
    client = TestClient(app)
    body = {"stage": "dev", "name": "other.tool", "record_type": "CUSTOM", "description": "A hub tool",
            "metadata": {"owner": "aigp"}}
    refused = client.post("/v1/control/hub-records", json=body)
    assert refused.status_code == 422 and "does not start with aigp." in refused.json()["detail"]["reason"]
    assert client.post("/v1/control/hub-records", json={**body, "name": "aigp.tool", "metadata": {}}).status_code == 422
    created = client.post("/v1/control/hub-records", json={**body, "name": "aigp.tool"})
    assert created.status_code == 200 and created.json()["record_id"] == "new"
    assert control.created[0]["customMetadata"] == {"owner": "aigp", "use_case": HUB}
    assert control.lifecycle == [("submit", "new"), ("APPROVED", "new")]  # no auto-approval: the Controller approves at save
    assert client.delete("/v1/control/hub-records/dev/rec-u").status_code == 404  # Build owns a use case's record
    assert client.delete("/v1/control/hub-records/dev/rec-h").status_code == 200 and control.deleted == ["rec-h"]
