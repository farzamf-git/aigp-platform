"""DR16 conversation view: a two-step CloudWatch Logs Insights query by ``session.id``.

Step 1 finds the session's trace IDs in ``aws/spans``; step 2 reads every event on those traces from the configured
log group prefixes (spans, Runtime logs, interceptor join lines, vended and tool logs) in time order, plus the
model invocation lines whose requestMetadata names the session. The platform view (:meth:`platform`) runs the same two
steps across use cases over a time window, one page of traces, allowlisted fields. Read only:
``logs:StartQuery`` and ``logs:GetQueryResults`` (documented-call-paths.yaml observer.conversation-query).
"""

from __future__ import annotations

import json
import os
import re
import time
from collections.abc import Callable
from datetime import datetime
from decimal import Decimal, InvalidOperation

import boto3

from aigp.shared.aws import RetryMode, sdk_config
from aigp_console_api.observability_contracts import (
    ConversationHop,
    ConversationView,
    PlatformLogEvent,
    PlatformLogPage,
)

SPANS_LOG_GROUP = "aws/spans"
SESSION_ID = re.compile(r"^[A-Za-z0-9-]{1,128}$")  # the policy session format (shared_gateway.py)
TRACE_ID = re.compile(r"^[A-Za-z0-9-]{1,64}$")
PREFIX = re.compile(r"^[A-Za-z0-9_./#-]{1,512}$")
QUERY_PREFIXES = 5  # SOURCE logGroups(namePrefix: [...]) takes at most 5 prefixes per query
MAX_PREFIXES = 10  # step 2 runs one query per QUERY_PREFIXES and merges them in time order
# The owner decision (15 Nov): every log group AIGP names lives under this prefix (/aigp/platform/..., /aigp/use-case/
# <prefix>/...); only AWS-fixed paths (/aws/lambda/, /aws/vendedlogs/, aws/spans) sit elsewhere.
AIGP_LOG_PREFIX = "/aigp/"
MAX_TRACES = 50
JOIN_EVENT = "aigp.call"  # the interceptor's one join line per request
RESPONSE_EVENT = "aigp.call.response"  # its response-side join line (shared_gateway._log_response)
# T-obs-3: Bedrock model invocation logs carry the caller's requestMetadata, flattened by Logs Insights; the agent sets
# aigp_session (target-observability.yaml inference carrier), so model hops join by session, not by trace.
INVOCATION_SESSION = "requestMetadata.aigp_session"
# T-obs-6: the session's own log lines (the Lambda tool's, the try-agent answer) join by session.id too: the Lambda
# tool logs the _eaip trace as the full traceparent, which no trace ID filter matches.
SESSION_FIELD = "session.id"
SOURCES = (("aws/spans", "span"), ("/aws/bedrock-agentcore/runtimes/", "runtime"), ("/aws/lambda/", "interceptor"),
           ("/aigp/platform/bedrock/", "invocation"), ("/aws/vendedlogs/bedrock-agentcore/", "vended"),
           (AIGP_LOG_PREFIX + "use-case/", "tool"))
# The Runtime's vended application log group /aigp/<env>/<use case>/runtime: its body holds the request payload.
RUNTIME_APP_LOG = re.compile(r"^/aigp/[^/]+/[^/]+/runtime$")
XRAY_TRACE = re.compile(r"^1-[0-9a-f]{8}-[0-9a-f]{24}$")
TERMINAL = {"Complete", "Failed", "Cancelled", "Timeout", "Unknown"}
USE_CASE_ID = re.compile(r"^[A-Za-z0-9_.-]{1,128}$")
MAX_PLATFORM_TRACES = 1000  # step 1's bound; a page is a slice of this newest-first list
# "Blocked only": the agent's denied model calls (model_call_denied) and the Gateway's Cedar DENY. guard_error is a
# fault, not a block, so it stays out.
BLOCKED_OUTCOMES = frozenset({"blocked", "default_deny", "refused"})
DECISION = "aws.agentcore.policy.authorization_decision"  # Gateway span attribute (read live 30 Dec 2026)
# A guardrail-condition block (request interceptor) has no Cedar DENY span: the Gateway's InvokeHttp span answers 403
# (trace 6b34803e..., live 30 Dec 2026); the agent's model_call_denied line then carries the outcome and policy.
REFUSED = ("strcontains(name, 'AgentCore.Gateway.InvokeHttp') * "
           "strcontains(concat('', `attributes.http.response.status_code`), '403')")
INBOUND_AUTH = "AgentCore.Gateway.InboundAuth"  # its CUSTOM_JWT span carries the token's claims as jwt.<claim>


class ConversationQueryError(RuntimeError):
    """A Logs Insights query did not complete; the view is unknown, never partial."""


def _quoted(values) -> str:
    return ", ".join(f"'{value}'" for value in values)


