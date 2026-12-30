"""Normalized process-execution results."""

from aigp.shared.contracts import ImmutableSchema


class CommandExecution(ImmutableSchema):
    """In-memory subprocess result; raw streams never enter CI evidence."""

    returncode: int
    stdout: str = ""
    stderr: str = ""


__all__ = ["CommandExecution"]
