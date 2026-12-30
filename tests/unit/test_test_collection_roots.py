"""Every tracked pytest file sits under a path the local gate collects.

``blueprints/shared/context/tests/test_boundary_proof.py`` sat outside every path
and never ran.
"""

from __future__ import annotations

import subprocess
import tomllib
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
# pyproject testpaths, plus the roots of the local_ci.py api-and-architecture step.
GATE_ONLY_ROOTS = ("apps/console/api/tests",)


def test_every_test_file_is_under_a_collected_root() -> None:
    config = tomllib.loads((ROOT / "pyproject.toml").read_text(encoding="utf-8"))
    roots = (*config["tool"]["pytest"]["ini_options"]["testpaths"], *GATE_ONLY_ROOTS)
    files = subprocess.run(
        ["git", "ls-files", "*test_*.py", "*_test.py"],
        cwd=ROOT,
        check=True,
        capture_output=True,
        text=True,
    ).stdout.split()
    outside = [path for path in files if not path.startswith(tuple(f"{root}/" for root in roots))]
    assert outside == []
