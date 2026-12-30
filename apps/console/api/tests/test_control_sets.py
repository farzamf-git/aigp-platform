"""Roadmap 2.E: the signed, versioned, audited control store per level and the Gateway's signature check; no network.

A real P-256 key stands in for the KMS Control signing key, so the signatures the store writes are the ones the
Gateway verifier checks.
"""

from __future__ import annotations

import hashlib
from types import SimpleNamespace

import pytest
from cryptography.exceptions import InvalidSignature
from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.hazmat.primitives.asymmetric.utils import Prehashed
from fastapi.testclient import TestClient

from aigp.shared.identity import PrincipalIdentity, PrincipalType
from aigp_console_api import main as module
from aigp_console_api.auth import ConsolePrincipal, resolve_principal
from aigp_console_api.control_configuration_contracts import SignedControlSet
from aigp_console_api.control_sets import LISTED_FIELDS
from aigp_console_api.providers.aws.override_reader import (
    OVERRIDES_V2,
    OVERRIDES_V3,
    ControlSetUnverified,
    ControlSetVerifier,
    GatewayOverrides,
)
from aigp_console_api.spokes import (
    CI_GATES,
    PROMPT_ATTACK_STRENGTH,
    RETENTION_DAYS,
    resolve_control_layers,
    tightens,
)
from aigp_console_api.state import ConsoleState
from apps.console.api.tests.test_executor_routes import Publisher

KEY_ARN = "kms:fake-control-signing-key"  # what KMS answers as the KeyId of the alias
HUB_SCOPE, SPOKE_SCOPE = "application:hub", "application:spoke-a"
CONTROL = frozenset({"control:read", "control:activate"})
PERSONAS = {"controller": (CONTROL, frozenset({HUB_SCOPE, SPOKE_SCOPE})),
            "spoke-controller": (CONTROL, frozenset({SPOKE_SCOPE})),
            "reader": (frozenset({"control:read"}), frozenset({HUB_SCOPE, SPOKE_SCOPE})),
            "builder": (frozenset({"build:read", "build:write"}), frozenset()),
            "alpha-builder": (frozenset({"build:read", "build:write"}), frozenset({"use-case:alpha", "application:alpha"}))}


class FakeKms:
    """kms:Sign (DIGEST) and kms:Verify over one P-256 key, counting Verify calls."""
    def __init__(self):
        self.private, self.key_id, self.verifies = ec.generate_private_key(ec.SECP256R1()), KEY_ARN, 0

    def sign(self, payload: bytes) -> bytes:  # the AliasKmsSigner port
        return self.private.sign(hashlib.sha256(payload).digest(), ec.ECDSA(Prehashed(hashes.SHA256())))

    def verify(self, *, KeyId, Message, MessageType, SigningAlgorithm, Signature):
        self.verifies += 1
        assert (MessageType, SigningAlgorithm) == ("DIGEST", "ECDSA_SHA_256")
        try:
            self.private.public_key().verify(Signature, Message, ec.ECDSA(Prehashed(hashes.SHA256())))
        except InvalidSignature:
            return {"SignatureValid": False, "KeyId": KeyId}
        return {"SignatureValid": True, "KeyId": self.key_id}


@pytest.fixture
def console(monkeypatch):
    monkeypatch.setenv("AIGP_CONSOLE_AUTH_MODE", "development")
    monkeypatch.setenv("AIGP_GATEWAY_OVERRIDES_SCHEMA", "v3")
    monkeypatch.setenv("AIGP_GUARDRAILS", HUB_SCOPE)
    publisher, kms = Publisher(), FakeKms()
    monkeypatch.setattr("aigp_console_api.executor_routes.overrides_publisher", lambda: publisher)
    monkeypatch.setattr("aigp_console_api.control_set_routes.control_set_signer_from_environment", lambda: kms)
    state = ConsoleState()
    state.spokes["spoke-a"] = SimpleNamespace(scope_ref=SPOKE_SCOPE, hub_scope_ref=HUB_SCOPE)
    state.use_cases["alpha"] = SimpleNamespace(use_case=SimpleNamespace(spoke_ref="spoke:spoke-a", use_case_ref="use-case:alpha", application_ref="application:alpha"))
    app = module.create_app(state)
    holder = ["controller"]

    def principal():
        actions, scopes = PERSONAS[holder[0]]
        identity = PrincipalIdentity(principal_type=PrincipalType.HUMAN, subject_key="actor:" + holder[0],
                                     identity_provider="local", security_domain_id="security-domain:reference")
        return ConsolePrincipal(identity, actions, scopes)

    app.dependency_overrides[resolve_principal] = principal
    return SimpleNamespace(client=TestClient(app, raise_server_exceptions=False), state=state, holder=holder,
                           publisher=publisher, kms=kms)


