"""One AST import scan for the boundary and ownership tests.

Each test used to walk ast.Import and ast.ImportFrom itself. They share this scan, so a fix
(for example to relative imports) reaches every boundary test at once. The tests keep their
own forbidden sets and assertions.
"""

import ast
from pathlib import Path


def import_lines(source: Path | ast.AST, *, absolute_only: bool = False) -> list[tuple[int, str]]:
    """(line, module) for each name in an ast.Import and each ast.ImportFrom module.

    A bare relative import (from . import x) has no module and is skipped. absolute_only also
    skips relative imports that name a module (from .x import y).
    """
    tree = (
        source
        if isinstance(source, ast.AST)
        else ast.parse(source.read_text(encoding="utf-8"), filename=str(source))
    )
    found: list[tuple[int, str]] = []
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            found.extend((node.lineno, alias.name) for alias in node.names)
        elif (
            isinstance(node, ast.ImportFrom) and node.module and not (absolute_only and node.level)
        ):
            found.append((node.lineno, node.module))
    return found


def imported_modules(source: Path | ast.AST, *, absolute_only: bool = False) -> set[str]:
    """Every imported module name, dotted (aigp.shared.identity)."""
    return {name for _, name in import_lines(source, absolute_only=absolute_only)}


def import_roots(source: Path | ast.AST, *, absolute_only: bool = False) -> set[str]:
    """The top-level package of every imported module (aigp)."""
    return {
        name.partition(".")[0] for name in imported_modules(source, absolute_only=absolute_only)
    }
