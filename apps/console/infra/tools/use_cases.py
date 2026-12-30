"""The use cases an environment onboards, as data (DR29 A): demo.toml ``[[use_cases]]`` is their one owner.

aigp starts with no use case: a use case is onboarded through the Console (its registry record), and an environment
file may seed records here. ``derive`` fills the environment data once at load time:

- ``identity.GroupScopeMappingsJson``: ``[group_scopes]`` only (T8.5b: the Console reads each use case's scopes from
  its registry record; ``[use_case_grants]`` is the seed's grants).

The record schema is the registry's (aigp_console_api.use_case_registry); demo.toml ``[[use_cases]]`` is its
bootstrap seed (use_case_kit.py seed-use-cases).
"""

from __future__ import annotations

import json

from aigp_console_api import use_case_registry as registry


class UseCaseError(ValueError):
    """The use-case list or a reference to it is wrong (fail closed)."""


UseCase = registry.UseCase


def records(config: dict) -> tuple[UseCase, ...]:
    """The validated ``[[use_cases]]`` (none by default); ids and refs are unique."""
    found = tuple(UseCase.model_validate(item) for item in config.get("use_cases", ()))
    for field in ("id", "use_case_ref", "application_ref"):
        values = [getattr(item, field) for item in found]
        if len(set(values)) != len(values):
            raise UseCaseError(f"[[use_cases]] {field} values repeat: {values}")
    return found


def find(config: dict, use_case: str) -> dict:
    """The raw record (id or use-case ref)."""
    found = [item for item in config.get("use_cases", ()) if use_case in (item["id"], item["use_case_ref"])]
    if len(found) != 1:
        raise UseCaseError(f"{use_case!r} is not one [[use_cases]] record (known: "
                           f"{[item['id'] for item in config.get('use_cases', ())]})")
    return found[0]


def derive(config: dict) -> dict:
    """Fill the per-use-case values of one environment's data in place (see the module docstring); fail closed."""
    records(config)  # validates the [[use_cases]] seed records
    if "group_scopes" in config:
        config.setdefault("identity", {})["GroupScopeMappingsJson"] = json.dumps(config["group_scopes"],
                                                                                 separators=(",", ":"))
    return config
