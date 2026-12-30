"""Observability integration for privacy-safe policy evidence."""

from aigp.governance.policies.temporal.enforcement import TemporalEnforcementResult


def policy_result_attributes(result: TemporalEnforcementResult) -> dict[str, str | bool | int]:
    """Return bounded, low-cardinality policy attributes for logs/spans."""

    attributes: dict[str, str | bool | int] = {
        "policy_ref": result.policy_ref,
        "action": result.action,
        "outcome": "allowed" if result.decision.allowed else "denied",
        "reason_code": result.decision.reason.split(":", 1)[0],
        "enforced": result.enforced,
    }
    if result.prerequisite_age_seconds is not None:
        attributes["prerequisite_age_seconds"] = result.prerequisite_age_seconds
    return attributes
