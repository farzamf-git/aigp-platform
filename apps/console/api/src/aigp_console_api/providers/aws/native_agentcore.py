"""AgentCore, CloudFormation and CloudWatch reads and policy writes for native Execute and Check it's live.

boto3 is imported lazily (``live_reads._client``) and every client is injectable, so importing this module makes no AWS
client. Field names follow the botocore ``bedrock-agentcore-control`` model (GetGateway, ListPolicies, GetPolicy,
ListGatewayRateLimits, ListGatewayTargets, GetAgentRuntimeEndpoint). Any fault raises ``LiveReadUnavailable`` with
the AWS error verbatim; the callers turn it into UNKNOWN.
"""
from __future__ import annotations

import json
import re
from collections.abc import Callable
from datetime import datetime

from aigp_console_api import gateway_binding
from aigp_console_api.native_contracts import RateLimitEntry, statement_of
from aigp_console_api.providers.aws.live_reads import LiveReadUnavailable
from aigp_console_api.providers.aws.live_reads import _client as aws_client

METRIC_NAMESPACE = "AWS/Bedrock-AgentCore"
INVOKE_SPAN = "AgentCore.Runtime.Invoke"  # the Runtime's span per InvokeAgentRuntime call (aws.agent.id: runtime id)
_PERIODS = {"SECOND": 1, "MINUTE": 60, "HOUR": 3600, "DAY": 86400}
_ISO = re.compile(r"PT(?:(\d+)H)?(?:(\d+)M)?(?:(\d+)S)?")


def period_seconds(value: str) -> int:
    """A rate-limit period as seconds. [verify] the live format in W5 (botocore types it only as a string)."""
    text = str(value).strip().upper()
    if text.isdigit():
        return int(text)
    if text in _PERIODS:
        return _PERIODS[text]
    match = _ISO.fullmatch(text)
    if match and any(match.groups()):
        hours, minutes, seconds = (int(item or 0) for item in match.groups())
        return hours * 3600 + minutes * 60 + seconds
    raise LiveReadUnavailable(f"unknown rate-limit period {value!r}")


def rate_limit_entries(item: dict) -> list[dict]:
    """One GatewayRateLimit's entries as ``RateLimitEntry`` JSON (values in ``dimensionKeys`` order)."""
    keys, found = item.get("dimensionKeys") or [], []
    for entry in item.get("entries") or ():
        values = tuple((entry.get("dimensions") or {}).get(key, "*") for key in keys)
        for metric in ("requests", "tokens", "connections"):
            for limit in entry.get(metric) or ():
                found.append(RateLimitEntry(values=values, metric=metric, limit=int(limit["rate"]),
                                            period_seconds=period_seconds(limit["period"])).model_dump(mode="json"))
    return found


