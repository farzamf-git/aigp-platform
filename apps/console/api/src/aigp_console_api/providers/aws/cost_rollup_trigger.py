"""The hourly rollup Lambda: AWS reads and writes for ``cost_rollup.rollup.run`` and ``run_activity``.

An EventBridge schedule invokes ``handler`` every hour. It maps each approved use case to its application inference
profile (stack parameter ``ModelRouteModelArn``), AgentCore Runtime (stack output ``RuntimeArn``) and the Lambda
functions and log groups of its stack (``ListStackResources``); the platform stacks (``AIGP_PLATFORM_STACKS`` and the
routes stack) form the AIGP line. Per UTC day it sums the priced AgentCore spans in aws/spans (Runtime, Gateway,
Memory) and the tokens in the Bedrock invocation log group with CloudWatch Logs Insights, reads Lambda Duration and
Invocations and log IncomingBytes with ``GetMetricData``, prices them from the AWS Price List (``GetProducts``, read
once per run) and writes one record per use case and day to the Console state table. It also reads
the Runtime's Invocations, Errors and Latency metrics and counts its Invoke spans in aws/spans, one activity record per
use case per day. Then it writes one health reading per use case from the last 24 hours of Invocations and Errors,
with the thresholds in effect from the control sets. Read-only on everything but its own ``usage-cost-daily``,
``activity-daily`` and ``health`` partitions. boto3 is imported lazily; every client is injectable.
"""

from __future__ import annotations

import json
import logging
import os
import re
import time
from datetime import UTC, datetime
from decimal import Decimal

from aigp_console_api import native_model_routes as model_routes
from aigp_console_api.cost_rollup.contracts import (
    ACTIVITY_PARTITION,
    USAGE_COST_PARTITION,
    USAGE_COST_SCHEMA,
)
from aigp_console_api.cost_rollup.rollup import (
    NO_LOG_DATA,
    PLATFORM_REF,
    TOKEN_TYPES,
    LogData,
    UseCaseMeter,
    run,
    run_activity,
    run_health,
    window,
)
from aigp_console_api.providers.aws.live_reads import _client

LOGGER = logging.getLogger(__name__)
PROFILE_PARAMETER = "ModelRouteModelArn"  # native_deploy fills it with the use case's own application profile
RUNTIME_OUTPUT = "RuntimeArn"  # use-case-dedicated-services.yaml Outputs.RuntimeArn
# Bedrock model invocation log fields (modelId, input.inputTokenCount, output.outputTokenCount):
# https://docs.aws.amazon.com/bedrock/latest/userguide/model-invocation-logging.html ("Log entry format").
# Prompt cache tokens: input.cacheReadInputTokenCount and input.cacheWriteInputTokenCount (absent: 0).
# Aliases end in _tokens: Logs Insights refuses "as output" (MalformedQueryException, live 30 Dec 2026).
TOKEN_QUERY = ("filter ispresent(modelId) | stats sum(input.inputTokenCount) as input_tokens, "
               "sum(output.outputTokenCount) as output_tokens, sum(input.cacheReadInputTokenCount) as cache_read_tokens, "
               "sum(input.cacheWriteInputTokenCount) as cache_write_tokens by modelId")
# AgentCore priced spans (agent cost visibility): aws.cost.total in USD on Runtime, Gateway and Memory spans; the
# resource the span reports on and the resource that called it (a Runtime ARN, or none).
SPAN_COST_QUERY = ("filter ispresent(attributes.aws.cost.total) | stats sum(attributes.aws.cost.total) as usd, "
                   "count(*) as spans by name, resource.attributes.cloud.resource_id as resource, "
                   "attributes.aws.client.cloud.resource_id as caller")
PRICING_REGION = "us-east-1"  # the Price List API endpoint (it serves every Region's prices)
STACK_RESOURCES = {"AWS::Lambda::Function": "functions", "AWS::Logs::LogGroup": "log_groups"}
# Runtime metrics Invocations, Errors and Latency (dimensions Resource, Operation, Name):
# https://docs.aws.amazon.com/bedrock-agentcore/latest/devguide/observability-runtime-metrics.html. Name is the
# endpoint (<runtime name>::DEFAULT), which no stack output names, so SEARCH matches on Resource and Operation.
ACTIVITY_SEARCH = ("SEARCH('{{AWS/Bedrock-AgentCore,Name,Operation,Resource}} MetricName=\"{metric}\" "
                   "Operation=\"InvokeAgentRuntime\" Resource=\"{arn}\"', '{stat}', {period})")
