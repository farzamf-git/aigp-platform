"""The verified hub head's edition and the hub control-set head for every Console API test (T10.4): no test reads
DynamoDB, S3 or a live-state register for them."""

from types import SimpleNamespace

import pytest

from aigp_console_api import control_bundles
from apps.console.api.tests.support.hub_head import seed_head
from apps.console.infra.tools import live_state

# The demo edition's request-time switches as the signed head carries them (one approver, fault drill allowed).
HUB_EDITION = {"IamAnalysis": "block", "OnboardingWindowHours": "4", "AigpAgentsEvaluations": "off",
               "UseCaseApprovers": "1", "ModelFaultInjection": "on", "HardeningMode": "demo"}


REGISTER_HUB_HEAD = live_state.hub_head  # the real register read, for the tests of hub_head itself


def pytest_configure(config):
    """The register's hub control-set head is the seed's (demo edition) for the config's environment, from collection
    on (test modules read hub values at import), so no test reads a live-state register file."""
    def head(environment_config):
        if "environment" not in environment_config:  # a bare test config names no register: no head, as live
            raise live_state.LiveStateError("no environment, so no register and no hub control-set head")
        return seed_head(environment_config["environment"])
    live_state.hub_head = head


@pytest.fixture(autouse=True)
def hub_edition(monkeypatch):
    """Tests change ``hub_edition`` (a dict) to move a switch; ``hub_edition.clear()`` is a head without an edition."""
    edition = dict(HUB_EDITION)
    monkeypatch.setattr(control_bundles, "hub_pair", lambda _environ: (
        SimpleNamespace(edition=SimpleNamespace(parameters=edition) if edition else None), None))
    return edition


@pytest.fixture(autouse=True)
def separation_of_duties(hub_edition):
    """The head's ``SeparationOfDuties`` reads as missing (on, fail closed) unless a test calls the setter with False
    (off), True (on) or None (missing)."""
    def set_value(value):
        hub_edition.pop("SeparationOfDuties", None)
        if value is not None:
            hub_edition["SeparationOfDuties"] = str(value).lower()
    return set_value