class AgentCoreReads:
    """``native_live_check.NativeReads`` and ``native_execute.PolicyClient`` on one Gateway and policy engine."""

    gateway_id = gateway_binding.LiveId("AIGP_HUB_GATEWAY_ID")
    policy_engine_id = gateway_binding.LiveId("AIGP_POLICY_ENGINE")

    def __init__(self, *, gateway_id: str, policy_engine_id: str, region: str | None = None,
                 client_factory: Callable[[str], object] | None = None) -> None:
        self.gateway_id, self.policy_engine_id = gateway_id, policy_engine_id
        self._region, self._factory, self._clients = region, client_factory, {}

    def _client(self, service: str):
        if service not in self._clients:
            self._clients[service] = aws_client(service, self._factory(service) if self._factory else None,
                                                self._region)
        return self._clients[service]

    def _call(self, service: str, operation: str, **arguments):
        try:
            return getattr(self._client(service), operation)(**arguments)
        except Exception as error:
            raise LiveReadUnavailable(f"{service} {operation}: {error}") from error

    def _pages(self, operation: str, key: str, **arguments) -> list:
        items, token = [], None
        while True:
            page = self._call("bedrock-agentcore-control", operation, **arguments,
                              **({"nextToken": token} if token else {}))
            items.extend(page.get(key) or ())
            token = page.get("nextToken")
            if not token:
                return items

    # --- PolicyClient (native_execute): raw boto3 calls, AWS errors unchanged ---------------------------------------
    def create_policy(self, **kwargs):
        return self._client("bedrock-agentcore-control").create_policy(**kwargs)

    def get_policy(self, **kwargs):
        return self._client("bedrock-agentcore-control").get_policy(**kwargs)

    def delete_policy(self, **kwargs):
        return self._client("bedrock-agentcore-control").delete_policy(**kwargs)

    def list_policies(self, **kwargs):
        return self._client("bedrock-agentcore-control").list_policies(**kwargs)

    # --- NativeReads (native_live_check) -----------------------------------------------------------------------------
    def stack(self, stack_name: str) -> dict:
        stacks = self._call("cloudformation", "describe_stacks", StackName=stack_name).get("Stacks") or []
        if not stacks:
            raise LiveReadUnavailable(f"cloudformation DescribeStacks: no stack {stack_name}")
        return stacks[0]

    def gateway(self) -> dict:
        return self._call("bedrock-agentcore-control", "get_gateway", gatewayIdentifier=self.gateway_id)

    def policies(self) -> dict[str, dict]:
        """name -> status, enforcementMode and Cedar text; GetPolicy when ListPolicies carries no definition."""
        def entry(item: dict) -> dict:
            if not statement_of(item) and item.get("policyId"):
                item = self._call("bedrock-agentcore-control", "get_policy", policyEngineId=self.policy_engine_id,
                                  policyId=item["policyId"])
            return {"status": item.get("status"), "enforcementMode": item.get("enforcementMode"),
                    "statement": statement_of(item) or None}
        return {item["name"]: entry(item)
                for item in self._pages("list_policies", "policies", policyEngineId=self.policy_engine_id)}

    def rate_limits(self) -> dict[str, dict]:
        return {item["rateLimitId"]: {"dimension_keys": list(item.get("dimensionKeys") or ()),
                                      "entries": rate_limit_entries(item)}
                for item in self._pages("list_gateway_rate_limits", "rateLimits", gatewayIdentifier=self.gateway_id)}

    def targets(self) -> dict[str, dict]:
        return {item["name"]: {"status": item.get("status"), "statusReasons": item.get("statusReasons") or ()}
                for item in self._pages("list_gateway_targets", "items", gatewayIdentifier=self.gateway_id)}

    def runtime_live_version(self, runtime_id: str) -> str:
        endpoint = self._call("bedrock-agentcore-control", "get_agent_runtime_endpoint", agentRuntimeId=runtime_id,
                              endpointName="DEFAULT")
        if endpoint.get("liveVersion") is None:
            raise LiveReadUnavailable(f"GetAgentRuntimeEndpoint {runtime_id} DEFAULT has no liveVersion")
        return str(endpoint["liveVersion"])

    # --- Policy-violation metrics (automatic pause, Execute metrics) -------------------------------------------------
    def telemetry(self, stack_name: str, runtime_id: str, since: datetime, pages: int = 20) -> tuple[int, int]:
        """(application log events, spans) of the Runtime since ``since``: the stack's log groups and aws/spans,
        at most ``pages`` FilterLogEvents pages each (an empty page with a token is not proof of nothing)."""
        start = int(since.timestamp() * 1000)

        def found(**arguments) -> int:
            token = None
            for _page in range(pages):
                page = self._call("logs", "filter_log_events", startTime=start, limit=1, **arguments,
                                  **({"nextToken": token} if token else {}))
                if page.get("events"):
                    return 1
                token = page.get("nextToken")
                if not token:
                    return 0
            return 0
        resources = self._call("cloudformation", "list_stack_resources", StackName=stack_name)
        groups = [item["PhysicalResourceId"] for item in resources.get("StackResourceSummaries") or ()
                  if item.get("ResourceType") == "AWS::Logs::LogGroup" and item.get("PhysicalResourceId")]
        logs = sum(found(logGroupName=group) for group in groups)
        return logs, found(logGroupName="aws/spans", filterPattern=f'"{runtime_id}"')

    def runtime_invocations(self, runtime_id: str, start: datetime, end: datetime,
                            pages: int = 20) -> tuple[list[dict], bool]:
        """The Runtime's ``AgentCore.Runtime.Invoke`` spans (one per invocation) in aws/spans between ``start`` and
        ``end``, parsed; True when the ``pages`` FilterLogEvents bound stopped the read (partial coverage)."""
        spans, token = [], None
        for _page in range(pages):
            page = self._call("logs", "filter_log_events", logGroupName="aws/spans",
                              startTime=int(start.timestamp() * 1000), endTime=int(end.timestamp() * 1000),
                              filterPattern=f'"{runtime_id}" "{INVOKE_SPAN}"', **({"nextToken": token} if token else {}))
            for event in page.get("events") or ():
                try:
                    span = json.loads(event["message"])
                except (KeyError, ValueError) as error:
                    raise LiveReadUnavailable(f"aws/spans: unreadable span event: {error}") from error
                if span.get("name") == INVOKE_SPAN and (span.get("attributes") or {}).get("aws.agent.id") == runtime_id:
                    spans.append(span)
            token = page.get("nextToken")
            if not token:
                return spans, False
        return spans, True

    def registry_record(self, stack_name: str) -> dict | None:
        """GetRegistryRecord of the stack's own AWS::AgentRegistry::RegistryRecord (physical ID: the record ARN)."""
        resources = self._call("cloudformation", "list_stack_resources", StackName=stack_name)
        arn = next((item.get("PhysicalResourceId") for item in resources.get("StackResourceSummaries") or ()
                    if item.get("ResourceType") == "AWS::AgentRegistry::RegistryRecord"
                    and item.get("PhysicalResourceId")), None)
        if arn is None:
            return None
        registry, record = arn.split(":registry/", 1)[1].split("/record/", 1)
        return self._call("agent-registry-control", "get_registry_record", registryId=registry, recordId=record)

    def target_metric_sums(self, names: tuple[str, ...], target: str, start: datetime, end: datetime) -> dict[str, int]:
        """``target_metric_sums`` on this reader's CloudWatch client."""
        return target_metric_sums(self._client("cloudwatch"), names, target, start, end)

    def policy_metric_sums(self, start: datetime, end: datetime) -> dict[str, dict[str, int]]:
        """``policy_metric_sums`` on this reader's CloudWatch client, active Gateway and engine."""
        return policy_metric_sums(self._client("cloudwatch"), self.gateway_id, self.policy_engine_id, start, end)

    def gateway_spans(self, start: datetime, end: datetime, pages: int = 50) -> list[dict]:
        """Every span of this Gateway in ``aws/spans`` (CloudWatch Transaction Search) between ``start`` and ``end``.
        More than ``pages`` FilterLogEvents pages raises: an incomplete read is unknown, never a smaller count."""
        spans, token = [], None
        for _page in range(pages):
            page = self._call("logs", "filter_log_events", logGroupName=SPANS_LOG_GROUP,
                              startTime=int(start.timestamp() * 1000), endTime=int(end.timestamp() * 1000),
                              filterPattern=f'"{self.gateway_id}"', **({"nextToken": token} if token else {}))
            for event in page.get("events") or ():
                try:
                    spans.append(json.loads(event["message"]))
                except (KeyError, TypeError, ValueError) as error:
                    raise LiveReadUnavailable(f"aws/spans: an event is not a span: {error}") from error
            token = page.get("nextToken")
            if not token:
                return spans
        raise LiveReadUnavailable(f"aws/spans: more than {pages} pages of Gateway spans; the count would be incomplete")

    def gateway_traced(self, start: datetime, end: datetime, pages: int = 20) -> bool:
        """True when this Gateway wrote at least one span to ``aws/spans`` between ``start`` and ``end`` (tracing is
        on). An empty page with a token is not proof of none: running out of ``pages`` raises (unknown)."""
        token = None
        for _page in range(pages):
            page = self._call("logs", "filter_log_events", logGroupName=SPANS_LOG_GROUP, limit=1,
                              startTime=int(start.timestamp() * 1000), endTime=int(end.timestamp() * 1000),
                              filterPattern=f'"{self.gateway_id}"', **({"nextToken": token} if token else {}))
            if page.get("events"):
                return True
            token = page.get("nextToken")
            if not token:
                return False
        raise LiveReadUnavailable(f"aws/spans: {pages} pages without a Gateway span or an end; tracing is unknown")


