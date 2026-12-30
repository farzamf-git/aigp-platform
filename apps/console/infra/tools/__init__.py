"""The Console infrastructure tools, one importable package: ``apps.console.infra.tools.<tool>`` from the repository root.

Each tool still runs as a script (``python apps/console/infra/tools/host.py ...``); a tool run that way puts the
repository root on ``sys.path`` itself, so its imports of this package resolve the same way as under pytest.
"""
from __future__ import annotations

import importlib


def sibling_tool(name: str):
    """The sibling tool module ``name`` (a fixed repository module, never adopter input), imported once per process."""
    return importlib.import_module(f"{__name__}.{name}")