def save(console, level, scope_ref, controls, expected=0, reason="tighten"):
    return console.client.post("/v1/control/control-sets", json={
        "level": level, "scope_ref": scope_ref, "expected_version": expected, "controls": controls, "reason": reason})


def test_each_level_saves_a_signed_audited_version_and_the_layered_read_shows_what_is_in_effect(console):
    hub = save(console, "hub", "hub", {"rate.rpm": 100, "guardrails.required": True, "models.allowed": ["a", "b"]})
    assert hub.status_code == 200, hub.text
    assert save(console, "spoke", "spoke:spoke-a", {"rate.rpm": 50}).status_code == 200
    use_case = save(console, "use-case", "use-case:alpha", {"models.allowed": ["a"], "rate.rpm": 60})
    assert use_case.status_code == 409 and use_case.json()["detail"]["code"] == "CONTROL_SET_LOOSENS"  # 60 > 50
    assert save(console, "use-case", "use-case:alpha", {"models.allowed": ["a"]}).status_code == 200
    hub_only = save(console, "use-case", "use-case:alpha", {"guardrails.required": True}, expected=1)
    assert hub_only.status_code == 422 and "hub-only" in hub_only.json()["detail"]  # one tightenable-field set

    layers = console.client.get("/v1/control/layers", params={"scope_ref": "use-case:alpha"}).json()
    fields = {item["field"]: (item["in_effect"], item["in_effect_level"]) for item in layers["fields"]}
    assert fields == {**dict.fromkeys(LISTED_FIELDS, (None, None)),  # listed unset, so the editors can set them
                      "rate.rpm": (50, "spoke"), "models.allowed": (["a"], "use-case"), "guardrails.required": (True, "hub")}
    tight = {item["field"]: item["tightenable"] for item in layers["fields"]}  # the one tightenable set, per field
    assert tight["rate.rpm"] and tight["models.allowed"] and not tight["guardrails.required"]
    only = console.client.get("/v1/control/layers", params={"scope_ref": "use-case:alpha", "control": "guardrails"})
    assert [item["field"] for item in only.json()["fields"]] == ["guardrails.required"]

    record = hub.json()
    assert record["signing_key_ref"] == KEY_ARN and record["digest"].startswith("sha256:")
    event = console.state.control_events[record["audit_ref"]]  # the audit row, committed with the version
    assert (event.action, event.actor_ref, event.scope_ref) == ("control_set_saved", "actor:controller", "hub")
    assert not console.state.control_bundle_heads  # a save never creates a hub bundle version
    document = console.publisher.documents[-1]  # published through the overrides path
    assert document.schema_version == OVERRIDES_V3 and len(document.control_sets) == 3
    ControlSetVerifier(client_factory=lambda: console.kms).verify(document)


def test_the_control_helper_agents_read_the_same_layers_as_the_edit_screen(console):
    # Item 15: policy_drafting and contradiction_check read these layers, not the old kit tables.
    from aigp_console_api.aigp_agents import ReadOnlyTables

    assert save(console, "hub", "hub", {"rate.rpm": 100, "guardrails.required": True}).status_code == 200
    assert save(console, "spoke", "spoke:spoke-a", {"rate.rpm": 50}).status_code == 200
    tables = ReadOnlyTables(console.state, ())
    read = tables.control_layers("use-case:alpha", "rate.rpm")
    assert read["spoke_ref"] == "spoke:spoke-a" and [row["field"] for row in read["fields"]] == ["rate.rpm"]
    assert {key: read["fields"][0][key] for key in ("hub", "spoke", "in_effect", "tightenable")} == {
        "hub": 100, "spoke": 50, "in_effect": 50, "tightenable": True}
    assert tables.control_layers("hub", "guardrails")["fields"][0]["tightenable"] is False
    assert "error" in tables.control_layers("use-case:missing")


