"""AgentCore Runtime target definition."""

from typing import Literal

from aigp.control_plane.gateway.targets.common import DefaultContractTargetDefinition
from aigp.control_plane.gateway.targets.types import TargetProtocol
from aigp.shared.contracts import ContractKind


class RuntimeTargetDefinition(DefaultContractTargetDefinition):
    """AgentCore Runtime target reached through path-based Gateway invocation."""

    contract_kind = ContractKind.AGENT_TO_AGENT
    contract_target = "agent-runtime"

    protocol: Literal[TargetProtocol.AGENTCORE_RUNTIME] = TargetProtocol.AGENTCORE_RUNTIME
    agent_runtime_arn: str | None = None


