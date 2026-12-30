"""Ready-to-compose local and production Evaluation profiles."""

from aigp.governance.evaluation.profiles.local import LocalEvaluationProfile
from aigp.governance.evaluation.profiles.production import ProductionEvaluationProfile

__all__ = [
    "LocalEvaluationProfile",
    "ProductionEvaluationProfile",
]
