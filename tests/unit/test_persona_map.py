"""One owner for the persona -> Console group map (plan 24.5 U6): config/roles.json `personas`.

The IAM catalog roles and the token catalog name only its personas; the Console menu's group map
(web personas.generated.ts) is generated from it by wire_contract.py and checked fresh. Owner decision B (2026-11-11): the Console API role `admin` stays (the Controller, console-admin); the
catalogs' persona for console-identity-admin is `identity-admin`, and there is no second name for it.
"""

from __future__ import annotations

import json
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parents[2]
ROLES = json.loads((ROOT / "apps/console/infra/config/roles.json").read_text(encoding="utf-8"))
PERSONAS = ROLES["personas"]
IAM = yaml.safe_load((ROOT / "apps/console/infra/iam-catalog/aigp-iam.yaml").read_text(encoding="utf-8"))
TOKENS = yaml.safe_load((ROOT / "apps/console/infra/token-catalog/aigp-tokens.yaml").read_text(encoding="utf-8"))


def test_every_persona_group_is_a_role_table_group_and_every_group_has_a_persona():
    groups = {group for persona in PERSONAS.values() for group in persona["groups"]}
    assert groups == set(ROLES["role_actions"])
    assert "admin" not in PERSONAS  # decision B: `admin` is only the Console API role (the Controller)


def test_the_iam_catalog_roles_name_only_role_table_personas():
    assert "personas" not in IAM  # roles.json owns the map; the catalog keeps no copy
    for role in IAM["roles"]:
        assert set(role.get("personas", ())) <= set(PERSONAS), role["id"]


def test_the_token_catalog_names_only_role_table_personas():
    for entry in TOKENS["tokens"]:
        assert set(entry["personas"]) <= {*PERSONAS, "workload"}, entry["id"]


def test_a_token_with_actions_grants_exactly_the_personas_whose_groups_hold_one():
    listed = [entry for entry in TOKENS["tokens"] if "actions" in entry]
    assert {entry["id"] for entry in listed} >= {"temporal-approved-read-token", "onboarding-cursor-key"}
    for entry in listed:
        holders = [name for name, persona in PERSONAS.items()
                   if any(set(ROLES["role_actions"][group]) & set(entry["actions"]) for group in persona["groups"])]
        assert entry["personas"] == holders, entry["id"]


def test_the_generated_console_group_map_is_fresh():
    from aigp_console_api.wire_contract import PERSONAS as GENERATED
    from aigp_console_api.wire_contract import render_personas

    assert GENERATED.read_text(encoding="utf-8") == render_personas(ROLES), "run python -m aigp_console_api.wire_contract"
