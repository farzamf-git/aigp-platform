"""Governed Context Compiler for reusable agentic applications.

The compiler authorizes and minimizes dynamic context before prompt assembly or
agent handoff. It is provider-neutral: Memory, Registry, Durable Execution,
HITL, and applications own source adapters; Identity/Policy own authorization;
Observability receives content-free evidence; Prompt owns final assembly.
"""

from aigp.shared.context.compilation.compiler import (
    ContextCompilationError,
    ContextCompiler,
)
from aigp.shared.context.contracts.models import (
    CompiledContextView,
    ContextBoundaryProof,
    ContextCompilationPlan,
    ContextDestination,
    ContextFragment,
    ContextSourceKind,
    ContextSourceRef,
    ContextTrustLevel,
    DelegationManifest,
    InstructionAuthority,
)
from aigp.shared.context.integrations.sources import AllowAllContextAuthorizer
from aigp.shared.context.tactics.builtin import CallableContextTactic

__all__ = [
    "AllowAllContextAuthorizer",
    "CallableContextTactic",
    "CompiledContextView",
    "ContextBoundaryProof",
    "ContextCompilationError",
    "ContextCompilationPlan",
    "ContextCompiler",
    "ContextDestination",
    "ContextFragment",
    "ContextSourceKind",
    "ContextSourceRef",
    "ContextTrustLevel",
    "DelegationManifest",
    "InstructionAuthority",
]