ACTIVITY_METRICS = (("invocations", "Invocations", "Sum"), ("errors", "Errors", "Sum"), ("p50", "Latency", "p50"),
                    ("p90", "Latency", "p90"), ("avg", "Latency", "Average"))
# One AgentCore.Runtime.Invoke span per invocation, keyed by the Runtime id (the span native_traffic.py reads).
SPANS_LOG_GROUP = "aws/spans"
REQUEST_QUERY = ('filter name = "AgentCore.Runtime.Invoke" '
                 '| stats count(*) as requests by `attributes.aws.agent.id` as runtime_id')
# Guardrail denials per policy: the Policy DenyDecisions metric (observability-policy-metrics.html), labelled by its
# Policy id, every Gateway (a swap keeps the use case's policy names). A guard_in_* deny on a model route writes no
# AuthorizeAction DENY span (aws/spans read live 30 Dec 2026: none in 48 h while DenyDecisions counted 14), so the
# earlier span query read 0 for them.
GUARD_SEARCH = ("SEARCH('{{AWS/Bedrock-AgentCore,OperationName,Policy,TargetResource}} MetricName=\"DenyDecisions\"', "
                "'Sum', {period})")
# The size check's 413 lines (size_interceptor.handler "request refused: <reason> client=<id>[ field=<field>]").
REFUSAL_QUERY = ('filter @message like "request refused:" '
                 '| parse @message /request refused: (?<reason>[A-Z_]+) client=(?<client>[^ ]+)( field=(?<field>[^ ]+))?/ '
                 '| stats count(*) as refusals by reason, client, field')
QUERY_DEADLINE_SECONDS = 120


class _Insights:
    """One Logs Insights query over one log group in a window: the result rows as dicts, None when it does not
    complete."""

    def __init__(self, *, log_group: str, client=None, region=None, sleep=time.sleep, deadline=QUERY_DEADLINE_SECONDS):
        self._group, self._client, self._region = log_group, client, region
        self._sleep, self._deadline = sleep, deadline

    def rows(self, query_string: str, start: datetime, end: datetime) -> list[dict[str, str]] | None:
        logs = _client("logs", self._client, self._region)
        try:  # endTime is inclusive (seconds): stop one second before the next day starts
            query = logs.start_query(logGroupName=self._group, startTime=int(start.timestamp()),
                                     endTime=int(end.timestamp()) - 1, queryString=query_string, limit=10000)
            waited = 0
            while True:
                answer = logs.get_query_results(queryId=query["queryId"])
                status = answer.get("status")
                if status == "Complete":
                    break
                if status not in ("Scheduled", "Running") or waited >= self._deadline:
                    LOGGER.warning("query %s on %s ended %s", query["queryId"], self._group, status)
                    return None
                self._sleep(2)
                waited += 2
        except Exception as error:  # the AWS error verbatim; the answer is unknown
            LOGGER.warning("query on %s failed: %s", self._group, error)
            return None
        return [{item["field"]: item["value"] for item in row} for row in answer.get("results") or ()]


