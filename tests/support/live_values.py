"""Skip tests whose live deployment files are absent.

The public export (tools/public_export.py) leaves out the files that hold the live demo
deployment (demo.toml, identity snapshots, IAM calibration records). In this repository they are
committed, so the tests that read them run; in the export the same tests skip with this reason.
"""

from __future__ import annotations

from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
DEMO_ENVIRONMENT = "apps/console/infra/config/demo.toml"


def require_live_files(*names: str) -> None:
    """Skip the calling test module (or test) when any repository-relative file in `names` is absent."""
    missing = [name for name in names or (DEMO_ENVIRONMENT,) if not (ROOT / name).is_file()]
    if missing:
        pytest.skip(
            f"live deployment file(s) {', '.join(missing)} are not in this checkout (public export); "
            "copy apps/console/infra/config/example.toml to demo.toml and fill it to run this test",
            allow_module_level=True,
        )
