"""Generate the committed Console OpenAPI contract deterministically."""

from __future__ import annotations

import argparse
import json
import tomllib
from pathlib import Path

from aigp_console_api.main import create_app


def _default_output() -> Path:
    source = Path(__file__).resolve()
    project = source.parents[2]
    metadata = project / "pyproject.toml"
    # Preserve committed-contract generation in an actual source checkout.
    # Installed entry points write to the caller's workspace, never the interpreter.
    if (
        metadata.is_file()
        and (project / "src" / "aigp_console_api" / "openapi.py").resolve() == source
        and tomllib.loads(metadata.read_text(encoding="utf-8")).get("project", {}).get("name")
        == "aigp-console-api"
    ):
        return project / "openapi.json"
    return Path.cwd() / "openapi.json"


DEFAULT_OUTPUT = _default_output()


def _compact(value) -> str:
    return json.dumps(value, sort_keys=True, separators=(",", ":"))


def _one_per_line(mapping: dict, indent: str) -> str:
    """A JSON object with one compact ``"key": value`` entry per line (sorted keys)."""
    lines = ",\n".join(f"{indent}  {json.dumps(key)}: {_compact(mapping[key])}" for key in sorted(mapping))
    return "{\n" + lines + "\n" + indent + "}"


def render_openapi() -> str:
    """The OpenAPI document with one path and one schema per line (sorted keys, compact) so diffs stay small,
    as render_inventory does for the wire inventory. Parsed, it equals the document the app serves."""
    document = create_app().openapi()
    entries = []
    for key in sorted(document):
        if key == "paths":
            body = _one_per_line(document["paths"], "  ")
        elif key == "components":
            components = document["components"]
            body = "{\n" + ",\n".join(
                f"    {json.dumps(name)}: "
                + (_one_per_line(components[name], "    ") if name == "schemas" else _compact(components[name]))
                for name in sorted(components)
            ) + "\n  }"
        else:
            body = _compact(document[key])
        entries.append(f"  {json.dumps(key)}: {body}")
    return "{\n" + ",\n".join(entries) + "\n}\n"


def main(argv: list[str] | None = None) -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, default=_default_output())
    arguments = parser.parse_args(argv)
    arguments.output.write_text(render_openapi(), encoding="utf-8")


__all__ = ["DEFAULT_OUTPUT", "main", "render_openapi"]


if __name__ == "__main__":
    main()
