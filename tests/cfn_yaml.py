"""One YAML loader for tests that read CloudFormation templates with short-form intrinsics.

Each short tag becomes its long form as written: !Ref x -> {"Ref": x}, any other !Tag v -> {"Fn::Tag": v}.
It does not split !GetAtt or treat !Condition specially, unlike apps/console/infra/tools/host.py CfnLoader,
so tests that compare raw template shapes keep the exact values they read.
"""

import yaml


class Loader(yaml.SafeLoader):
    """A SafeLoader that turns CloudFormation short-form tags into their long form."""


def _intrinsic(loader, suffix, node):
    name = "Ref" if suffix == "Ref" else f"Fn::{suffix}"
    value = (loader.construct_scalar(node) if isinstance(node, yaml.ScalarNode)
             else loader.construct_sequence(node) if isinstance(node, yaml.SequenceNode) else loader.construct_mapping(node))
    return {name: value}


Loader.add_multi_constructor("!", _intrinsic)
