"""In-memory SSM and AgentCore rate-limit clients for the use-case delete tests."""
from __future__ import annotations


class AwsError(Exception):
    """A botocore-shaped error: ``response["Error"]["Code"]``."""

    def __init__(self, code: str) -> None:
        super().__init__(code)
        self.response = {"Error": {"Code": code}}


class FakeSsm:
    def __init__(self, values: dict[str, str]) -> None:
        self.values = values

    def get_parameter(self, Name):  # noqa: N803 - the boto3 keyword
        if Name not in self.values:
            raise AwsError("ParameterNotFound")
        return {"Parameter": {"Value": self.values[Name]}}


class FakeRateLimits:
    """get / update / delete of Gateway rate limits; update refuses an empty list as the service does."""

    def __init__(self, limits: dict[str, list]) -> None:
        self.limits = limits

    def get_gateway_rate_limit(self, gatewayIdentifier, rateLimitId):  # noqa: N803
        return {"rateLimitId": rateLimitId, "entries": self.limits[rateLimitId]}

    def update_gateway_rate_limit(self, gatewayIdentifier, rateLimitId, entries):  # noqa: N803
        if not entries:
            raise AwsError("ValidationException")
        self.limits[rateLimitId] = entries

    def delete_gateway_rate_limit(self, gatewayIdentifier, rateLimitId):  # noqa: N803
        del self.limits[rateLimitId]
