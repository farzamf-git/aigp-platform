"""Temporal worker image requirement for delivery composition."""

from aigp.shared.contracts import DeployableImageRequirement

TEMPORAL_WORKER_IMAGE = DeployableImageRequirement(
    name="temporal-worker",
    owner="agentic-durable",
    dockerfile="containers/Dockerfile.temporal-worker",
    platform="linux/amd64",
)

