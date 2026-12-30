"""The one custom Gateway REQUEST interceptor (owner decision 1): a per-client request-size cap, fail closed.

AgentCore has no per-client size cap (only the 6 MB payload quota), so this Lambda measures the request body against
the caller's cap and refuses with JSON-RPC ``REQUEST_TOO_LARGE``. A model request (an InvokeModel body with
``messages``) is also measured against the caller's request limits (system, history turns, each history turn, the
last turn), which Cedar cannot measure, and refused with ``MODEL_REQUEST_TOO_LARGE: <field>``. The limits come from
the AppConfig ``limits`` profile (native_contracts.RequestLimitsDocument, written by the settings publish), read by
name with the existing poller (override_reader.AppConfigDocumentReader). A copy older than its staleness bound is
still used, with one warning line; a document never loaded valid, or one that failed validation, refuses every model
request. It also runs each Control-listed custom guardrail
Lambda (named ``aigp-guard-*``) on the request; a block, an error or an unreadable answer refuses. Any fault refuses.
The client is the ``client_id`` claim of the bearer token (``passRequestHeaders`` true); the Gateway's CUSTOM_JWT
authorizer has already verified the token, so the claim is only read here. Settings (``AIGP_REQUEST_SIZE_CAPS``: JSON
client_id -> bytes, ``*`` the default; ``AIGP_GUARD_FUNCTIONS``: comma-separated names). shortcut: caps come from the
Lambda environment, so a cap change is a function configuration update; move them to the limits document when a spoke
needs its own cap.
"""
from __future__ import annotations

import base64
import json
import logging
import os

LOGGER = logging.getLogger(__name__)
# Plain-text Lambda logs drop INFO by default (python-logging.html); the 413 lines feed the Dashboard rollup.
LOGGER.setLevel(logging.INFO)
TOO_LARGE, GUARD_DENIED, FAILED_CLOSED = "REQUEST_TOO_LARGE", "GUARDRAIL_DENIED", "INTERCEPTOR_FAILED_CLOSED"
MODEL_TOO_LARGE = "MODEL_REQUEST_TOO_LARGE"
GUARD_PREFIX = "aigp-guard-"
_lambda = None
_limits = None


def _protocol(event: dict) -> str:
    return "http" if isinstance(event.get("http"), dict) else "mcp"


def refuse(event: dict, code: str, status: int = 400) -> dict:
    """Short-circuit with a JSON-RPC error; the Gateway answers it and skips policy and the target."""
    protocol = _protocol(event) if isinstance(event, dict) else "mcp"
    body = (((event or {}).get(protocol) or {}).get("gatewayRequest") or {}).get("body") if isinstance(event, dict) else None
    rpc_id = body.get("id") if isinstance(body, dict) else None
    error = {"jsonrpc": "2.0", "id": rpc_id, "error": {"code": -32600, "message": code}}
    if protocol == "http":
        return {"interceptorOutputVersion": "1.0", "http": {"transformedGatewayResponse": {
            "statusCode": status, "contentType": "application/json",
            "body": base64.b64encode(json.dumps(error).encode()).decode()}}}
    return {"interceptorOutputVersion": "1.0", "mcp": {"transformedGatewayResponse": {
        "statusCode": status, "body": error}}}


def client_id(headers: dict) -> str:
    """The ``client_id`` claim of the (already verified) bearer token."""
    value = next(v for k, v in headers.items() if k.lower() == "authorization")
    payload = value.split(" ", 1)[1].split(".")[1]
    claims = json.loads(base64.urlsafe_b64decode(payload + "=" * (-len(payload) % 4)))
    found = claims.get("client_id")
    if not isinstance(found, str) or not found:
        raise ValueError("the token carries no client_id claim")
    return found


def body_bytes(event: dict) -> int:
    request = event[_protocol(event)]["gatewayRequest"]
    if _protocol(event) == "http":
        return len(base64.b64decode(request.get("body") or "", validate=True))
    raw = (event["mcp"].get("rawGatewayRequest") or {}).get("body")
    if isinstance(raw, str):
        return len(raw.encode())
    return len(json.dumps(request.get("body"), separators=(",", ":")).encode())


def cap_for(client: str, caps: dict) -> int:
    cap = caps.get(client, caps.get("*"))
    if not isinstance(cap, int) or isinstance(cap, bool) or cap <= 0:
        raise ValueError(f"no size cap for client {client}")
    return cap


def _chars(content) -> int:
    """Text characters in a Messages ``system`` or ``content``: a string, or the ``text`` of its blocks."""
    if isinstance(content, str):
        return len(content)
    if isinstance(content, list):
        return sum(len(block["text"]) for block in content if isinstance(block, dict)
                   and isinstance(block.get("text"), str))
    return 0


