"""Repository documentation freshness and navigation checks."""

from __future__ import annotations

import re
from pathlib import Path
from urllib.parse import unquote

ROOT = Path(__file__).parents[2]
RETIRED_SECTION_MARKER = "\N{SECTION SIGN}"
SOURCE_DOC_SUFFIXES = {".js", ".py", ".sh", ".toml", ".ts", ".tsx", ".yaml", ".yml"}
IGNORED_TREE_PARTS = {".git", ".venv", ".pytest_cache", "build", "node_modules", "dist", "test-results", "playwright-report", "__pycache__"}


def _markdown_files() -> list[Path]:
    return sorted(
        path for path in ROOT.rglob("*.md") if not IGNORED_TREE_PARTS.intersection(path.parts)
    )


def _local_link_target(source: Path, raw_target: str) -> Path | None:
    target = raw_target.strip()
    if target.startswith("<") and target.endswith(">"):
        target = target[1:-1]
    target = target.split("#", 1)[0].strip()
    if not target or target.startswith(("http://", "https://", "mailto:", "data:")):
        return None
    # Drop an optional Markdown title after a non-angle-bracket target.
    target = re.split(r'\s+["\']', target, maxsplit=1)[0]
    return (source.parent / unquote(target)).resolve()


def test_all_markdown_local_links_resolve() -> None:
    broken: list[str] = []
    pattern = re.compile(r"!?\[[^\]]*]\(([^)]+)\)")
    for source in _markdown_files():
        for raw_target in pattern.findall(source.read_text(encoding="utf-8")):
            target = _local_link_target(source, raw_target)
            if target is not None and not target.exists():
                broken.append(f"{source.relative_to(ROOT)} -> {raw_target}")
    assert not broken, "Broken documentation links:\n" + "\n".join(broken)


def test_documentation_has_no_retired_roadmap_section_references() -> None:
    offenders = [
        str(path.relative_to(ROOT))
        for path in _markdown_files()
        if RETIRED_SECTION_MARKER in path.read_text(encoding="utf-8")
    ]
    assert not offenders, (
        "Numbered design sections are not stable documentation references: " + ", ".join(offenders)
    )


def test_source_documentation_has_no_retired_roadmap_section_references() -> None:
    offenders = [
        str(path.relative_to(ROOT))
        for path in ROOT.rglob("*")
        if path.is_file()
        and (path.suffix in SOURCE_DOC_SUFFIXES or path.name.startswith("Dockerfile"))
        and not IGNORED_TREE_PARTS.intersection(path.parts)
        and RETIRED_SECTION_MARKER in path.read_text(encoding="utf-8")
    ]
    assert not offenders, (
        "Source comments/docstrings must name the capability rather than an unstable "
        "numbered design section: " + ", ".join(offenders)
    )

