"""Execute live reads from AWS: hub Gateway targets and per-use-case TPM/RPM (roadmap 2.G).

Read-only calls, one client per service, boto3 imported lazily and every client injectable. A failed call raises
``LiveReadUnavailable`` carrying the AWS error verbatim; the routes turn it into the contract's "unavailable" form,
never a zero.
"""
from __future__ import annotations

from datetime import datetime

from botocore.exceptions import BotoCoreError, ClientError


class LiveReadUnavailable(RuntimeError):
    """An AWS read failed or returned no usable evidence; the message is the AWS error as AWS gave it."""


def _client(service, client, region):
    if client is not None:
        return client
    import boto3  # lazy: importing this module makes no AWS client

    from aigp.shared.aws import sdk_config

    try:
        return boto3.client(service, region_name=region, config=sdk_config(connect_timeout=3, read_timeout=10,
                                                                            max_attempts=2))
    except BotoCoreError as error:  # e.g. no Region: the read is unavailable, never a crash
        raise LiveReadUnavailable(str(error)) from error


def _call(method, **arguments):
    try:
        return method(**arguments)
    except (ClientError, BotoCoreError) as error:
        raise LiveReadUnavailable(str(error)) from error


class GatewayTargetsReader:
    """``bedrock-agentcore-control`` ListGatewayTargets, then GetGatewayTarget per target, on one Gateway."""

    def __init__(self, *, client=None, region=None):
        self._client, self._region = client, region

    def targets(self, gateway_id: str) -> list[dict]:
        client = _client("bedrock-agentcore-control", self._client, self._region)
        summaries, token = [], None
        while True:
            arguments = {"gatewayIdentifier": gateway_id, "maxResults": 100}
            if token:
                arguments["nextToken"] = token
            response = _call(client.list_gateway_targets, **arguments)
            summaries.extend(response.get("items", ()))
            token = response.get("nextToken")
            if not token:
                break
        return [_call(client.get_gateway_target, gatewayIdentifier=gateway_id, targetId=item["targetId"])
                for item in summaries]


class RateUsageReader:
    """The busiest minute of tokens and requests in a window, from CloudWatch ``GetMetricData``."""

    def __init__(self, *, client=None, region=None):
        self._client, self._region = client, region

    def peak_per_minute(self, namespace: str, dimension: str, use_case_ref: str,
                        start: datetime, end: datetime) -> tuple[int, int]:
        client = _client("cloudwatch", self._client, self._region)
        queries = [{"Id": metric_id, "ReturnData": True, "MetricStat": {
            "Metric": {"Namespace": namespace, "MetricName": name,
                       "Dimensions": [{"Name": dimension, "Value": use_case_ref}]},
            "Period": 60, "Stat": "Sum"}} for metric_id, name in (("tokens", "Tokens"), ("requests", "Requests"))]
        values: dict[str, list[float]] = {"tokens": [], "requests": []}
        token = None
        while True:
            arguments = {"MetricDataQueries": queries, "StartTime": start, "EndTime": end}
            if token:
                arguments["NextToken"] = token
            response = _call(client.get_metric_data, **arguments)
            for result in response.get("MetricDataResults", ()):
                if result.get("StatusCode") not in ("Complete", "PartialData"):
                    raise LiveReadUnavailable(f"CloudWatch {result.get('Id')}: {result.get('StatusCode')} "
                                              f"{result.get('Messages')}")
                values[result["Id"]].extend(result.get("Values", ()))
            token = response.get("NextToken")
            if not token:
                break
        if not values["tokens"] and not values["requests"]:  # a missing metric looks the same: unknown, not 0
            raise LiveReadUnavailable(f"CloudWatch has no {namespace} datapoints for {dimension}={use_case_ref}")
        return int(max(values["tokens"], default=0)), int(max(values["requests"], default=0))


__all__ = ["GatewayTargetsReader", "LiveReadUnavailable", "RateUsageReader"]