# Span attributes of the Gateway (AgentCore spans in aws/spans, read live on 24 Dec 2026). The policy metrics name a
# tool (ToolName <target>___<tool>) but the Gateway metrics carry no client, so a use case's decisions, throttles and
# requests per minute are counted from these spans: each Gateway request is one SERVER span, its AuthorizeAction span
# is a child of it.
SPANS_LOG_GROUP = "aws/spans"
_DECISION = "aws.agentcore.policy.authorization_decision"
_DETERMINING = "aws.agentcore.policy.determining_policies"
_THROTTLE = "aws.agentcore.gateway.throttle.customer.decision"
_POLICY_MODE = "aws.agentcore.gateway.policy.mode"
_EVALUATED = "aws.agentcore.gateway.throttle.customer.evaluated"  # "<rateLimitId>:<metric>:<resolved>|<matched entry>"


def _of_target(span: dict, target: str) -> bool:
    """A Gateway request span (SERVER) to ``target``: HTTP ``url.path /<target>/...`` or MCP ``tool.name <target>___*``."""
    attributes = span.get("attributes") or {}
    return span.get("kind") == "SERVER" and (str(attributes.get("url.path", "")).startswith(f"/{target}/")
                                             or str(attributes.get("tool.name", "")).startswith(f"{target}___"))


