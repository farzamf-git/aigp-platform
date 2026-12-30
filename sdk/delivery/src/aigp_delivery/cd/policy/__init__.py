"""Environment policy, artifact binding, and lifecycle rules."""

from aigp_delivery.cd.policy.artifact_binding import require_candidate_artifact_binding

__all__ = [
    "require_candidate_artifact_binding",
]
