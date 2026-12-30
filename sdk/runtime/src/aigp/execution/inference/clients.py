"""Bedrock model-plane client accessors over the shared AWS foundation.

Generic clients/resources are owned by :mod:`aigp.shared.aws`. This module exposes
only model-plane accessors. The former ``get_client``/``get_resource`` names are
retained as temporary compatibility aliases.
"""

from __future__ import annotations

from typing import Any

from aigp.shared.aws import RetryMode
from aigp.shared.aws import client as aws_client
from aigp.shared.aws import resource as aws_resource
from aigp.shared.config import AwsEnvironment


def get_client(service_name: str, region_name: str | AwsEnvironment) -> Any:
    """Return a cached boto3 client for ``service_name`` in a region.

    ``region_name`` may be a region string or an :class:`AwsEnvironment` (the
    region is read from it) — this library holds no application default. Callers
    that want a config-derived default resolve it before calling (see the app
    adapter). Examples of ``service_name``: ``"bedrock-runtime"``,
    ``"bedrock-agentcore"``, ``"dynamodb"``, ``"s3"``, ``"secretsmanager"``.
    """
    return aws_client(service_name, region_name)


def get_resource(service_name: str, region_name: str | AwsEnvironment) -> Any:
    """Return a cached boto3 resource for ``service_name`` in a region.

    ``region_name`` may be a region string or an :class:`AwsEnvironment`.
    """
    return aws_resource(service_name, region_name)


def bedrock_runtime_client(region_name: str | AwsEnvironment) -> Any:
    """Return the Bedrock **runtime** invoke client (``bedrock-runtime``)."""
    return aws_client(
        "bedrock-runtime",
        region_name,
        retry_mode=RetryMode.ADAPTIVE,
        throttle_scope="bedrock-runtime:model-inference",
    )
