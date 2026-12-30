"""AgentCore Runtime platform and compute enums have one definition.

Health, FinOps, the Runtime spec and Delivery each had their own copy, and Delivery
spelled compute types upper-case while Health and FinOps used lower-case.
"""

from __future__ import annotations

from aigp.shared.contracts.execution.models import (
    RuntimeComputeType,
    RuntimePlatformVersion,
)


def test_platform_values_match_the_agentcore_api() -> None:
    assert [item.value for item in RuntimePlatformVersion] == ["V1", "V2"]


def test_compute_type_parses_stored_upper_and_lower_case_records() -> None:
    assert RuntimeComputeType("MICROVM") is RuntimeComputeType.MICROVM
    assert RuntimeComputeType("instances") is RuntimeComputeType.INSTANCES
    assert RuntimeComputeType.MICROVM.value == "microvm"