def test_a_new_version_needs_the_head_on_screen_and_the_same_save_sent_again_writes_once(console):
    first = save(console, "hub", "hub", {"rate.rpm": 100}).json()
    assert save(console, "hub", "hub", {"rate.rpm": 100}).json() == first  # replay: no second version
    assert save(console, "hub", "hub", {"rate.rpm": 90}).status_code == 409  # expected_version 0 is stale
    assert save(console, "hub", "hub", {"rate.rpm": 90}, expected=1).json()["version"] == 2
    history = console.client.get("/v1/control/control-sets", params={"scope_ref": "hub"}).json()
    assert [item["version"] for item in history] == [2, 1]


def test_a_save_needs_control_activate_on_the_governing_scope(console):
    console.holder[0] = "reader"
    assert save(console, "hub", "hub", {"rate.rpm": 1}).status_code == 403
    console.holder[0] = "spoke-controller"
    assert save(console, "hub", "hub", {"rate.rpm": 1}).status_code == 403
    assert save(console, "spoke", "spoke:spoke-a", {"rate.rpm": 1}).status_code == 200
    assert not console.state.control_events or all(e.scope_ref != "hub" for e in console.state.control_events.values())


def test_without_the_v3_overrides_document_nothing_is_saved(console, monkeypatch):
    monkeypatch.setenv("AIGP_GATEWAY_OVERRIDES_SCHEMA", "v2")
    monkeypatch.setattr("aigp_console_api.executor_routes.overrides_publisher", lambda: console.publisher)
    monkeypatch.setattr("aigp_console_api.control_set_routes.control_set_signer_from_environment",
                        lambda: console.kms)
    client = TestClient(module.create_app(console.state), raise_server_exceptions=False)
    client.app.dependency_overrides.update(console.client.app.dependency_overrides)
    response = client.post("/v1/control/control-sets", json={
        "level": "hub", "scope_ref": "hub", "expected_version": 0, "controls": {"rate.rpm": 1}, "reason": "x"})
    assert response.status_code == 409 and not console.state.control_sets


def test_tighten_only_rules_and_a_stale_looser_value_never_loosens():
    assert tightens("rate.rpm", 100, 50) and not tightens("rate.rpm", 100, 150)
    assert tightens("on", True, True) and not tightens("on", True, False) and tightens("on", False, True)
    assert tightens("models", ["a", "b"], ["a"]) and not tightens("models", ["a"], ["a", "c"])
    assert not tightens("mode", "strict", "open") and not tightens("rate.rpm", 1, "1")
    # The hub moved to 40 after the spoke saved 50: the hub value stays in effect.
    assert resolve_control_layers({"rate.rpm": 40}, {"rate.rpm": 50}) == {"rate.rpm": (40, 0)}


def test_the_gateway_refuses_unsigned_altered_or_foreign_control_sets(console):
    save(console, "hub", "hub", {"rate.rpm": 100})
    document = console.publisher.documents[-1]
    verifier = ControlSetVerifier(client_factory=lambda: console.kms)
    verifier.verify(document)
    verifier.verify(document)
    assert console.kms.verifies == 1  # cached per (digest, signature)
    signed = document.control_sets[0]
    altered = signed.model_copy(update={"controls": {"rate.rpm": 1000}})
    forged = SignedControlSet.model_validate({**signed.model_dump(mode="json"), "signature": "AAAA"})
    foreign = signed.model_copy(update={"record": signed.record.model_copy(update={"signing_key_ref": "arn:other"})})
    for bad in (altered, forged, foreign):
        with pytest.raises(ControlSetUnverified):
            ControlSetVerifier(client_factory=lambda: console.kms).verify(
                GatewayOverrides(schema_version=OVERRIDES_V3, control_sets=(bad,)))
    with pytest.raises(ControlSetUnverified):  # no trusted key configured: refuse, never skip
        ControlSetVerifier(trusted_key_alias=None).verify(document)


