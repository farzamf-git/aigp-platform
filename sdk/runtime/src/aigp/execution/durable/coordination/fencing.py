"""Fencing-token validation."""

from aigp.execution.durable.errors import StaleFencingTokenError


def require_current_fencing_token(expected: int, supplied: int) -> None:
    """Reject stale workers even if their earlier lease once looked valid."""

    if supplied != expected:
        raise StaleFencingTokenError(f"stale fencing token {supplied}; current token is {expected}")