def _source(log_group: str) -> str:
    name = log_group.split(":", 1)[-1]  # @log is "<account>:<log group>"
    return next((kind for prefix, kind in SOURCES if name.startswith(prefix)),
                "runtime" if RUNTIME_APP_LOG.match(name) else "other")


def _cost(event: dict) -> Decimal | None:
    """The join line's amounts: every numeric ``*_usd`` field summed (shortcut: the names are the interceptor's, read
    by suffix until its join-line contract is pinned; upgrade to the named fields then)."""
    if event.get("event") == RESPONSE_EVENT:  # #490: the settled amount of the request
        try:
            amount = event.get("settled_amount")
            return Decimal(amount) if isinstance(amount, str) else None
        except InvalidOperation:
            return None
    if event.get("event") != JOIN_EVENT:
        return None
    try:
        amounts = [Decimal(str(value)) for key, value in event.items() if key.endswith("_usd")
                   and isinstance(value, (int, float, str)) and not isinstance(value, bool)]
    except InvalidOperation:
        return None
    return sum(amounts, Decimal(0)) if amounts else None


class LogsInsightsConversations:
    """Conversation and platform log reads over CloudWatch Logs Insights."""
    def __init__(self, *, prefixes: tuple[str, ...], client=None, region_name: str | None = None,
                 poll_seconds: float = 1.0, max_polls: int = 60, sleep: Callable[[float], None] = time.sleep) -> None:
        if not 1 <= len(prefixes) <= MAX_PREFIXES or not all(PREFIX.match(item) for item in prefixes):
            raise ValueError(f"1 to {MAX_PREFIXES} log group prefixes, each {PREFIX.pattern}")
        self._prefixes, self._poll, self._polls, self._sleep = prefixes, poll_seconds, max_polls, sleep
        self._client = client or boto3.Session(region_name=region_name).client(
            "logs", config=sdk_config(connect_timeout=3, read_timeout=10, mode=RetryMode.STANDARD, total_max_attempts=3))

    def _rows(self, query: str, start: datetime, end: datetime) -> list[dict[str, str]]:
        query_id = self._client.start_query(startTime=int(start.timestamp()), endTime=int(end.timestamp()),
                                            queryString=query, limit=10000)["queryId"]
        for _ in range(self._polls):
            result = self._client.get_query_results(queryId=query_id)
            if result["status"] in TERMINAL:
                if result["status"] != "Complete":
                    raise ConversationQueryError(f"Logs Insights query {query_id} ended {result['status']}")
                return [{cell["field"]: cell["value"] for cell in row} for row in result.get("results", ())]
            self._sleep(self._poll)
        raise ConversationQueryError(f"Logs Insights query {query_id} did not complete in {self._polls} polls")

    def _trace_events(self, traces, extra: str, start: datetime, end: datetime) -> list[tuple[dict, dict]]:
        """Step 2 for both views: every event on ``traces`` (plus ``extra`` filter terms) under the prefixes, in time
        order, as (row, parsed message)."""
        rows = sorted((row for index in range(0, len(self._prefixes), QUERY_PREFIXES) for row in self._rows(
            f"SOURCE logGroups(namePrefix: [{_quoted(self._prefixes[index:index + QUERY_PREFIXES])}]) "
            f"| filter traceId in [{_quoted(traces)}] or trace_id in [{_quoted([*traces, *map(_xray, traces)])}]{extra} "
            "| fields @timestamp, @log, @message | sort @timestamp asc", start, end)),
            key=lambda row: row.get("@timestamp", ""))
        parsed = []
        for row in rows:
            event = _message_event(row.get("@message", ""))
            parsed.append((row, event if isinstance(event, dict) else {"message": event}))
        return parsed

    def platform(self, start: datetime, end: datetime, *, use_case: str | None, offset: int,
                 limit: int, blocked_only: bool = False, with_caller: bool = False) -> PlatformLogPage:
        """Platform-wide events across use cases: step 1 lists the window's traces in ``aws/spans`` newest first
        (optionally one use case's), step 2 reads one page of those traces' events. Allowlisted fields only.
        ``blocked_only``: only traces with a Gateway DENY span or a 403 InvokeHttp span (a guardrail block), and only
        their blocked events. ``with_caller``: a
        blocked event carries the trace's caller (the Gateway InboundAuth span's jwt.username, else jwt.sub)."""
        if use_case is not None and not USE_CASE_ID.match(use_case):
            raise ValueError("use_case must match " + USE_CASE_ID.pattern)
        # shortcut: the use case is matched on the span's service name or aigp.use_case attribute; upgrade to the
        # register's runtime ARN when they differ. The Runtime's service name spells "-" as "_" (simple_rag_demo.DEFAULT
        # for simple-rag, read live 30 Dec 2026), so either matches.
        service = re.escape(use_case).replace("\\-", "[-_]") if use_case else ""
        if blocked_only:  # per-trace sums, as a trace's DENY span and its use-case spans are different rows
            named = (f", `resource.attributes.service.name` like /^{service}/ as named, "
                     f"`attributes.aigp.use_case` = '{use_case}' as tagged" if use_case else "")
            traces = [row["traceId"] for row in self._rows(
                f"SOURCE logGroups(namePrefix: ['{SPANS_LOG_GROUP}']) | fields strcontains(`attributes.{DECISION}`, "
                f"'DENY') as denied, {REFUSED} as refused{named} | stats max(@timestamp) as last, sum(denied) as "
                f"denies, sum(refused) as refusals{', sum(named) as names, sum(tagged) as tags' if use_case else ''} "
                f"by traceId | filter (denies > 0 or refusals > 0){' and (names > 0 or tags > 0)' if use_case else ''} "
                f"| sort last desc | limit {MAX_PLATFORM_TRACES}", start, end) if TRACE_ID.match(row.get("traceId", ""))]
        else:
            where = (f"| filter `resource.attributes.service.name` like /^{service}/ "
                     f"or `attributes.aigp.use_case` = '{use_case}' " if use_case else "")
            traces = [row["traceId"] for row in self._rows(
                f"SOURCE logGroups(namePrefix: ['{SPANS_LOG_GROUP}']) {where}"
                f"| stats max(@timestamp) as last by traceId | sort last desc | limit {MAX_PLATFORM_TRACES}", start, end)
                if TRACE_ID.match(row.get("traceId", ""))]
        page = traces[offset:offset + limit]
        events = [(row, event, _platform_event(row, event)) for row, event in
                  (self._trace_events(page, "", start, end) if page else [])]
        callers = {_otel(event.get("traceId")): _caller(event) for _row, event, _ in events
                   if event.get("name") == INBOUND_AUTH} if with_caller else {}
        if blocked_only:
            events = [item for item in events if item[2].outcome in BLOCKED_OUTCOMES]
        return PlatformLogPage(
            start=start, end=end, use_case=use_case, trace_ids=tuple(page),
            events=tuple(item.model_copy(update={"caller": callers.get(item.trace_id) or "Unknown"})
                         if with_caller and item.outcome in BLOCKED_OUTCOMES else item for _row, _event, item in events),
            next_cursor=str(offset + limit) if offset + limit < len(traces) else None,
            truncated=len(traces) >= MAX_PLATFORM_TRACES)

    def conversation(self, session_id: str, start: datetime, end: datetime) -> ConversationView:
        """Return one AgentCore session's traces and events in a time window."""
        if not SESSION_ID.match(session_id):
            raise ValueError("session_id must match " + SESSION_ID.pattern)
        traces = sorted({row["traceId"] for row in self._rows(
            f"SOURCE logGroups(namePrefix: ['{SPANS_LOG_GROUP}']) | filter `attributes.session.id` = '{session_id}' "
            "| stats count(*) by traceId", start, end) if TRACE_ID.match(row.get("traceId", ""))})[:MAX_TRACES]
        if not traces:
            return ConversationView(session_id=session_id, trace_ids=(), hops=())
        hops = []
        for row, event in self._trace_events(
                traces, f" or `{INVOCATION_SESSION}` = '{session_id}' or `{SESSION_FIELD}` = '{session_id}'", start, end):
            hops.append(ConversationHop(
                timestamp=_utc(row.get("@timestamp", "")), source=_source(row.get("@log", "")),
                log_group=row.get("@log", "").split(":", 1)[-1], trace_id=event.get("traceId") or event.get("trace_id"),
                name=event.get("name") or event.get("event"), cost_usd=_cost(event), event=event))
        costs = [hop.cost_usd for hop in hops if hop.cost_usd is not None]
        return ConversationView(session_id=session_id, trace_ids=tuple(traces), hops=tuple(hops),
                                cost_usd=sum(costs, Decimal(0)) if costs else None)


