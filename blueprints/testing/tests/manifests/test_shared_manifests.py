"""Certification registration tests for the shared domain."""

from __future__ import annotations

import importlib
from collections.abc import Callable
from pathlib import Path

from aigp import CAPABILITIES, AigpDomain
from aigp_testing.catalog import FileManifestLoader
from aigp_testing.contracts import RunnerKind

REPOSITORY_ROOT = Path(__file__).resolve().parents[4]
SHARED_CAPABILITIES = tuple(
    capability for capability in CAPABILITIES if capability.domain is AigpDomain.SHARED
)
SHARED_MANIFESTS = tuple(
    REPOSITORY_ROOT / "blueprints" / capability.folder / "certification" / "manifest.json"
    for capability in SHARED_CAPABILITIES
)


def _resolve_runner(reference: str) -> Callable[[], tuple[str, ...]]:
    module_name, attribute = reference.split(":", maxsplit=1)
    runner = getattr(importlib.import_module(module_name), attribute)
    assert callable(runner)
    return runner


def test_every_shared_capability_has_a_valid_manifest() -> None:
    catalog = FileManifestLoader(
        catalog_owners={capability.name: capability.name for capability in CAPABILITIES}
    ).load(SHARED_MANIFESTS)

    assert tuple(manifest.capability for manifest in catalog.manifests) == tuple(
        sorted(capability.name for capability in SHARED_CAPABILITIES)
    )


def test_shared_manifests_match_catalog_ownership_and_fingerprint_scope() -> None:
    catalog = FileManifestLoader().load(SHARED_MANIFESTS)
    catalog_by_name = {capability.name: capability for capability in SHARED_CAPABILITIES}

    for manifest in catalog.manifests:
        capability = catalog_by_name[manifest.capability]
        ownership_root = f"blueprints/{capability.folder}/**"
        source_root = f"sdk/runtime/src/{capability.import_name.replace('.', '/')}/**"

        assert manifest.catalog_ref == capability.name
        assert manifest.owner == capability.distribution
        assert ownership_root in manifest.fingerprint_paths
        assert source_root in manifest.fingerprint_paths
        assert all(
            (REPOSITORY_ROOT / path.removesuffix("/**")).exists()
            for path in manifest.fingerprint_paths
        )


def test_shared_manifests_register_stable_adapter_probes() -> None:
    catalog = FileManifestLoader().load(SHARED_MANIFESTS)

    for manifest in catalog.manifests:
        expected_ids = {
            f"shared.{manifest.capability}.local",
            f"shared.{manifest.capability}.architecture",
            f"shared.{manifest.capability}.contracts",
        }

        assert {probe.probe_id for probe in manifest.probes} == expected_ids
        assert {probe.phase for probe in manifest.probes} == {
            "local",
            "architecture",
            "contracts",
        }
        assert all(probe.runner_kind is RunnerKind.ADAPTER for probe in manifest.probes)
        assert all(
            probe.runner_ref
            == (f"blueprints.shared.{manifest.capability}.certification.adapters:{probe.phase}")
            for probe in manifest.probes
        )


def test_shared_runner_references_are_importable_shell_free_commands() -> None:
    shell_tokens = {";", "&&", "||", "|", ">", "<"}
    catalog = FileManifestLoader().load(SHARED_MANIFESTS)

    for manifest in catalog.manifests:
        for probe in manifest.probes:
            command = _resolve_runner(probe.runner_ref)()

            assert command[:2] == ("uv", "run")
            assert command.count("pytest") == 1
            assert not shell_tokens.intersection(command)
            assert all("$" not in argument and "`" not in argument for argument in command)

            test_paths = command[command.index("-q") + 1 :]
            assert test_paths
            assert all((REPOSITORY_ROOT / path).is_file() for path in test_paths)


def test_shared_integration_edges_are_declared_only_by_consumers() -> None:
    catalog = FileManifestLoader().load(SHARED_MANIFESTS)
    shared_names = {capability.name for capability in SHARED_CAPABILITIES}
    expected_providers = {
        capability.name: set(capability.package_requires) & shared_names
        for capability in SHARED_CAPABILITIES
    }

    for manifest in catalog.manifests:
        providers = {edge.provider for edge in manifest.integration_edges}
        contract_probe = next(
            probe
            for probe in manifest.probes
            if probe.probe_id == f"shared.{manifest.capability}.contracts"
        )

        assert providers == expected_providers[manifest.capability]
        assert all(edge.consumer == manifest.capability for edge in manifest.integration_edges)
        assert all(
            edge.probe_id == f"shared.{manifest.capability}.contracts"
            for edge in manifest.integration_edges
        )
        assert {f"shared.{provider}.contracts" for provider in providers} <= set(
            contract_probe.dependencies
        )


def test_shared_manifests_remain_application_neutral() -> None:
    forbidden = ("mort" + "gage", "app/", "scripts/")

    for path in SHARED_MANIFESTS:
        content = path.read_text(encoding="utf-8").lower()
        assert not any(term in content for term in forbidden)