class InsightsTokens(_Insights):
    """Sum of input and output tokens by modelId in a window; None when the query does not complete; NO_LOG_DATA
    when the window ends at or before the log group's first record (or the group has none or does not exist), so a
    day before logging was on is Unknown, not 0, and is never queried (Logs Insights refuses a window before the
    group's creation with MalformedQueryException)."""

    _read, _first = False, None

    def first_event(self) -> datetime | None:
        """The earliest firstEventTimestamp over the group's streams, read once per instance (one run); None when
        the group has no record or does not exist. Raises when the read fails."""
        if not self._read:
            logs, first, token = _client("logs", self._client, self._region), None, None
            try:
                while True:
                    page = logs.describe_log_streams(logGroupName=self._group, **({"nextToken": token} if token else {}))
                    stamps = [stream["firstEventTimestamp"] for stream in page.get("logStreams") or ()
                              if stream.get("firstEventTimestamp") is not None]
                    first = min((value for value in (first, *stamps) if value is not None), default=None)
                    token = page.get("nextToken")
                    if not token:
                        break
            except Exception as error:
                if getattr(error, "response", {}).get("Error", {}).get("Code") != "ResourceNotFoundException":
                    raise
            self._read, self._first = True, None if first is None else datetime.fromtimestamp(first / 1000, UTC)
        return self._first

    def __call__(self, start: datetime, end: datetime) -> dict[str, tuple[int, int]] | LogData | None:
        try:
            first = self.first_event()
        except Exception as error:  # cannot tell when logging began: no answer, the day is retried
            LOGGER.warning("first record of %s unreadable: %s", self._group, error)
            return None
        if first is None or end <= first:
            return NO_LOG_DATA
        rows = self.rows(TOKEN_QUERY, start, end)
        if rows is None:
            return None
        return {fields["modelId"]: {kind: int(float(fields.get(f"{kind}_tokens") or 0)) for kind in TOKEN_TYPES} for fields in rows}


class InsightsSpanCosts(_Insights):
    """Priced AgentCore span USD and count by span name, resource and caller in a window (aws/spans); None when the
    query does not complete."""

    def __init__(self, **kwargs):
        super().__init__(log_group=SPANS_LOG_GROUP, **kwargs)

    def __call__(self, start: datetime, end: datetime):
        rows = self.rows(SPAN_COST_QUERY, start, end)
        if rows is None:
            return None
        return [(row.get("name") or "", row.get("resource") or "", row.get("caller") or "",
                 Decimal(row.get("usd") or "0"), int(float(row.get("spans") or 0))) for row in rows]


def _metric_sums(cloudwatch, metrics: list[tuple[str, str, str, str]], start: datetime, end: datetime):
    """Sum over the window of each (key, namespace, metric, dimension=value); a series with no datapoint is 0 (no
    use). Raises when CloudWatch does not answer."""
    sums = {}
    for offset in range(0, len(metrics), 500):  # GetMetricData takes up to 500 queries
        chunk = metrics[offset:offset + 500]
        queries = [{"Id": f"m{index}", "ReturnData": True, "MetricStat": {"Period": 86400, "Stat": "Sum", "Metric": {
            "Namespace": namespace, "MetricName": metric, "Dimensions": [
                {"Name": dimension.split("=", 1)[0], "Value": dimension.split("=", 1)[1]}]}}}
            for index, (_key, namespace, metric, dimension) in enumerate(chunk)]
        answer = cloudwatch.get_metric_data(MetricDataQueries=queries, StartTime=start, EndTime=end)
        values = {item["Id"]: sum(item.get("Values") or (), 0.0) for item in answer.get("MetricDataResults") or ()}
        for index, (key, *_rest) in enumerate(chunk):
            sums[key] = Decimal(str(values.get(f"m{index}", 0.0)))
    return sums


class LambdaUsage:
    """GB-seconds (Duration x the function's configured memory) and requests of the named functions in a window, by
    Price List usage type (``-ARM`` for arm64); None when a read fails."""

    def __init__(self, *, client=None, lambda_client=None, region=None):
        self._client, self._lambda, self._region = client, lambda_client, region
        self._config: dict[str, tuple[int, bool]] = {}

    def _function(self, name: str) -> tuple[int, bool]:
        if name not in self._config:  # one read per function per run
            config = _client("lambda", self._lambda, self._region).get_function_configuration(FunctionName=name)
            self._config[name] = (int(config["MemorySize"]), "arm64" in (config.get("Architectures") or ()))
        return self._config[name]

    def __call__(self, functions, start: datetime, end: datetime) -> dict[str, Decimal] | None:
        try:
            metrics = [(f"{metric}#{name}", "AWS/Lambda", metric, f"FunctionName={name}")
                       for name in functions for metric in ("Duration", "Invocations")]
            sums = _metric_sums(_client("cloudwatch", self._client, self._region), metrics, start, end) if metrics else {}
            usage: dict[str, Decimal] = {}
            for name in functions:
                memory_mb, arm = self._function(name)
                suffix = "-ARM" if arm else ""
                seconds = sums[f"Duration#{name}"] / 1000 * Decimal(memory_mb) / 1024
                usage[f"Lambda-GB-Second{suffix}"] = usage.get(f"Lambda-GB-Second{suffix}", Decimal(0)) + seconds
                usage[f"Request{suffix}"] = usage.get(f"Request{suffix}", Decimal(0)) + sums[f"Invocations#{name}"]
        except Exception as error:
            LOGGER.warning("Lambda usage read failed for %s: %s", functions, error)
            return None
        return usage


