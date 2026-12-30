"""The registry record design rule (hub:registry_record_design): the candidate template's Agent Registry record is
met, missing or unknown against the hub design and the registry's required custom metadata. Hermetic: text only."""
from __future__ import annotations

from aigp_console_api.build_review import RuleStatus
from aigp_console_api.registry_visibility import record_design_result, required_metadata

UC = "use-case:simple-rag"
DESIGN = {"registry.allowed_record_kinds": ["AGENT", "CUSTOM"], "registry.record.name_prefix": "{use_case}.",
          "registry.record.required_fields": ["Description", "DisplayName"]}


def template(record_type="AGENT", use_case=f'"{UC}"') -> str:
    metadata = "\n".join(f"          {key}: x" for key in required_metadata() if key != "use_case")
    return f"""Resources:
  Record:
    Type: AWS::AgentRegistry::RegistryRecord
    Properties:
      RegistryId: abcdefghijkl
      Name: simple-rag.agent
      DisplayName: Simple RAG
      Description: The simple RAG agent.
      RecordType: {record_type}
      Descriptors: {{}}
      CustomMetadata:
          use_case: {use_case}
{metadata}
"""


def test_a_record_that_meets_the_design_is_met_a_wrong_type_is_missing_and_an_intrinsic_is_unknown():
    assert record_design_result(template(), UC, DESIGN).status is RuleStatus.MET
    wrong = record_design_result(template(record_type="MCP"), UC, DESIGN)
    assert wrong.status is RuleStatus.MISSING and "RecordType MCP" in wrong.reason
    unknown = record_design_result(template(use_case='!Sub "use-case:${Id}"'), UC, DESIGN)
    assert unknown.status is RuleStatus.UNKNOWN and "use_case is not a literal" in unknown.reason
    none = record_design_result("Resources: {}\n", UC, DESIGN)
    assert none.status is RuleStatus.MISSING
    short = record_design_result(template().replace("      DisplayName: Simple RAG\n", ""), UC, DESIGN)
    assert short.status is RuleStatus.MISSING and "DisplayName is not set" in short.reason