def test_altered_content_with_the_original_digest_and_signature_is_refused_after_the_real_set_was_verified(console):
    save(console, "hub", "hub", {"rate.rpm": 100})
    document = console.publisher.documents[-1]
    verifier = ControlSetVerifier(client_factory=lambda: console.kms)
    verifier.verify(document)  # the real pair is now cached
    altered = document.control_sets[0].model_copy(update={"controls": {"rate.rpm": 1000}})  # same digest and signature
    with pytest.raises(ControlSetUnverified):
        verifier.verify(GatewayOverrides(schema_version=OVERRIDES_V3, control_sets=(altered,)))


def test_v1_and_v2_documents_keep_their_bytes_and_carry_no_control_sets():
    assert b"control_sets" not in GatewayOverrides(schema_version=OVERRIDES_V2).model_dump_json().encode()
    with pytest.raises(ValueError):
        GatewayOverrides.model_validate({"schema_version": OVERRIDES_V2, "control_sets": [{}]})


def test_a_spoke_rate_looser_than_the_hub_is_refused_with_its_reason_and_the_hub_editor_opens_before_hub_v1(console):
    """Tighten-only on the renderer's fields; with no hub head the layered read still answers (hub v1 bootstrap)."""
    first = console.client.get("/v1/control/layers", params={"scope_ref": "use-case:alpha"})
    assert first.status_code == 200 and first.json()["hub"] is None
    hub_only = console.client.get("/v1/control/layers", params={"scope_ref": "hub"}).json()  # no use case needed
    assert (hub_only["hub"], hub_only["spoke_ref"], hub_only["use_case"]) == (None, None, None)
    assert save(console, "hub", "hub", {"rate.rpm": 120, "budget.monthly_use_case_usd": 200}).status_code == 200
    looser = save(console, "spoke", "spoke:spoke-a", {"rate.rpm": 240})
    assert looser.status_code == 409 and looser.json()["detail"]["findings"] == ["rate.rpm: 240 is looser than 120"]
    assert save(console, "spoke", "spoke:spoke-a", {"rate.rpm": 60, "budget.monthly_use_case_usd": 100}).status_code \
        == 200


def test_a_spoke_or_use_case_may_only_lower_the_hub_per_tool_call_limit(console):
    assert save(console, "hub", "hub", {"rate.tool_calls_per_minute": 100}).status_code == 200
    looser = save(console, "spoke", "spoke:spoke-a", {"rate.tool_calls_per_minute": 200})
    assert looser.status_code == 409
    assert save(console, "spoke", "spoke:spoke-a", {"rate.tool_calls_per_minute": 50}).status_code == 200


def test_under_native_enforcement_a_save_needs_no_overrides_document(monkeypatch):
    """The demo: no GatewayOverrides path, schema v2; the save is signed and audited, the artifacts carry it."""
    monkeypatch.setenv("AIGP_CONSOLE_AUTH_MODE", "development")
    monkeypatch.setenv("AIGP_GATEWAY_OVERRIDES_SCHEMA", "v2")
    monkeypatch.setenv("AIGP_GUARDRAILS", HUB_SCOPE)
    monkeypatch.setenv("AIGP_POLICY_ENGINE", "ENFORCE arn:aws:bedrock-agentcore:us-west-2:1:policy-engine/pe-1")
    monkeypatch.setenv("AIGP_HUB_GATEWAY_ID", "gw-1")
    monkeypatch.setenv("AWS_REGION", "us-west-2")
    monkeypatch.setattr("aigp_console_api.executor_routes.overrides_publisher", lambda: None)
    monkeypatch.setattr("aigp_console_api.control_set_routes.control_set_signer_from_environment", FakeKms)
    state = ConsoleState()
    app = module.create_app(state)
    identity = PrincipalIdentity(principal_type=PrincipalType.HUMAN, subject_key="actor:controller",
                                 identity_provider="local", security_domain_id="security-domain:reference")
    app.dependency_overrides[resolve_principal] = lambda: ConsolePrincipal(identity, *PERSONAS["controller"])
    saved = TestClient(app, raise_server_exceptions=False).post("/v1/control/control-sets", json={
        "level": "hub", "scope_ref": "hub", "expected_version": 0, "controls": {"rate.rpm": 120}, "reason": "hub v1"})
    assert saved.status_code == 200, saved.text
    assert [item.record.version for item in state.control_sets.values()] == [1]