def _text(value, size: int = 256) -> str | None:
    return value[:size] if isinstance(value, str) and value else None


def _utc(timestamp: str) -> str:
    """Logs Insights ``@timestamp`` ("2026-12-29 01:24:47.670", UTC without a zone) as ISO 8601 UTC with "Z"."""
    return timestamp.replace(" ", "T", 1) + "Z" if timestamp and " " in timestamp else timestamp


def _xray(trace: str) -> str:
    """An OTel trace ID in X-Ray form (1-<8 hex>-<24 hex>), as the simple-rag agent logs its denied model calls."""
    return f"1-{trace[:8]}-{trace[8:]}"


def _otel(trace):
    """An X-Ray form trace ID back as the OTel ID the page groups by; any other value unchanged."""
    return trace[2:10] + trace[11:] if isinstance(trace, str) and XRAY_TRACE.match(trace) else trace


def _message_event(message: str):
    """A JSON log line; an OpenTelemetry record whose ``body`` is itself a JSON object, or a text line ending in one
    (the Runtime writes both for ``model_call_denied``, live 29 Dec), gets that object's fields too; else text."""
    try:
        event = json.loads(message)
    except ValueError:  # the same call's stdout line, ``... [trace_id=...] - {json}``
        start = message.find(" - {")
        try:
            tail = json.loads(message[start + 3:]) if start >= 0 else None
        except ValueError:
            tail = None
        return {"message": message, **tail} if isinstance(tail, dict) else {"message": message}
    body = event.get("body") if isinstance(event, dict) else None
    if isinstance(body, str) and body.startswith("{"):
        try:
            inner = json.loads(body)
        except ValueError:
            return event
        if isinstance(inner, dict):
            return {**event, **inner}
    return event


