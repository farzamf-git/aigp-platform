"""Deterministic AgentCore Runtime test doubles."""

from aigp.execution.runtime.agentcore.testing.fakes import (
    FakeAgentCoreApp,
    FakeAgentCoreDataClient,
    FakeStreamingBody,
    RecordingRuntimeInvoker,
)

__all__ = [
    "FakeAgentCoreApp",
    "FakeAgentCoreDataClient",
    "FakeStreamingBody",
    "RecordingRuntimeInvoker",
]
