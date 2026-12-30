"""Structural ports for model inference."""

from __future__ import annotations

from typing import Protocol

from aigp.shared.contracts.inference.models import (
    InferenceInvocation,
    InferenceResponse,
)


class InferenceInvoker(Protocol):
    """Invoke exactly the target carried by the invocation."""

    def invoke(self, invocation: InferenceInvocation) -> InferenceResponse: ...