class LogIngest:
    """GB ingested (AWS/Logs IncomingBytes) into the named log groups in a window; None when the read fails.
    shortcut: every group is priced at the Standard class ingest row; read the group class when Infrequent Access
    groups are used."""

    def __init__(self, *, client=None, region=None):
        self._client, self._region = client, region

    def __call__(self, log_groups, start: datetime, end: datetime) -> dict[str, Decimal] | None:
        try:
            metrics = [(name, "AWS/Logs", "IncomingBytes", f"LogGroupName={name}") for name in log_groups]
            sums = _metric_sums(_client("cloudwatch", self._client, self._region), metrics, start, end) if metrics else {}
        except Exception as error:
            LOGGER.warning("log ingest read failed for %s: %s", log_groups, error)
            return None
        return {"DataProcessing-Bytes": sum(sums.values(), Decimal(0)) / Decimal(1024 ** 3)}


# A Price List foundation-model usage type: <region>_<token type>_[global_]standard-Units (batch, long context, 30m
# cache and other tiers are not on-demand list prices of a routed call).
MODEL_USAGE = re.compile(r"_(input|output|cache_read|cache_write)_tokens_(global_)?standard-Units$")
TOKEN_UNITS = {"1M tokens": Decimal(1_000_000), "1K tokens": Decimal(1_000)}


def _model_key(name: str) -> str:
    """A model's comparable name: "Claude Opus 5.5" and "global.anthropic.claude-opus-5-5-v1:0" both read
    "claude-opus-5-5". shortcut: the Price List names models, not model IDs; an ID that does not match is Unknown."""
    name = name.rsplit(".", 1)[-1] if name.count(".") and not name[0].isupper() else name
    name = re.sub(r"(-\d{8})?(-v\d+(:\d+)?)?$", "", name)
    return re.sub(r"[^a-z0-9]+", "-", name.lower()).strip("-")


class PriceList:
    """On-demand list prices of this Region from the AWS Price List (``pricing:GetProducts``), read once per service
    per run and kept in memory. A missing row is None (that component is Unknown, never 0)."""

    def __init__(self, *, region: str, client=None):
        self._region, self._client = region, client
        self._units: dict[str, dict[str, Decimal]] = {}
        self._models: dict[tuple[str, str, bool], Decimal] | None = None

    def _products(self, service_code: str):
        pages = _client("pricing", self._client, PRICING_REGION).get_paginator("get_products").paginate(
            ServiceCode=service_code, Filters=[{"Type": "TERM_MATCH", "Field": "regionCode", "Value": self._region}])
        for page in pages:
            for raw in page.get("PriceList") or ():
                product = json.loads(raw)
                for term in (product.get("terms") or {}).get("OnDemand", {}).values():
                    # shortcut: the first tier (beginRange 0) of a tiered price; use the tiers when usage passes them
                    dimension = next((item for item in term["priceDimensions"].values()
                                      if item.get("beginRange", "0") == "0"), None)
                    if dimension is not None:
                        yield product["product"]["attributes"], dimension

    def unit(self, service_code: str, usage_type: str) -> Decimal | None:
        if service_code not in self._units:
            rows = {}
            for attributes, dimension in self._products(service_code):
                usage = attributes.get("usagetype") or ""
                rows.setdefault(usage.split("-", 1)[-1] if "-" in usage else usage,
                                Decimal(dimension["pricePerUnit"]["USD"]))
            self._units[service_code] = rows
        return self._units[service_code].get(usage_type)

    def model(self, model_id: str, token_type: str) -> Decimal | None:
        if self._models is None:
            self._models = {}
            for attributes, dimension in self._products("AmazonBedrockFoundationModels"):
                match = MODEL_USAGE.search(attributes.get("usagetype") or "")
                per = TOKEN_UNITS.get(dimension.get("unit") or "")
                if match and per and attributes.get("model"):
                    key = (_model_key(attributes["model"]), match.group(1), bool(match.group(2)))
                    self._models.setdefault(key, Decimal(dimension["pricePerUnit"]["USD"]) / per)
        return self._models.get((_model_key(model_id), token_type, model_id.startswith("global.")))


