"""Container artifact cleanup adapters."""

from aigp_delivery.deployment.cleanup.aws.base import SweeperCleaner
from aigp_delivery.deployment.teardown import ResourceSweeper


def ecr_cleaner(sweeper: ResourceSweeper) -> SweeperCleaner:
    return SweeperCleaner(sweeper.sweep_ecr_repository, strict_in_hard=True)
