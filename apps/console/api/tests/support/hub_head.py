"""The hub control-set head the deploy tools read (``live_state.hub_head``), built from the seed for tests.

The live system reads the head from the environment's register (refresh, seed-hub, hub-publish); tests use the seed's
values as that head, so no test reads a register file or AWS.
"""

from datetime import UTC, datetime

from apps.console.infra.tools import live_state


def seed_head(environment: str = "demo", mode: str = "demo"):
    """A ControlSetHeadRecord holding the seed's hub fields for ``environment`` and edition ``mode``."""
    controls = live_state.control_seed().seed_controls(mode, environment)
    return live_state.ControlSetHeadRecord(observed_at=datetime(2026, 12, 25, tzinfo=UTC), scope_ref="hub", version=2,
                                           digest="sha256:" + "c" * 64, controls=controls)


def seed_document(environment: str = "demo", mode: str = "demo") -> dict:
    """The hub document of ``seed_head`` (what live_state.hub_document returns for it)."""
    return live_state.control_seed().seed_document(mode, environment)


def seed_console_hub(state, fields=None, version: int = 1):
    """Put the seed's hub control set (or only ``fields`` of it) into a ConsoleState as its hub head, unsigned, as
    the readers of hub-only fields (control_sets.hub_control) see it."""
    from aigp_console_api.control_configuration_contracts import (
        ControlLevel,
        ControlSetVersion,
        SignedControlSet,
    )

    controls = live_state.control_seed().seed_controls("demo")
    if fields is not None:
        controls = {name: controls[name] for name in fields}
    record = ControlSetVersion.model_construct(level=ControlLevel.HUB, scope_ref="hub", version=version)
    state.control_sets[f"hub@{version}"] = SignedControlSet.model_construct(record=record, controls=controls)
    return controls