class InsightsRequests(_Insights):
    """Invoke span count by Runtime id in a window (aws/spans); None when the query does not complete."""

    def __init__(self, **kwargs):
        super().__init__(log_group=SPANS_LOG_GROUP, **kwargs)

    def __call__(self, start: datetime, end: datetime) -> dict[str, int] | None:
        rows = self.rows(REQUEST_QUERY, start, end)
        if rows is None:
            return None
        return {fields["runtime_id"]: int(float(fields["requests"])) for fields in rows if fields.get("runtime_id")}


class InsightsControls:
    """One day of guardrail denials (the Policy DenyDecisions metric) and size-check refusals (its log group, ``/aws/lambda/
    <function name>`` in size-interceptor.yaml, from the size check's function ARN, which a Gateway swap leaves as it
    is). Each part None when its query does not complete or no size check is named."""

    def __init__(self, *, size_function_arn: str | None, metrics_client=None, **kwargs):
        self._metrics, self._region = metrics_client, kwargs.get("region")
        self._size = _Insights(log_group=f"/aws/lambda/{size_function_arn.rsplit(':', 1)[-1]}", **kwargs) \
            if size_function_arn else None

    def __call__(self, start: datetime, end: datetime):
        guards = self._guards(start, end)
        refusals = self._size.rows(REFUSAL_QUERY, start, end) if self._size else None
        return (guards,
                None if refusals is None else [
                    (row["client"], row.get("field") or "request_bytes", int(float(row["refusals"])))
                    for row in refusals if row.get("client")])


    def _guards(self, start: datetime, end: datetime):
        """(policy id,) and its DenyDecisions sum over the window, one row per policy and Gateway; None when the
        read fails or a result is incomplete (unknown, never 0)."""
        query = {"Id": "deny", "Label": "${PROP('Dim.Policy')}", "ReturnData": True,
                 "Expression": GUARD_SEARCH.format(period=int((end - start).total_seconds()))}
        try:
            cloudwatch, rows, token = _client("cloudwatch", self._metrics, self._region), [], None
            while True:
                answer = cloudwatch.get_metric_data(MetricDataQueries=[query], StartTime=start, EndTime=end,
                                                    **({"NextToken": token} if token else {}))
                for item in answer.get("MetricDataResults") or ():
                    if item.get("StatusCode") != "Complete":
                        return None
                    rows.append(((item.get("Label") or "",), int(sum(item.get("Values") or ()))))
                token = answer.get("NextToken")
                if not token:
                    return rows
        except Exception as error:
            LOGGER.warning("Guardrail DenyDecisions read failed: %s", error)
            return None


class RuntimeActivity:
    """A Runtime's day of Invocations and Errors (Sum) and Latency (p50, p90, Average, ms); each None when CloudWatch
    returns no datapoint or more than one endpoint answers a latency statistic (they cannot be combined)."""

    def __init__(self, *, client=None, region=None):
        self._client, self._region = client, region

    def __call__(self, runtime_arn: str, start: datetime, end: datetime) -> dict[str, Decimal | None]:
        period = int((end - start).total_seconds())
        queries = []
        for key, metric, stat in ACTIVITY_METRICS:
            search = ACTIVITY_SEARCH.format(metric=metric, arn=runtime_arn, stat=stat, period=period)
            if stat == "Sum":  # counts add across endpoints
                queries.append({"Id": key, "Expression": f"SUM({search})", "ReturnData": True})
            else:
                queries.append({"Id": key, "Expression": search, "ReturnData": True})
        try:
            answer = _client("cloudwatch", self._client, self._region).get_metric_data(
                MetricDataQueries=queries, StartTime=start, EndTime=end)
        except Exception as error:
            LOGGER.warning("Runtime activity read failed for %s: %s", runtime_arn, error)
            return {key: None for key, _metric, _stat in ACTIVITY_METRICS}
        found: dict[str, list] = {}
        for item in answer.get("MetricDataResults") or ():
            if item.get("StatusCode") == "Complete":  # a SEARCH answers one result per endpoint, all with its Id
                found.setdefault(item["Id"], []).append(item.get("Values") or [])
        values = {}
        for key, _metric, _stat in ACTIVITY_METRICS:
            series = [row for row in found.get(key, []) if row]
            values[key] = Decimal(str(series[0][0])) if len(series) == 1 and len(series[0]) == 1 else None
        return values