def _denied_name(event: dict) -> str | None:
    """The agent's denied model call (simple-rag kit #12, event model_call_denied) named by its outcome and policy,
    e.g. "blocked: Prompt attack guardrail"; the prompt never shows."""
    if event.get("event") != "model_call_denied" or not isinstance(event.get("outcome"), str):
        return None
    from aigp_console_api.providers.aws.native_agentcore import policy_label

    policy = event.get("policy_id")
    return f"{event['outcome']}: {policy_label(policy)}" if isinstance(policy, str) and policy else event["outcome"]


def _decision_outcome(event: dict) -> str | None:
    """"blocked" on the Gateway's Cedar AuthorizeAction span that reads DENY (its tool or model call was stopped)."""
    attributes = event.get("attributes") if isinstance(event.get("attributes"), dict) else {}
    return "blocked" if (event.get("name") == "AgentCore.Policy.AuthorizeAction"
                         and attributes.get(DECISION) == "DENY") else None


def _caller(span: dict) -> str | None:
    """The caller on a Gateway InboundAuth span: the user's ``jwt.username`` when the token is a user's, else
    ``jwt.sub`` (a client_credentials token's app client id, live 30 Dec 2026); None when the span has no claims."""
    attributes = span.get("attributes") if isinstance(span.get("attributes"), dict) else {}
    return _text(attributes.get("jwt.username"), 128) or _text(attributes.get("jwt.sub"), 128)


def _platform_event(row: dict, event: dict) -> PlatformLogEvent:
    """The allowlist: identifiers, names, status codes and timings. A line with no name or event shows its log body
    or message as its name, cut to 256 characters (owner decision, 29 Dec). Attributes, payloads, user and client
    identities never leave (observability rules), except the caller on a blocked row (``platform(with_caller=True)``)."""
    status = event.get("status")
    if isinstance(status, dict):  # an OTel span's status {"code": ...}
        status = status.get("code")
    duration = event.get("durationNano")
    log_group = row.get("@log", "").split(":", 1)[-1]
    # A Runtime application line is named by its operation; its body (request_payload.prompt) never shows.
    body = event.get("body")
    if isinstance(body, dict):  # a Gateway vended line: {"log": "Model routing succeeded", "isError": ..., ...}
        body = body.get("log")
    fallback = (event.get("operation") if RUNTIME_APP_LOG.match(log_group)
                else body or event.get("message"))
    return PlatformLogEvent(
        timestamp=_utc(row.get("@timestamp", "")), source=_source(row.get("@log", "")),
        log_group=log_group,
        trace_id=_text(_otel(event.get("traceId") or event.get("trace_id")), 64), span_id=_text(event.get("spanId"), 64),
        name=_text(event.get("name") or _denied_name(event) or event.get("event") or fallback),
        status=_text(status if isinstance(status, str) else str(status) if isinstance(status, int) else None, 64),
        outcome=_text(event.get("outcome"), 64) or _decision_outcome(event), request_id=_text(event.get("request_id"), 128),
        duration_ms=duration / 1e6 if isinstance(duration, (int, float)) and not isinstance(duration, bool) else None,
        cost_usd=_cost(event))


def conversations_from_environment() -> LogsInsightsConversations | None:
    """None (the route answers 503) unless the hosted stack sets AIGP_OBSERVER_CONVERSATION_LOG_PREFIXES."""
    prefixes = tuple(item.strip() for item in os.getenv("AIGP_OBSERVER_CONVERSATION_LOG_PREFIXES", "").split(",")
                     if item.strip())
    if not prefixes:
        return None
    from aigp_console_api.observability_plane import ObserverConfig  # lazy

    return LogsInsightsConversations(prefixes=prefixes, region_name=ObserverConfig.from_environment().region)


__all__ = ["AIGP_LOG_PREFIX", "ConversationQueryError", "LogsInsightsConversations", "conversations_from_environment"]
