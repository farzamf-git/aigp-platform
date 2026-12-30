"""Control's deterministic checks of a use case's CloudFormation template text (the candidate's stack artifact).

``observability_findings``: every AgentCore Runtime delivers its APPLICATION_LOGS to a CloudWatch log group the
template creates and its TRACES to X-Ray (``AWS::Logs::DeliverySource`` -> ``Delivery`` -> ``DeliveryDestination``),
and the log group, sources, destinations and deliveries carry the use case's ``aigp:use-case-ref`` tag. The same rule
is ``runtime_delivers_logs_and_traces`` in ``infra/guard/use-case-dedicated-services.guard``.
"""
from __future__ import annotations

import yaml

from aigp_console_api.onboarding.use_case_binding import USE_CASE_TAG


class _Loader(yaml.SafeLoader):
    """YAML with CloudFormation's short intrinsics (``!Ref X`` -> ``{"Ref": "X"}``, ``!GetAtt A.B`` -> list)."""


def _intrinsic(loader, suffix, node):
    name = "Ref" if suffix == "Ref" else f"Fn::{suffix}"
    if isinstance(node, yaml.ScalarNode):
        value = loader.construct_scalar(node)
        return {name: value.split(".", 1) if suffix == "GetAtt" else value}
    if isinstance(node, yaml.SequenceNode):
        return {name: loader.construct_sequence(node, deep=True)}
    return {name: loader.construct_mapping(node, deep=True)}


_Loader.add_multi_constructor("!", _intrinsic)


def _refers(value, logical_id: str) -> bool:
    """True when ``value`` is ``Ref``/``GetAtt``/``Sub`` of ``logical_id``."""
    if not isinstance(value, dict):
        return False
    if value.get("Ref") == logical_id:
        return True
    attribute = value.get("Fn::GetAtt")
    if isinstance(attribute, list) and attribute[:1] == [logical_id]:
        return True
    text = value.get("Fn::Sub")
    text = text[0] if isinstance(text, list) else text
    return isinstance(text, str) and ("${" + logical_id) in text


def _tag_value(properties: dict):
    tags = properties.get("Tags")
    if isinstance(tags, dict):
        return tags.get(USE_CASE_TAG)
    return next((item.get("Value") for item in tags or () if isinstance(item, dict) and item.get("Key") == USE_CASE_TAG),
                None)


def _tagged(template: dict, properties: dict, use_case_ref: str) -> bool:
    """The tag equals the use case ref, literally or as a Ref to a parameter whose default is the ref."""
    value = _tag_value(properties)
    if isinstance(value, dict) and "Ref" in value:
        value = (template.get("Parameters") or {}).get(value["Ref"], {}).get("Default")
    return value == use_case_ref


def observability_findings(template_text: str | None, use_case_ref: str) -> tuple[str, ...]:
    """Each missing delivery or tag, in words; an empty tuple means the template delivers both and tags them."""
    if not template_text:
        return ("The candidate carries no template text to check",)
    try:
        template = yaml.load(template_text, Loader=_Loader)  # noqa: S506 - SafeLoader subclass, intrinsics only
    except yaml.YAMLError as error:
        return (f"The template does not parse: {error}"[:1024],)
    resources = template.get("Resources") if isinstance(template, dict) else None
    if not isinstance(resources, dict):
        return ("The template has no Resources",)

    def of(kind):
        return {name: item.get("Properties") or {} for name, item in resources.items()
                if isinstance(item, dict) and item.get("Type") == kind}

    runtimes, groups = of("AWS::BedrockAgentCore::Runtime"), of("AWS::Logs::LogGroup")
    sources, destinations = of("AWS::Logs::DeliverySource"), of("AWS::Logs::DeliveryDestination")
    deliveries = of("AWS::Logs::Delivery")
    if not runtimes:
        return ("The template creates no AgentCore Runtime",)
    findings = []
    used = set()

    def delivered(runtime: str, log_type: str, destination_ok) -> bool:
        for source, props in sources.items():
            if props.get("LogType") != log_type or not _refers(props.get("ResourceArn"), runtime):
                continue
            for delivery, link in deliveries.items():
                if not _refers(link.get("DeliverySourceName"), source):
                    continue
                for destination, target in destinations.items():
                    if _refers(link.get("DeliveryDestinationArn"), destination) and destination_ok(target):
                        used.update({source, delivery, destination})
                        return True
        return False

    def to_log_group(target: dict) -> bool:
        for group in groups:
            if _refers(target.get("DestinationResourceArn"), group):
                used.add(group)
                return target.get("DeliveryDestinationType", "CWL") == "CWL"
        return False

    for runtime in sorted(runtimes):
        if not delivered(runtime, "APPLICATION_LOGS", to_log_group):
            findings.append(f"{runtime}: no APPLICATION_LOGS delivery to a CloudWatch log group in the template")
        if not delivered(runtime, "TRACES", lambda target: target.get("DeliveryDestinationType") == "XRAY"):
            findings.append(f"{runtime}: no TRACES delivery to X-Ray")
    every = {**groups, **sources, **destinations, **deliveries}
    findings.extend(f"{name}: not tagged {USE_CASE_TAG}={use_case_ref}" for name in sorted(used)
                    if not _tagged(template, every[name], use_case_ref))
    return tuple(findings)


__all__ = ["observability_findings"]