def span_decisions(spans: list[dict], target: str) -> dict[str, int] | None:
    """AllowDecisions, DenyDecisions, NoDeterminingPolicies and Throttles of the use case behind ``target``: one outcome
    per trace that holds a request to ``target``, over every Gateway request of that trace (the agent's call to its
    model route is a second request in the same trace). Denied: any request DENY, or a 403 the policy engine refused
    with no AuthorizeAction span (an evaluation error, live 28 Dec 2026). Allowed: every request ALLOW. A request with
    no decision (the request interceptor refused it, or it was throttled) is neither. None when the Gateway wrote no
    span at all in the window (no traffic and tracing off look the same: unknown, never 0)."""
    if not spans:
        return None
    traces = {_trace(span) for span in spans if _of_target(span, target)}
    requests = {span.get("spanId"): span for span in spans if span.get("kind") == "SERVER" and _trace(span) in traces}
    decided: dict[str, list[dict]] = {}
    for span in spans:
        attributes = span.get("attributes") or {}
        if span.get("parentSpanId") in requests and _DECISION in attributes:
            decided.setdefault(span["parentSpanId"], []).append(attributes)
    counts = {"AllowDecisions": 0, "DenyDecisions": 0, "NoDeterminingPolicies": 0, "Throttles": 0}
    outcomes: dict[str, set[str]] = {}
    for span_id, request in requests.items():
        attributes = request.get("attributes") or {}
        throttled = attributes.get(_THROTTLE) == "throttled"
        counts["Throttles"] += throttled
        decisions = decided.get(span_id, [])
        counts["NoDeterminingPolicies"] += sum(d[_DECISION] == "DENY" and not d.get(_DETERMINING) for d in decisions)
        kinds = {d[_DECISION] for d in decisions}
        if not kinds and not throttled and attributes.get("http.response.status_code") == 403 \
                and attributes.get(_POLICY_MODE) == "ENFORCE":
            kinds = {"DENY"}
        outcomes.setdefault(_trace(request), set()).update(kinds or {"NONE"})
    for kinds in outcomes.values():
        counts["DenyDecisions"] += "DENY" in kinds
        counts["AllowDecisions"] += kinds == {"ALLOW"}
    return counts


def _trace(span: dict) -> str | None:
    """The trace of a span; a span without a trace ID is its own trace."""
    return span.get("traceId") or span.get("spanId")


def client_peak_requests_per_minute(spans: list[dict], client_id: str) -> int | None:
    """The busiest minute of Gateway requests counted against ``client_id``'s request buckets (throttled ones too: the
    Gateway counts them). None when the Gateway wrote no span in the window (unknown, never 0)."""
    if not spans:
        return None
    minutes: dict[int, int] = {}
    for span in spans:
        evaluated = (span.get("attributes") or {}).get(_EVALUATED) or ()
        if span.get("kind") == "SERVER" and any(
                len(parts := str(item).split(":", 2)) == 3 and parts[1] == "requests"
                and parts[2].split("|", 1)[0] == client_id for item in evaluated):
            minute = int(span.get("startTimeUnixNano", 0)) // 60_000_000_000
            minutes[minute] = minutes.get(minute, 0) + 1
    return max(minutes.values(), default=0)