def fallbacks(cfn, config: dict | None) -> tuple[dict, str | None]:
    """The routes stack (its use-case slots and Route<N>UseCase<M>FallbackProfileArn outputs) and the fallback model
    those profiles copy (its FallbackModelId output); ({}, None) when this Console has no routes stack."""
    if config is None:
        return {}, None
    stack = cfn.describe_stacks(StackName=config["stack_name"])["Stacks"][0]
    outputs = {item["OutputKey"]: item["OutputValue"] for item in stack.get("Outputs") or ()}
    return stack, outputs.get("FallbackModelId") or None


def stack_resources(cfn, stack_name: str) -> dict[str, tuple[str, ...]]:
    """The Lambda function names and log group names of one stack (ListStackResources physical IDs); a function's
    default log group /aws/lambda/<name> is counted with them."""
    found: dict[str, list[str]] = {"functions": [], "log_groups": []}
    for page in cfn.get_paginator("list_stack_resources").paginate(StackName=stack_name):
        for item in page.get("StackResourceSummaries") or ():
            kind = STACK_RESOURCES.get(item.get("ResourceType"))
            if kind and item.get("PhysicalResourceId"):
                found[kind].append(item["PhysicalResourceId"])
    found["log_groups"] += [f"/aws/lambda/{name}" for name in found["functions"]]
    return {kind: tuple(dict.fromkeys(names)) for kind, names in found.items()}


def platform_meter(cfn, environ=None) -> tuple[UseCaseMeter | None, list[str]]:
    """The AIGP line: the functions and log groups of the platform stacks (``AIGP_PLATFORM_STACKS``, comma-separated,
    and the routes stack); None when no platform stack is named."""
    environ = os.environ if environ is None else environ
    names = [name.strip() for name in (environ.get("AIGP_PLATFORM_STACKS") or "").split(",") if name.strip()]
    routes = model_routes.config_from_environment(environ)
    names += [routes["stack_name"]] if routes else []
    if not names:
        return None, ["AIGP_PLATFORM_STACKS is not set: no AIGP platform line"]
    functions, log_groups, problems = [], [], []
    for name in dict.fromkeys(names):
        try:
            resources = stack_resources(cfn, name)
        except Exception as error:
            problems.append(f"{PLATFORM_REF}: {name}: {error}")
            continue
        functions += resources["functions"]
        log_groups += resources["log_groups"]
    return UseCaseMeter(use_case_ref=PLATFORM_REF, model_id=None, profile_arn=None, runtime_arn=None,
                        functions=tuple(dict.fromkeys(functions)), log_groups=tuple(dict.fromkeys(log_groups))), problems