def model_body(event: dict) -> dict | None:
    """The JSON body of an http request that carries ``messages`` (a model request), else None."""
    if _protocol(event) != "http":
        return None
    raw = base64.b64decode(event["http"]["gatewayRequest"].get("body") or "", validate=True)
    try:
        body = json.loads(raw) if raw else None
    except ValueError:
        return None  # not JSON: no model request (the target refuses it)
    return body if isinstance(body, dict) and "messages" in body else None


def over_limit(body: dict, limits) -> str | None:
    """The first limit the model request is over (``RequestLimits`` field name), or None."""
    messages = body["messages"]
    if not isinstance(messages, list):
        raise ValueError("messages is not a list")
    *history, last = messages or [{}]
    turns = [_chars(item.get("content") if isinstance(item, dict) else None) for item in history]
    for field, over in (("system_chars", _chars(body.get("system")) > limits.system_chars),
                        ("history_turns", len(history) > limits.history_turns),
                        ("history_turn_chars", any(turn > limits.history_turn_chars for turn in turns)),
                        ("request_turn_chars", _chars(last.get("content") if isinstance(last, dict) else None)
                         > limits.request_turn_chars)):
        if over:
            return field
    return None


def limits_for(client: str, environ):
    """The client's limits from the AppConfig limits document, else the hub's (``*``); none refuses."""
    global _limits
    if _limits is None:
        import boto3  # lazy: importing the module makes no AWS client

        from aigp_console_api.native_contracts import RequestLimitsDocument
        from aigp_console_api.providers.aws.override_reader import AppConfigDocumentReader

        _limits = AppConfigDocumentReader(boto3.client("appconfigdata"), RequestLimitsDocument,
                                          application=environ["AIGP_LIMITS_APPLICATION"],
                                          environment=environ["AIGP_LIMITS_ENVIRONMENT"],
                                          profile=environ["AIGP_LIMITS_PROFILE"])
    from aigp_console_api.providers.aws.override_reader import OverridesStale

    try:
        document = _limits.current()
    except OverridesStale:
        if _limits.document is None or _limits.invalid:
            raise  # never loaded a valid document: fail closed
        LOGGER.warning("Request limits are older than the staleness bound; using the last good copy")
        document = _limits.document
    clients = document.clients
    found = clients.get(client) or clients.get("*")
    if found is None:
        raise ValueError(f"no request limits for client {client}")
    return found


def run_guards(event: dict, names: list[str], invoke) -> bool:
    """True when every guard answers ``{"allow": true}``; anything else is a block."""
    for name in names:
        if not name.startswith(GUARD_PREFIX):
            raise ValueError(f"{name} is not an {GUARD_PREFIX}* function")
        answer = invoke(name, event)
        if not (isinstance(answer, dict) and answer.get("allow") is True):
            LOGGER.info("guard blocked", extra={"guard": name})
            return False
    return True


def _invoke(name: str, event: dict) -> dict:
    global _lambda
    if _lambda is None:
        import boto3  # lazy: importing the module makes no AWS client

        _lambda = boto3.client("lambda")
    response = _lambda.invoke(FunctionName=name, Payload=json.dumps(event).encode())
    if response.get("FunctionError"):
        raise RuntimeError(f"{name}: {response['FunctionError']}")
    return json.loads(response["Payload"].read())


def handler(event, context, *, environ=None, invoke=_invoke, limits=limits_for):
    environ = os.environ if environ is None else environ
    try:
        caps = json.loads(environ["AIGP_REQUEST_SIZE_CAPS"])
        request = event[_protocol(event)]["gatewayRequest"]
        client = client_id(request.get("headers") or {})
        size, cap = body_bytes(event), cap_for(client, caps)
        if size > cap:
            LOGGER.info("request refused: %s client=%s bytes=%d cap=%d", TOO_LARGE, client, size, cap)
            return refuse(event, TOO_LARGE, 413)
        if (body := model_body(event)) is not None and (field := over_limit(body, limits(client, environ))):
            LOGGER.info("request refused: %s client=%s field=%s", MODEL_TOO_LARGE, client, field)
            return refuse(event, f"{MODEL_TOO_LARGE}: {field}", 413)
        guards = [item.strip() for item in environ.get("AIGP_GUARD_FUNCTIONS", "").split(",") if item.strip()]
        if guards and not run_guards(event, guards, invoke):
            return refuse(event, GUARD_DENIED, 403)
    except Exception as error:  # any fault (bad event, no cap, a guard's AWS error) refuses, never passes
        LOGGER.warning("size interceptor failed closed: %s", type(error).__name__)
        return refuse(event, FAILED_CLOSED, 403)
    protocol = _protocol(event)
    return {"interceptorOutputVersion": "1.0", protocol: {"transformedGatewayRequest": {"body": request.get("body")}}}


__all__ = ["FAILED_CLOSED", "GUARD_DENIED", "MODEL_TOO_LARGE", "TOO_LARGE", "handler", "over_limit", "refuse"]