def target_metric_sums(client, names: tuple[str, ...], target: str, start: datetime, end: datetime) -> dict[str, int]:
    """Sums of ``AWS/Bedrock-AgentCore`` metrics over every series with a dimension value ``<target>___*`` (the Cedar
    action and tool name of the use case's Gateway target). No series at all raises too: a missing series cannot tell
    "no decision" from "the dimension does not name this target" (live W5c: the panel showed 0 beside real traffic),
    so it is unknown, never 0; an incomplete or failed read raises (unknown)."""
    sums = dict.fromkeys(names, 0.0)
    try:
        series = []
        for name in names:
            token = None
            while True:
                page = client.list_metrics(Namespace=METRIC_NAMESPACE, MetricName=name,
                                           **({"NextToken": token} if token else {}))
                series += [item for item in page.get("Metrics") or () if any(
                    str(dim.get("Value", "")).startswith(f"{target}___") for dim in item.get("Dimensions") or ())]
                token = page.get("NextToken")
                if not token:
                    break
        if not series:
            raise LiveReadUnavailable(f"{METRIC_NAMESPACE} has no {'/'.join(names)} series naming {target}___*: "
                                      "unknown, never 0")
        for index in range(0, len(series), 500):  # GetMetricData takes 500 queries a call
            chunk = series[index:index + 500]
            queries = [{"Id": f"m{number}", "ReturnData": True, "MetricStat": {"Metric": metric, "Period": 300,
                                                                              "Stat": "Sum"}}
                       for number, metric in enumerate(chunk)]
            token = None
            while True:
                response = client.get_metric_data(MetricDataQueries=queries, StartTime=start, EndTime=end,
                                                  **({"NextToken": token} if token else {}))
                for result in response.get("MetricDataResults") or ():
                    if result.get("StatusCode") != "Complete":
                        raise LiveReadUnavailable(f"CloudWatch {result.get('Id')}: {result.get('StatusCode')} "
                                                  f"{result.get('Messages')}")
                    sums[chunk[int(result["Id"][1:])]["MetricName"]] += sum(result.get("Values") or ())
                token = response.get("NextToken")
                if not token:
                    break
    except LiveReadUnavailable:
        raise
    except Exception as error:
        raise LiveReadUnavailable(f"cloudwatch: {error}") from error
    return {name: int(value) for name, value in sums.items()}


# Per-policy metrics (list-metrics read live 29 Dec 2026): Policy is the policy id (<name>-<suffix>), TargetResource the
# Gateway id. MismatchErrors also splits by PolicyEnforcementMode; ACTIVE is the enforced copy of PolicyMismatch.
_POLICY_SEARCHES = {
    "DenyDecisions": "{AWS/Bedrock-AgentCore,OperationName,Policy,PolicyEngine,TargetResource}",
    "PolicyMismatch": "{AWS/Bedrock-AgentCore,OperationName,Policy,PolicyEngine,TargetResource}",
    "MismatchErrors": '{AWS/Bedrock-AgentCore,OperationName,Policy,PolicyEnforcementMode,PolicyEngine,TargetResource} '
                      'PolicyEnforcementMode="ACTIVE"',
}


def policy_metric_sums(client, gateway_id: str, engine_id: str, start: datetime,
                       end: datetime) -> dict[str, dict[str, int]]:
    """metric -> policy id -> Sum of DenyDecisions, PolicyMismatch and MismatchErrors on ``gateway_id`` and
    ``engine_id``, in one GetMetricData call (one SEARCH per metric, labelled by the Policy dimension). An incomplete
    or failed read raises (unknown)."""
    sums: dict[str, dict[str, int]] = {name: {} for name in _POLICY_SEARCHES}
    queries = [{"Id": f"q{number}", "Label": "${PROP('Dim.Policy')}", "ReturnData": True,
                "Expression": f"SEARCH('{schema} MetricName=\"{name}\" TargetResource=\"{gateway_id}\" "
                              f"PolicyEngine=\"{engine_id}\"', 'Sum', 3600)"}
               for number, (name, schema) in enumerate(_POLICY_SEARCHES.items())]
    names = list(_POLICY_SEARCHES)
    try:
        token = None
        while True:
            response = client.get_metric_data(MetricDataQueries=queries, StartTime=start, EndTime=end,
                                              **({"NextToken": token} if token else {}))
            for result in response.get("MetricDataResults") or ():
                if result.get("StatusCode") != "Complete":
                    raise LiveReadUnavailable(f"CloudWatch {result.get('Id')}: {result.get('StatusCode')} "
                                              f"{result.get('Messages')}")
                found = sums[names[int(result["Id"][1:])]]
                found[result["Label"]] = found.get(result["Label"], 0) + int(sum(result.get("Values") or ()))
            token = response.get("NextToken")
            if not token:
                return sums
    except LiveReadUnavailable:
        raise
    except Exception as error:
        raise LiveReadUnavailable(f"cloudwatch: {error}") from error


