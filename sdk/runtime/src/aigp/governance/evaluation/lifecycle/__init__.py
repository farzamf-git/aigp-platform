"""Evaluation-owned lifecycle contracts and governed deletion orchestration."""

from aigp.governance.evaluation.lifecycle.models import (
    EvaluationResourceKind,
    EvaluationResourceRef,
    EvaluationTeardownPlan,
)
from aigp.governance.evaluation.lifecycle.service import (
    EvaluationLifecyclePort,
    execute_evaluation_teardown,
)

__all__ = [
    "EvaluationLifecyclePort",
    "EvaluationResourceKind",
    "EvaluationResourceRef",
    "EvaluationTeardownPlan",
    "execute_evaluation_teardown",
]
