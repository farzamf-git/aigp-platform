"""hub-publish builds the signed bundle from the hub control-set head's current field names only: no registry labels,
no catalog model routes, alias pattern or drills; the hub's identity is derived from the environment. Hermetic: the
head document comes from control_seed.json, and the one stack read is faked."""
from __future__ import annotations

import argparse
import importlib.util
import json
import sys
from pathlib import Path

from tests.support.live_values import require_live_files

ROOT = Path(__file__).resolve().parents[2]
TOOLS = ROOT / "apps/console/infra/tools"


def _load(name: str):
    sys.path.insert(0, str(TOOLS))
    spec = importlib.util.spec_from_file_location(name, TOOLS / f"{name}.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_hub_bodies_read_only_current_fields_and_derive_the_hub_identity(tmp_path, monkeypatch):
    require_live_files()
    kit, seed = _load("use_case_kit"), _load("control_seed")
    data = seed.hub_document(seed.seed_controls("demo"))
    assert not {"scope_ref", "profile_id", "display_name", "models", "model_alias_pattern", "fallback_drills"} & set(data)
    hub_file = tmp_path / "hub.json"
    hub_file.write_text(json.dumps({**data, "source": {"version": 7, "digest": "sha256:" + "a" * 64}}))
    key = "arn:aws:kms:us-west-2:111122223333:key/" + "0" * 8 + "-0000-0000-0000-" + "0" * 12
    monkeypatch.setattr(kit, "stack", lambda _session, _name: {"Outputs": {"GatewayKeyArn": key}})
    args = argparse.Namespace(hub_file=hub_file, environment="demo", region="us-west-2", hub_version=3)
    manifest, request, _ = kit.hub_bodies(None, args)
    assert (manifest.profile_id, manifest.scope_ref, manifest.version) == ("demo-hub", "hub:demo", 3)
    assert manifest.contract_profile_refs and manifest.policy_profile_refs  # Control simulation requires both
    assert request.catalog.models == () and request.catalog.model_alias_pattern is None
    assert request.rules.model_request.max_tokens == data["model_request"]["max_tokens"]
    assert kit.hub_identity("demo")["display_name"] == "AIGP demo hub"  # the existing organisation scope record
