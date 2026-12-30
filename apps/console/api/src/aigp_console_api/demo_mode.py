"""Demo vs production hardening mode for the Console (see docs/production-hardening.md).

Hosted stacks set ``AIGP_HARDENING_MODE`` from the ``HardeningMode``
template parameter; otherwise the file's ``mode`` applies. An unknown mode
resolves to ``production``. The mode comes from ``production/hardening.toml``
(the copy build_bundle.py ships next to this module, else the source
checkout's; no file fails closed). Every control value comes from the hub
control set through the verified hub bundle's edition, never from the file.
"""

from __future__ import annotations

import logging
import os
import tomllib
from pathlib import Path
from typing import Any

from aigp.shared.config.canonical import canonical_bytes, content_digest

PROFILES = frozenset({"demo", "production"})
LOGGER = logging.getLogger(__name__)
# The Lambda zip (/var/task) has no repo above the package, so build_bundle.py ships the file here.
_BUNDLED = Path(__file__).resolve().with_name("hardening.toml")
_PARENTS = Path(__file__).resolve().parents
MODE_FILE = _BUNDLED if _BUNDLED.is_file() else (
    _PARENTS[5] / "production" / "hardening.toml" if len(_PARENTS) > 5 else None)


def hardening_profile() -> tuple[str, dict[str, Any]]:
    """The active mode (hardening.toml ``mode``, or ``AIGP_HARDENING_MODE``) and the verified hub head's edition
    switches (the hub control set's ``deployment.edition.*`` fields, signed with the bundle); no head gives no values.
    A missing file raises."""
    if MODE_FILE is None or not MODE_FILE.is_file():
        raise RuntimeError("hardening.toml is in neither the Console package nor a source checkout; "
                           "rebuild the Lambda bundle with build_bundle.py")
    config = tomllib.loads(MODE_FILE.read_text(encoding="utf-8"))
    value = os.getenv("AIGP_HARDENING_MODE", config.get("mode"))
    mode = value if value in PROFILES else "production"
    from aigp_console_api.control_bundles import (
        hub_pair,  # lazy: control_bundles is a heavier import
    )

    pair = hub_pair(os.environ)
    edition = pair[0].edition if pair else None
    return mode, dict(edition.parameters) if edition else {}


def separation_of_duties_off() -> str | None:
    """The label approvals record when the verified hub head's edition ``SeparationOfDuties`` reads exactly ``false``
    ("off (demo)", owner 2026-12-12; hub control set ``deployment.edition.separation_of_duties``); None when it is on.
    Unset or unreadable means on (fail closed)."""
    from aigp_console_api.control_bundles import (
        hub_edition_value,  # lazy: control_bundles imports this module's users
    )

    try:
        if hub_edition_value("SeparationOfDuties") != "false":
            return None
        return f"off ({hub_edition_value('HardeningMode')})"
    except Exception:  # an unreadable or unset edition keeps separation of duties
        LOGGER.warning("demo_mode.separation_of_duties_unreadable", exc_info=True)
        return None


def separation_of_duties_waiver(same_person: bool, refusal: Exception) -> str | None:
    """The two-person rule at one Console approval site: different people give None; the same person raises
    ``refusal`` unless separation of duties is off, then gets the label the approval records."""
    if not same_person:
        return None
    waiver = separation_of_duties_off()
    if waiver is None:
        raise refusal
    return waiver


def hardening_mode() -> str:
    """The hardening mode name from hardening.toml."""
    return hardening_profile()[0]


def require_demo(feature: str) -> None:
    """Refuse the feature unless the hardening mode is demo."""
    if hardening_mode() != "demo":
        raise RuntimeError(f"{feature} is only allowed when the hardening mode is demo")


DEMO_ISSUER_REF = "issuer:aigp-demo-unsigned"


class DemoApprovalIssuer:
    """Keeps the approve step; records a digest proof instead of a KMS signature."""

    def issue(self, document):
        """Issue an unsigned demo approval proof for the document."""
        proof = {"envelope": {"decision": document}, "digest": content_digest(document), "signature": None,
                 "profile": "demo-unsigned"}
        return DEMO_ISSUER_REF, canonical_bytes(proof).decode()


def verify_demo_approval(issuer_ref: str, proof: dict[str, Any], decision: dict[str, Any]) -> None:
    """The worker's check of a ``DemoApprovalIssuer`` proof: demo mode only, bound to the exact decision."""
    require_demo("Unsigned deployment approval")
    envelope = proof.get("envelope")
    if (issuer_ref != DEMO_ISSUER_REF or proof.get("profile") != "demo-unsigned" or not isinstance(envelope, dict)
            or envelope.get("decision") != decision or proof.get("digest") != content_digest(decision)):
        raise ValueError("Demo approval is not bound to the exact approved decision")


def approval_issuer_factory():
    """``AIGP_CONSOLE_APPROVAL_ISSUER`` hook for demo stacks."""
    require_demo("Unsigned deployment approval")
    return DemoApprovalIssuer()