def policy_label(part: str) -> str:
    """A friendly name for a use-case policy (its part ``guard_in_promptattack``, its full id, or the Gateway's
    truncated ``guard_in_prom``); an unknown one stays as it is."""
    if "guard_in_prom" in part:
        return "Prompt attack guardrail"
    if "guard_in_cont" in part:
        return "Content filter guardrail"
    if "max_tokens" in part:
        return "max_tokens cap"
    if re.search(r"(^|_)models(_|-|$)", part):
        return "Model permit"
    return part


def policy_block_rows(sums: dict[str, dict[str, int]], use_case_ref: str,
                      forbids: dict[str, str] | None = None) -> list[dict]:
    """Rows of the use case's policies (``native_settings.policy_name`` prefix), merged by friendly name: blocked
    (DenyDecisions, every policy, 0 included) and could not be evaluated (the larger of PolicyMismatch and
    MismatchErrors, only when above 0). ``forbids`` (native_execute.forbid_labels: name -> label) adds the use case's
    Execute forbids, whose hashed names carry no use-case prefix, as kind "tool" rows of their DenyDecisions.
    shortcut: a name over 48 characters is digested by policy_name, so its part reads raw; map the digest if such a
    use case appears."""
    from aigp_console_api.native_settings import policy_name  # lazy: the renderer's names

    prefix = policy_name("use-case", use_case_ref.removeprefix("use-case:"), "")
    forbids = forbids or {}
    blocked: dict[str, int] = {}
    errors: dict[str, int] = {}
    tools: dict[str, int] = {}
    for policy in {*sums["DenyDecisions"], *sums["PolicyMismatch"], *sums["MismatchErrors"]}:
        if (forbid := forbids.get(policy.rsplit("-", 1)[0])) is not None:
            tools[forbid] = tools.get(forbid, 0) + sums["DenyDecisions"].get(policy, 0)
            continue
        if not policy.startswith(prefix):
            continue
        label = policy_label(policy.rsplit("-", 1)[0].removeprefix(prefix))
        if policy in sums["DenyDecisions"]:
            blocked[label] = blocked.get(label, 0) + sums["DenyDecisions"][policy]
        errors[label] = errors.get(label, 0) + max(sums["PolicyMismatch"].get(policy, 0),
                                                   sums["MismatchErrors"].get(policy, 0))
    return [{"label": label, "kind": "blocked", "count": count}
            for label, count in sorted(blocked.items())] + [
        {"label": label, "kind": "tool", "count": count} for label, count in sorted(tools.items())] + [
        {"label": f"{label}: could not be evaluated", "kind": "not_evaluated", "count": count}
        for label, count in sorted(errors.items()) if count]


def agentcore_reads_from_environment(environ) -> AgentCoreReads | None:
    """None unless the environment names the Gateway and its policy engine (settings_extension.engine_and_gateway:
    the active Gateway record, locally AIGP_POLICY_ENGINE and AIGP_HUB_GATEWAY_ID)."""
    from aigp_console_api.settings_extension import engine_and_gateway

    ids = engine_and_gateway(environ)
    if ids is None:
        return None
    reads = AgentCoreReads(gateway_id=ids[1], policy_engine_id=ids[0], region=environ.get("AWS_REGION"))
    reads._binding_environ = environ  # follow the active record after a swap
    return reads


__all__ = ["METRIC_NAMESPACE", "SPANS_LOG_GROUP", "AgentCoreReads", "agentcore_reads_from_environment",
           "client_peak_requests_per_minute", "period_seconds", "policy_block_rows", "policy_label",
           "policy_metric_sums", "rate_limit_entries", "span_decisions",
           "target_metric_sums"]
