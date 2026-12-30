"""Track A: the per-stage AWS Agent Registry stack (agent-registry.yaml) and its demo wiring."""

from __future__ import annotations

import json
import runpy
from pathlib import Path

from cfnlint.decode import decode

from apps.console.infra.tools.control_seed import seed_document
from tests.support.live_values import require_live_files

ROOT = Path(__file__).resolve().parents[2]
TEMPLATE = ROOT / "apps/console/infra/templates/agent-registry.yaml"
require_live_files()  # demo.toml: absent from the public export
AIGP_ENV = runpy.run_path(str(ROOT / "apps/console/infra/tools/environments.py"))["load"]("demo")
REQUIRED = ["owner", "owner_contact", "use_case", "risk_tier", "data_classification", "keywords", "artifact_digest",
            "source_revision", "publisher"]


def test_every_stage_registry_requires_the_owner_metadata_with_its_enum_values():
    template, errors = decode(str(TEMPLATE))
    assert not errors
    schema = json.loads(template["Mappings"]["CustomMetadata"]["DefaultSchema"]["Json"])
    assert schema["required"] == REQUIRED and set(schema["properties"]) == set(REQUIRED)
    assert schema["properties"]["risk_tier"]["enum"] == ["low", "medium", "high", "critical"]
    assert schema["properties"]["data_classification"]["enum"] == ["public", "internal", "confidential", "restricted"]
    # Text or Enum only (the registry also allows URL and Boolean): no nesting, no other keywords.
    assert all(set(field) <= {"type", "enum"} and field["type"] == "string" for field in schema["properties"].values())
    registries = {name: body for name, body in template["Resources"].items()
                  if body["Type"] == "AWS::AgentRegistry::Registry"}
    assert sorted(registries) == ["DevRegistry", "ProdRegistry", "TestRegistry"]
    # One registry per hub CD stage, in order (value-owners stage-lists: the hub file owns the stages).
    hub = seed_document("demo")
    assert [name.removesuffix("Registry").lower() for name in registries] == hub["ci_cd"]["cd_stages"]
    for logical, body in registries.items():
        # Execution (hookup_lambda.stage_registries), Build and the Console map a registry to its stage by this tag.
        stage = logical.removesuffix("Registry").lower()
        assert {"Key": "aigp:stage", "Value": stage} in body["Properties"]["Tags"]
        assert body["Properties"]["Name"] == {"Fn::Sub": f"${{RegistryNamePrefix}}-{stage}"}
        assert body["Properties"]["ApprovalConfiguration"] == {"AutoApprovalRules": []}  # manual approval
        assert body["Properties"]["CustomMetadataSchemaConfiguration"]["DefaultSchema"] == {
            "Fn::FindInMap": ["CustomMetadata", "DefaultSchema", "Json"]}


def test_demo_wires_the_stage_registries_into_the_console_and_never_tears_the_registries_down():
    step = AIGP_ENV["stack_steps"]["demo-agent-registry"]
    assert step["from_outputs"] == {"PlatformEncryptionKeyArn": "aigp-demo-gw-key/GatewayKeyArn"}
    # The Console approves each stage's records in that stage's registry: all three, mapped by their aigp:stage tag.
    assert AIGP_ENV["platform_from_outputs"]["StageRegistryArns"] == [
        f"{step['stack']}/{stage}RegistryArn" for stage in ("Dev", "Test", "Prod")]
    assert step["stack"] not in AIGP_ENV["teardown"]["stateless"]  # host.py down removes only the stateless stacks


def test_the_registry_schema_enums_are_the_sdk_enums_kits_and_records_validate_against():
    from aigp.control_plane.registry.registration.manifests import (
        DataClassification,
        RiskTier,
    )

    template, _ = decode(str(TEMPLATE))
    properties = json.loads(template["Mappings"]["CustomMetadata"]["DefaultSchema"]["Json"])["properties"]
    assert properties["risk_tier"]["enum"] == [item.value for item in RiskTier]
    assert properties["data_classification"]["enum"] == [item.value for item in DataClassification]
