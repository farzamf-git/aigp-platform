"""Gate: no template can replace an AWS::Lambda::Version without changing its function.

Lambda publishes a version only from a changed function (API_PublishVersion), so every input of a version's
replacement properties must also feed the function outside its Tags (resource-requirements/AWS.Lambda.Version.yaml
replacement_coupling). demo aigp-demo-test-call failed this on 2026-11-11 (AlreadyExists).
"""

from __future__ import annotations

from pathlib import Path

import pytest
import yaml

from tests.cfn_yaml import Loader

ROOT = Path(__file__).resolve().parents[2]
SIBLING = ROOT.parent / "onboarding-agent"
TEMPLATES = sorted((ROOT / "apps/console/infra/templates").glob("*.yaml")) + sorted((SIBLING / "kit").glob("**/*.yaml"))


def requirements():
    from apps.console.infra.tools import resource_requirements as module
    return module


def load(path: Path) -> dict:
    return yaml.load(path.read_text(encoding="utf-8"), Loader=Loader) or {}


@pytest.mark.parametrize("path", [path for path in TEMPLATES if "AWS::Lambda::Version" in path.read_text(encoding="utf-8")],
                         ids=lambda path: path.name)
def test_no_version_replacement_without_a_function_change(path):
    assert requirements().replacement_coupling_errors(load(path)) == []


def test_the_rule_catches_the_live_failure():
    template = {"Parameters": {"SourceRevision": {"Type": "String"}}, "Resources": {
        "Function": {"Type": "AWS::Lambda::Function", "Properties": {
            "Description": "fixed", "Tags": [{"Key": "aigp:source-revision", "Value": {"Ref": "SourceRevision"}}]}},
        "Version": {"Type": "AWS::Lambda::Version", "Properties": {
            "FunctionName": {"Ref": "Function"}, "Description": {"Fn::Sub": "test call at ${SourceRevision}"}}}}}
    errors = requirements().replacement_coupling_errors(template)
    assert len(errors) == 1 and "['SourceRevision']" in errors[0]
    template["Resources"]["Function"]["Properties"]["Description"] = {"Fn::Sub": "at ${SourceRevision}"}
    assert requirements().replacement_coupling_errors(template) == []


def test_a_version_of_an_outside_function_fails_closed():
    template = {"Resources": {"Version": {"Type": "AWS::Lambda::Version", "Properties": {"FunctionName": "other"}}}}
    assert "must be a Ref" in requirements().replacement_coupling_errors(template)[0]