def test_one_hub_save_is_one_version_covering_every_box_and_a_spoke_sets_only_its_four_fields(console):
    """Hub: rate, tools and budget in one save are hub v1; a spoke field outside the tightenable set is 422 (hub-only)."""
    hub = save(console, "hub", "hub", {"rate.rpm": 120, "rate.tpm": 200000, "tools.allowed": ["t___POST:/x"],
                                       "budget.monthly_use_case_usd": 200}, reason="hub v1")
    assert hub.status_code == 200 and hub.json()["version"] == 1
    assert [item.record.version for item in console.state.control_sets.values() if item.record.scope_ref == "hub"] == [1]
    other = save(console, "spoke", "spoke:spoke-a", {"models.primary": "m"})
    assert other.status_code == 422 and "hub-only" in other.json()["detail"]
    # Phase 2: a spoke sets retention and Guardrail strength too, tighten-only against the hub's values.
    longer = save(console, "spoke", "spoke:spoke-a", {RETENTION_DAYS: 30, PROMPT_ATTACK_STRENGTH: "HIGH"})
    assert longer.status_code == 200, longer.text


def test_ordered_minimum_and_add_only_fields_tighten_their_own_way():
    assert tightens(PROMPT_ATTACK_STRENGTH, "MEDIUM", "HIGH") and not tightens(PROMPT_ATTACK_STRENGTH, "MEDIUM", "LOW")
    assert not tightens(PROMPT_ATTACK_STRENGTH, "MEDIUM", "EXTREME")  # outside the order: never tighter
    assert tightens(RETENTION_DAYS, 90, 365) and not tightens(RETENTION_DAYS, 90, 30)
    assert tightens(CI_GATES, ["lint"], ["lint", "sast"]) and not tightens(CI_GATES, ["lint", "sast"], ["lint"])
    assert resolve_control_layers({PROMPT_ATTACK_STRENGTH: "HIGH"}, {PROMPT_ATTACK_STRENGTH: "LOW"}) == {
        PROMPT_ATTACK_STRENGTH: ("HIGH", 0)}


def test_a_builder_reads_a_spokes_layers_for_the_create_form_but_cannot_save(console):
    assert save(console, "spoke", "spoke:spoke-a", {"rate.rpm": 50}).status_code == 200
    console.holder[0] = "builder"
    read = console.client.get("/v1/control/layers", params={"scope_ref": "spoke:spoke-a"})
    assert read.status_code == 200, read.text
    assert {item["field"]: item["in_effect"] for item in read.json()["fields"]}["rate.rpm"] == 50
    assert save(console, "spoke", "spoke:spoke-a", {"rate.rpm": 40}, expected=1).status_code == 403  # read only


def test_a_builder_reads_its_approved_use_cases_layers_for_a_new_build(console):
    assert save(console, "spoke", "spoke:spoke-a", {"rate.rpm": 50}).status_code == 200
    console.holder[0] = "alpha-builder"
    read = console.client.get("/v1/control/layers", params={"scope_ref": "use-case:alpha"})
    assert read.status_code == 200, read.text
    assert {item["field"]: item["in_effect"] for item in read.json()["fields"]}["rate.rpm"] == 50
    console.holder[0] = "builder"  # no grant on that use case
    assert console.client.get("/v1/control/layers", params={"scope_ref": "use-case:alpha"}).status_code == 403