def meters(state, *, cloudformation=None, region=None, environ=None) -> tuple[list[UseCaseMeter], list[str]]:
    """The newest approval of each use case, mapped through its stack, and the AIGP line; problems name what could
    not be mapped."""
    cfn = _client("cloudformation", cloudformation, region)
    problems = []
    try:  # the use case's own fallback profile (model-routes.yaml Route<N>UseCase<M>FallbackProfileArn)
        routes_stack, fallback_model = fallbacks(cfn, model_routes.config_from_environment(environ))
    except Exception as error:  # unreadable: its fallback tokens would be missed, so say so
        routes_stack, fallback_model = {}, None
        problems.append(f"routes stack unreadable, fallback tokens not measured: {error}")
    route_outputs = {item["OutputKey"]: item["OutputValue"] for item in (routes_stack or {}).get("Outputs") or ()}
    newest = {}
    for approval in state.native_approvals.values():
        ref = approval.use_case_ref
        if ref.startswith("use-case:") and approval.version > getattr(newest.get(ref), "version", 0):
            newest[ref] = approval
    found = []
    for ref, approval in sorted(newest.items()):
        candidate = state.native_candidates.get(approval.settings_artifact_digest)
        route = candidate.settings_artifact.model_route if candidate else None
        if route is None:
            problems.append(f"{ref}: the approved candidate names no model route")
            continue
        try:
            stack = cfn.describe_stacks(StackName=approval.stack_artifact.stack_name)["Stacks"][0]
        except Exception as error:  # a deleted stack included: nothing to measure, reported
            problems.append(f"{ref}: {approval.stack_artifact.stack_name}: {error}")
            continue
        parameters = {item["ParameterKey"]: item.get("ParameterValue") for item in stack.get("Parameters") or ()}
        outputs = {item["OutputKey"]: item["OutputValue"] for item in stack.get("Outputs") or ()}
        try:
            resources = stack_resources(cfn, approval.stack_artifact.stack_name)
        except Exception as error:  # its Lambda and log cost would be missed, so say so
            resources = {"functions": (), "log_groups": ()}
            problems.append(f"{ref}: {approval.stack_artifact.stack_name} resources unreadable: {error}")
        record = state.use_cases.get(ref.removeprefix("use-case:"))  # the registry keys on the bare id
        held = model_routes._held(routes_stack, ref) if routes_stack else []
        fallback_arn = next((route_outputs[f"{slot}FallbackProfileArn"] for slot in held
                             if f"{slot}FallbackProfileArn" in route_outputs), None)
        found.append(UseCaseMeter(use_case_ref=ref, model_id=route.model_id,
                                  profile_arn=parameters.get(PROFILE_PARAMETER) or None,
                                  fallback_profile_arn=fallback_arn, fallback_model_id=fallback_model if fallback_arn
                                  else None,
                                  runtime_arn=outputs.get(RUNTIME_OUTPUT) or None,
                                  spoke_ref=record.use_case.spoke_ref if record else None,
                                  application_ref=record.use_case.application_ref if record else None,
                                  gateway_client_id=record.use_case.gateway_client_id if record else None,
                                  functions=resources["functions"], log_groups=resources["log_groups"]))
    platform, platform_problems = platform_meter(cfn, environ)
    return found + ([platform] if platform else []), problems + platform_problems


class DailyRecords:
    """One daily partition (``usage-cost-daily`` or ``activity-daily``) of the Console state table (a boto3 Table
    resource)."""

    def __init__(self, table, partition: str = USAGE_COST_PARTITION):
        self._table, self._partition = table, partition

    def existing(self, use_case_ref: str, days) -> set:
        from boto3.dynamodb.conditions import Key  # lazy: boto3 only on the AWS path

        wanted = {day.isoformat(): day for day in days}
        items, start = [], None
        while True:
            page = self._table.query(
                KeyConditionExpression=Key("pk").eq(self._partition) & Key("sk").begins_with(f"{use_case_ref}#"),
                ProjectionExpression="sk", ConsistentRead=True, **({"ExclusiveStartKey": start} if start else {}))
            items += page.get("Items", [])
            start = page.get("LastEvaluatedKey")
            if not start:
                break
        return {wanted[day] for item in items if (day := str(item["sk"]).rsplit("#", 1)[-1]) in wanted}

    def closed(self, use_case_ref: str, days) -> set:
        """The days among ``days`` whose v2 cost record covers the whole day with nothing Unknown; a v1 record or an
        open (today's) one is not closed, so it is rewritten."""
        from boto3.dynamodb.conditions import Key  # lazy: boto3 only on the AWS path

        wanted, done, start = {day.isoformat(): day for day in days}, set(), None
        while True:
            page = self._table.query(
                KeyConditionExpression=Key("pk").eq(self._partition) & Key("sk").begins_with(f"{use_case_ref}#"),
                ConsistentRead=True, **({"ExclusiveStartKey": start} if start else {}))
            for item in page.get("Items", []):
                document = json.loads(item["document"])
                day = wanted.get(str(item["sk"]).rsplit("#", 1)[-1])
                if day is not None and document.get("schema_version") == USAGE_COST_SCHEMA and not document["unknown"] \
                        and datetime.fromisoformat(document["window_end"]) >= window(day)[1]:
                    done.add(day)
            start = page.get("LastEvaluatedKey")
            if not start:
                break
        return done

    def put(self, record) -> None:
        self._table.put_item(Item={"pk": self._partition, "sk": record.sort_key,
                                   "document": record.model_dump_json()})


