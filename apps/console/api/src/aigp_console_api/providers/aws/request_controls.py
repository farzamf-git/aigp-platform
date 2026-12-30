"""Request-control fields of the signed control store (roadmap 3.H1) that the Console still reads.

``rate.requests_per_minute`` / ``rate.tokens_per_minute`` are the use case's RPM and TPM; GET /v1/execute/rate-usage
reads them with ``limit``. A field no level sets is not enforced.
"""

from __future__ import annotations

RPM, TPM = "rate.requests_per_minute", "rate.tokens_per_minute"


class RequestControlInvalid(ValueError):
    """A control value the Gateway cannot enforce as written (fail closed: the call is refused)."""


def limit(controls, field) -> int | None:
    """A positive whole-number limit, or None when no level sets it."""
    value = controls.get(field)
    if value is None:
        return None
    if type(value) is not int or value < 1:
        raise RequestControlInvalid(f"{field} must be a whole number of at least 1")
    return value


__all__ = ["RPM", "TPM", "RequestControlInvalid", "limit"]
