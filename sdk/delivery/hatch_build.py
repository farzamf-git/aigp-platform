"""Package canonical IAM requirements as a Delivery SDK resource."""

from __future__ import annotations

from pathlib import Path
from typing import Any

from hatchling.builders.hooks.plugin.interface import BuildHookInterface


class CustomBuildHook(BuildHookInterface):
    """Include the authoritative requirement manifest in wheels and sdists."""

    PLUGIN_NAME = "custom"

    def initialize(self, version: str, build_data: dict[str, Any]) -> None:
        project_root = Path(self.root)
        repository_root = project_root.parents[1]
        source = (
            repository_root
            / "blueprints"
            / "delivery"
            / "iam"
            / "manifests"
            / "aigp-permissions.yaml"
        )
        if not source.is_file():
            source = (
                project_root
                / "src"
                / "aigp_delivery"
                / "_resources"
                / "iam"
                / "aigp-permissions.yaml"
            )
        if not source.is_file():
            raise RuntimeError("canonical AIGP IAM requirements are unavailable")

        destination = (
            "src/aigp_delivery/_resources/iam/aigp-permissions.yaml"
            if self.target_name == "sdist"
            else "aigp_delivery/_resources/iam/aigp-permissions.yaml"
        )
        build_data["force_include"][str(source)] = destination