def handler(event, context):
    """Schedule entry point; raises when a read failed (the error alarm shows it)."""
    import boto3  # lazy: importing this module makes no AWS client

    from aigp_console_api.providers.aws.state import dynamo_console_state

    table_name, log_group = os.environ.get("AIGP_CONSOLE_STATE_TABLE"), os.environ.get("AIGP_COST_INVOCATION_LOG_GROUP")
    if not table_name or not log_group:
        raise RuntimeError("The cost rollup needs AIGP_CONSOLE_STATE_TABLE and AIGP_COST_INVOCATION_LOG_GROUP")
    region = os.environ.get("AWS_REGION")
    state = dynamo_console_state(table_name=table_name, region_name=region)
    found, problems = meters(state, region=region)
    from aigp_console_api.cost_estimate_routes import estimate_start

    start = estimate_start(state)  # unset: the run fails closed before any write (the error alarm shows it)
    table, now = boto3.resource("dynamodb", region_name=region).Table(table_name), datetime.now(UTC)
    records, activity = DailyRecords(table), DailyRecords(table, ACTIVITY_PARTITION)
    from aigp_console_api.control_sets import (
        HEALTH_DEFAULTS,
        HEALTH_ERROR_RATE_MAX,
        HEALTH_MIN_INVOCATIONS,
        in_effect,
    )
    from aigp_console_api.native_settings import GUARDRAIL_FIELDS, GUARDRAILS_ON

    def guards(use_case_ref):  # the kinds its guard_in_* rules check when guardrails are on (native_settings)
        return tuple(kind for kind, _ in GUARDRAIL_FIELDS.values()) if in_effect(state, use_case_ref).get(
            GUARDRAILS_ON) is True else ()

    report = run(found, spans=InsightsSpanCosts(region=region), tokens=InsightsTokens(log_group=log_group, region=region),
                 lambdas=LambdaUsage(region=region), logs=LogIngest(region=region), guards=guards,
                 closed=records.closed, put=records.put, prices=PriceList(region=region), now=now, start=start)
    found = [meter for meter in found if meter.use_case_ref != PLATFORM_REF]  # activity and health: use cases only
    activity_report = run_activity(found, activity=RuntimeActivity(region=region),
                                   requests=InsightsRequests(region=region), existing=activity.existing,
                                   put=activity.put, now=now, start=start,
                                   controls=InsightsControls(size_function_arn=os.environ.get("AIGP_SIZE_CHECK_FUNCTION_ARN"),
                                                             region=region))
    def thresholds(use_case_ref):
        controls = {**HEALTH_DEFAULTS, **in_effect(state, use_case_ref)}
        return Decimal(str(controls[HEALTH_ERROR_RATE_MAX])), int(controls[HEALTH_MIN_INVOCATIONS])

    # after the cost and activity writes, so a health fault never stops them; it fails the run like any other
    health_report = run_health(found, activity=RuntimeActivity(region=region), thresholds=thresholds,
                               put=lambda reading: state.health.__setitem__(reading.component_ref, reading), now=now)
    for part in (activity_report, health_report):
        report.written += part.written
        report.failed += part.failed
    report.failed[:0] = problems
    LOGGER.info("cost rollup run: %s", json.dumps(report.as_json()))
    if report.failed:
        raise RuntimeError(f"cost rollup incomplete: {json.dumps(report.as_json())}")
    return report.as_json()


__all__ = ["DailyRecords", "InsightsControls", "InsightsRequests", "InsightsSpanCosts", "InsightsTokens", "LambdaUsage",
           "LogIngest", "PriceList", "RuntimeActivity", "handler", "meters", "platform_meter", "stack_resources"]
