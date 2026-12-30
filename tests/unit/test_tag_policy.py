"""The tag policy gate (apps/console/infra/guard/tag-policy.json, the single owner).

Every committed template is on exactly one deploy path. A host stack (the owner stacks too, T4.1) gets the required
tags as stack tags (host.py plan_tags), which CloudFormation copies to each taggable resource; a type
the policy lists as not copying them, and every taggable kit resource (the hook-up flow sets no stack tags), must carry
them itself. "Taggable" is the CloudFormation registry schema's tagging.taggable (cfn-lint's bundled schemas).
"""

from __future__ import annotations

import json
import tomllib
from pathlib import Path

import pytest
import yaml
from cfnlint.schema import PROVIDER_SCHEMA_MANAGER

from tests.cfn_yaml import Loader
from tests.support.live_values import require_live_files

ROOT = Path(__file__).resolve().parents[2]
POLICY = json.loads((ROOT / "apps/console/infra/guard/tag-policy.json").read_text(encoding="utf-8"))
require_live_files()  # demo.toml: absent from the public export
AIGP_ENV = tomllib.loads((ROOT / "apps/console/infra/config/demo.toml").read_text(encoding="utf-8"))
TEMPLATES = POLICY["templates"]


def live_state():
    from apps.console.infra.tools import live_state as module
    return module


def path(location: str) -> Path:
    return ROOT / location


def host_templates() -> set[str]:
    return {*TEMPLATES["host"], *(step["template"] for step in AIGP_ENV["stack_steps"].values())}


def classified() -> list[str]:
    return [*host_templates(), *TEMPLATES["kit"], *TEMPLATES["not-in-environment"]]


def committed() -> set[str]:
    return {str(item.relative_to(ROOT)) for item in (ROOT / "apps/console/infra/templates").glob("*.yaml")}


def tag_property(kind: str) -> str | None:
    tagging = PROVIDER_SCHEMA_MANAGER.get_resource_schema("us-west-2", kind).schema.get("tagging") or {}
    return tagging.get("tagProperty", "").removeprefix("/properties/") if tagging.get("taggable") else None


def resource_tags(body: dict, prop: str) -> dict:
    tags = (body.get("Properties") or {}).get(prop) or {}
    return {item["Key"]: item["Value"] for item in tags} if isinstance(tags, list) else dict(tags)


def gaps(location: str) -> list[str]:
    """Each taggable resource of the template without the tags it must carry itself, with the missing keys."""
    kit = location in TEMPLATES["kit"]
    template = yaml.load(path(location).read_text(encoding="utf-8"), Loader=Loader)  # noqa: S506 - SafeLoader
    found = []
    for logical, body in template.get("Resources", {}).items():
        kind = body["Type"]
        prop = tag_property(kind) if kind.startswith("AWS::") else None
        if prop is None:
            continue
        if kit:
            need = [*POLICY["required_tags"], *POLICY["kit"]["required_tags"]]
        elif kind in POLICY["stack_tags_do_not_propagate"]["types"]:
            need = list(POLICY["required_tags"])
        else:
            continue  # the stack tags reach it
        missing = sorted(set(need) - set(resource_tags(body, prop)))
        if missing:
            found.append(f"{location} {logical} ({kind}): {missing}")
    return found


def test_every_committed_template_is_on_exactly_one_deploy_path():
    names = classified()
    assert sorted({name for name in names if names.count(name) > 1}) == []
    assert sorted(committed() - set(names)) == [], "add the new template to tag-policy.json templates"
    assert sorted(name for name in names if not path(name).is_file()) == []


def test_no_template_resource_that_supports_tags_lacks_the_required_tags():
    assert [gap for name in sorted(set(classified()) - set(TEMPLATES["not-in-environment"]))
            for gap in gaps(name)] == []


def test_required_tags_and_gaps_follow_the_policy():
    module = live_state()
    tags = module.required_tags("demo", "console")
    assert tags == {"aigp:project": "AIGP", "aigp:owner": "AIGP", "aigp:managed-by": "cloudformation",
                    "aigp:environment": "demo", "aigp:capability": "console"}
    assert "aigp:environment" not in module.required_tags(None, "console")
    with pytest.raises(module.LiveStateError, match="capability"):
        module.required_tags("demo", "")
    with pytest.raises(module.LiveStateError, match="both"):
        module.required_tags("demo", "use-case", use_case_ref="use-case:aigp-assistant")
    assert module.missing_tags(tags) == ()
    assert module.missing_tags({**tags, "aigp:owner": "build"}) == ()  # the Build-owned bucket
    assert module.missing_tags({**tags, "aigp:project": "other"}) == ("aigp:project=other",)
    kit = {**tags, "aigp:capability": POLICY["kit"]["capability"], "aigp:use-case-ref": "use-case:aigp-assistant"}
    assert module.missing_tags(kit) == ("aigp:stage",)
    # The use-case key carries aigp:use-case-ref but is an demo stack resource, not a kit one.
    assert module.missing_tags({**tags, "aigp:use-case-ref": "use-case:aigp-assistant"}) == ()


def test_stack_tags_prints_the_tag_policy_tags_file(capsys):
    """The first bootstrap in a new account (before host.py has an owner to check) takes its --tags from here."""
    module = live_state()
    assert module.main(["stack-tags", "--environment", "demo", "--capability", "bootstrap"]) == 0
    printed = json.loads(capsys.readouterr().out)
    assert {item["Key"]: item["Value"] for item in printed} == module.required_tags("demo", "bootstrap")
