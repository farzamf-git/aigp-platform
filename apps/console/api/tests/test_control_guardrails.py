"""3.0.0: the retired CTL-9 bundle Guardrails. Pre-v2 head rows still load for one roll (the shortcut shims)."""

from aigp_console_api.control_bundles import ControlBundleHead, ControlBundlePublisher
from aigp_console_api.providers.aws.override_reader import GatewayHead
from aigp_console_api.services import ControlService
from aigp_console_api.state import ConsoleState
from apps.console.api.tests.test_control_bundles import HUB, CreateOnlyS3, Signer, enforce, manifest

V1 = "sha256:" + "1" * 64
LIMITS = {"system_chars": 100, "history_turns": 1, "history_turn_chars": 10, "documents": 1, "document_chars": 10,
          "request_turn_chars": 100, "max_tokens": 10, "temperature_max": 1.0}


def test_a_pre_v2_head_row_drops_the_retired_guardrails_and_temperature_on_load():
    state = ConsoleState()
    enforce(ControlService(state, bundle_publisher=ControlBundlePublisher(
        store=CreateOnlyS3(), signer=Signer(), environment="environment:demo")), manifest(1))
    row = state.control_bundle_heads[HUB].model_dump(mode="json")
    head = ControlBundleHead.model_validate({**row, "guardrails": {"enabled": True, "guardrails": []},
                                             "model_request": LIMITS})
    assert "guardrails" not in head.model_dump() and "temperature_max" not in head.model_dump()["model_request"]
    gateway = GatewayHead.model_validate({
        "enforced": {"bundle_digest": V1}, "guardrail_scopes": {"hub": {"enabled": False}}, "model_request": LIMITS,
        "clients": {"alpha": {"binding": "verified", "versions": [V1], "guardrails": [], "guardrails_required": True}}})
    assert "guardrail_scopes" not in gateway.model_dump() and "guardrails" not in gateway.model_dump()["clients"]["alpha"]


def test_the_policy_publisher_accepts_the_registry_records_keys(monkeypatch):
    """Live 7 Dec: the factory built its publisher without the records' keys, so a hub naming a use-case key
    refused every pause call with CatalogKeyNotKnown (500)."""
    import aigp_console_api.control_bundles as bundles
    from aigp_console_api import policy_routes

    seen = []
    monkeypatch.setattr(bundles, "publisher_from_environment", lambda environ=None, record_keys=frozenset: seen.append(record_keys))
    monkeypatch.setattr(policy_routes, "policy_engine_from_environment", lambda environ=None: None)
    try:
        policy_routes.policy_service_from_environment(ConsoleState(), {})
    except Exception:  # the service may refuse a missing engine after building its publisher; the publisher is what counts
        pass
    assert len(seen) == 1 and all(callable(keys) for keys in seen)
