"""Installed-distribution catalog behavior and fingerprint stability."""

from __future__ import annotations

from pathlib import Path

from aigp import CAPABILITIES, FULL_PROFILE
from aigp_testing import (
    aigp_catalog_fingerprint,
    load_aigp_catalog,
    load_packaged_aigp_catalog,
    packaged_aigp_catalog_fingerprint,
)
from aigp_testing.contracts.models import PlanRequest
from aigp_testing.integrations import build_aigp_planner

ROOT = Path(__file__).resolve().parents[4]


def test_packaged_catalog_matches_authoritative_source_and_full_profile() -> None:
    source = load_aigp_catalog(ROOT)
    packaged = load_packaged_aigp_catalog()

    assert packaged == source
    assert {item.capability for item in packaged.manifests} == {item.name for item in CAPABILITIES}
    assert {item.capability for item in packaged.manifests} == set(FULL_PROFILE.capability_names)
    assert packaged_aigp_catalog_fingerprint() == aigp_catalog_fingerprint(source)


def test_consumer_repository_uses_packaged_catalog_and_stable_fingerprints(
    tmp_path: Path,
) -> None:
    first = load_aigp_catalog(tmp_path)
    second = load_aigp_catalog(tmp_path)
    first_planner = build_aigp_planner(tmp_path)
    second_planner = build_aigp_planner(tmp_path)
    request = PlanRequest(request_id="installed-consumer", profile="local")
    first_plan = first_planner.plan(request, capabilities=("contracts",))
    second_plan = second_planner.plan(request, capabilities=("contracts",))

    assert first == second
    assert aigp_catalog_fingerprint(first) == aigp_catalog_fingerprint(second)
    assert first_plan == second_plan
    assert len(first_plan.source_fingerprint) == 64
