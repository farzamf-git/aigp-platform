"""Bedrock model-evaluation provider."""

from aigp.governance.evaluation.providers.bedrock.jobs import (
    BedrockEvaluationJobSpec,
    run_bedrock_evaluation_job,
)

__all__ = [
    "BedrockEvaluationJobSpec",
    "run_bedrock_evaluation_job",
]
