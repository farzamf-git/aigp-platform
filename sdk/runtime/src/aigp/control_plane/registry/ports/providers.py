"""Provider ports for publication and discovery."""

from __future__ import annotations

from typing import Protocol, runtime_checkable

from aigp.control_plane.registry.registration.manifests import RegistrationManifest


@runtime_checkable
class RegistryControlPort(Protocol):
    """Control-plane operations required by registration and governance."""

    def publish(
        self,
        registry_id: str,
        manifest: RegistrationManifest,
        *,
        submit: bool = True,
    ) -> str:
        """Create or converge one record and return its record id."""

    def update_status(
        self,
        registry_id: str,
        record_id: str,
        *,
        status: str,
        reason: str,
    ) -> None:
        """Apply an explicit curation decision."""
