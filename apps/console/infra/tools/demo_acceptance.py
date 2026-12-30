"""demo acceptance on the deployed platform: the post-deploy smoke and the Console sign-in other tools reuse.

- ``smoke``: one governed call to the AIGP assistant through the shared Gateway as the builder test user, then every
  read route once (host.py's post-deploy smoke; this command runs it where Playwright is installed).
- ``canary`` and ``hub_publisher``: demo_console.py hub-publish's DR32 canary and its scripted controller sign-in.
- ``Console``, ``Tokens``, ``http_send`` and ``LiveState``: the test users' Console client, used by demo_console.py
  and live_state.py.
- 30 Dec clean-up: the interceptor-era checks (kms, live-reads, removed-routes, console-iam-readback), their round
  runner and the X-8 milestone receipt are removed. They read state the 22 Dec native-first change deleted.

Tokens are held in memory only. AWS and Gateway errors pass through unchanged.
"""

from __future__ import annotations

import argparse
import base64
import json
import re
import subprocess
import sys
import threading
import time
import uuid
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any
from urllib.parse import quote

if not __package__:  # run as a script (python apps/console/infra/tools/<tool>.py): import the package from the root
    sys.path.insert(0, str(Path(__file__).resolve().parents[4]))

from apps.console.infra.tools import live_runner as runner
from apps.console.infra.tools import sibling_tool, use_case_kit

ROOT = Path(__file__).resolve().parents[4]
SPANS_LOG_GROUP = "aws/spans"  # CloudWatch Transaction Search: X-Ray spans as structured logs
EXTRA_CODES = ("REQUEST_TOO_LARGE",)  # the size interceptor's refusal (providers/aws/size_interceptor.py)
# A native GatewayRateLimit throttle: JSON-RPC -32003 "Rate limit exceeded" (gateway-rate-limits-enforcement.html).
RATE_LIMITED = "RATE_LIMITED"
# DR18: a Cedar deny comes from the Gateway itself, not an AIGP refusal code; its text names the authorization.
POLICY_DENIED = "POLICY_DENIED"
# AgentCore's own wording (demo 15 Nov): "Policy evaluation denied due to <policy>", "... not allowed due to policy
# enforcement" (HTTP 403, or JSON-RPC -32002 inside a 200).
POLICY_DENIAL = re.compile(r"(?i)authoriz\w* denied|denied by (?:the )?polic|not authorized|policy (?:engine |evaluation )?den"
                           r"|due to policy enforcement")
TERMINAL = ("SUCCEEDED", "FAILED", "TIMED_OUT", "ABORTED")
# The Console access token lasts 20 minutes: sign in again when fewer than this many seconds are left.
TOKEN_REFRESH_SECONDS = 120


# --- Live state ------------------------------------------------------------------------------------------

class LiveState:
    """Live values read from deployed stacks and the environment's receipts (the live-state register replaces these)."""

    def __init__(self, session, config: dict, root: Path = ROOT):
        self.session, self.config, self.root = session, config, root
        self.settings = config["demo_acceptance"]
        self.wave_dir = root / config["live_runner"]["receipts_dir"] / config["environment"]  # the checked environment
        self._stacks: dict[str, dict] = {}

    def stack(self, name: str) -> dict:
        """Return a stack's status, outputs and resources (cached per run)."""
        if name not in self._stacks:
            cfn = self.session.client("cloudformation", config=runner.CLIENT_CONFIG)
            found = cfn.describe_stacks(StackName=name)["Stacks"][0]
            resources = [item for page in cfn.get_paginator("list_stack_resources").paginate(StackName=name)
                         for item in page["StackResourceSummaries"]]
            self._stacks[name] = {
                "status": found["StackStatus"],
                "outputs": {item["OutputKey"]: item["OutputValue"] for item in found.get("Outputs") or ()},
                "resources": {item["LogicalResourceId"]: item.get("PhysicalResourceId", "") for item in resources}}
        return self._stacks[name]

    def output(self, name: str, key: str) -> str:
        """Return one stack output; refuse when the stack has none by that name."""
        outputs = self.stack(name)["outputs"]
        if key not in outputs:
            raise runner.Refused(f"stack {name} has no output {key}")
        return outputs[key]

    def client(self) -> dict:
        """The demo Console client as approved (registration refs, budget, tools)."""
        data = self.root / self.config["approved_configuration"]["data"]
        return json.loads(data.read_text(encoding="utf-8"))["client"]

    def latest_attempt(self, stage: str, status: str | None = None) -> tuple[Any, Path]:
        """The register's latest attempt of the approved client's use case at ``stage`` and the request file it names
        (T4.3: the register owns both, never a folder scan or a capped Console probe); Refused names the key."""
        live_state = sibling_tool("live_state")  # a fresh module per load: its Missing, not another load's
        register = live_state.Register.for_environment(self.config["environment"], self.root)
        try:
            attempt = register.latest_attempt(self.client()["allocation"]["use_case"], stage, status=status)
        except live_state.Missing as missing:
            raise runner.Refused(str(missing)) from None
        path = Path(attempt.request) if attempt.request else None
        if path is None or not path.is_file():
            raise runner.Refused(f"hookup_attempts.{attempt.hookup_ref}.request names no file ({attempt.request}); "
                                 "(2.K removed hookup-request: only an attempt recorded before it has a request)")
        return attempt, path

    def hookup_request(self, stage: str | None = None) -> Path:
        """The request of the register's latest attempt at ``stage`` (default: the first hub CD stage), as the removed
        use_case_kit.py hookup-request recorded it (2.K); read only, for the checks that read an existing attempt."""
        return self.latest_attempt(stage or sibling_tool("live_state").cd_stages(self.config)[0])[1]

    def log_group(self, stack: str, output: str) -> str:
        """Return the Lambda log group of the function a stack output names."""
        name = self.output(stack, output).split(":")[6]  # arn:aws:lambda:<region>:<account>:function:<name>[:qualifier]
        return f"/aws/lambda/{name}"


# --- Tokens and the Console -------------------------------------------------------------------------------

def sign_in_form(page, username: str, password: str) -> None:
    """Fill the Cognito managed login (or the Console's own Sign in button first) for a test user."""

    def visible(selector, tries):
        for _ in range(tries):
            for element in page.query_selector_all(selector):
                if element.is_visible():
                    return element
            page.wait_for_timeout(1000)
        return None

    sign_in = visible("button:has-text('Sign in'), a:has-text('Sign in')", 1)
    if sign_in:
        sign_in.click()
    user = visible("input[name='username'], input[type='email'], input#signInFormUsername", 60)
    if user is None:
        raise runner.Refused("the sign-in page showed no username field")
    user.fill(username)
    secret = visible("input[type='password']", 1)
    if secret is None:  # managed login asks for the username first
        submit = visible("button[type='submit'], input[type='submit']", 1)
        if submit:
            submit.click()
        secret = visible("input[type='password']", 30)
    if secret is None:
        raise runner.Refused("the sign-in page showed no password field")
    secret.fill(password)
    secret.press("Enter")


def browser_token(console_url: str, username: str, password: str, *, headless: bool = True) -> str:
    """Sign a test user in at the Console (hosted UI) and keep its Console access token in memory only.

    A fresh browser context, the managed login form (``sign_in_form``), and the first ``/v1`` request's bearer
    token; ``demo_console.py`` shares it. Never the owner's account.
    """
    try:
        from playwright.sync_api import sync_playwright
    except ModuleNotFoundError as error:
        raise runner.Refused("Playwright is not installed in this environment; run "
                             "`uv sync --all-packages --all-extras --frozen` (runbook demo-live-batch-1)") from error

    token = None
    with sync_playwright() as playwright:
        browser = playwright.chromium.launch(headless=headless, channel="chrome")
        context = browser.new_context()

        def grab(request):
            nonlocal token
            auth = request.headers.get("authorization", "")
            if "/v1/" in request.url and auth.startswith("Bearer ") and token is None:
                token = auth.removeprefix("Bearer ")

        context.on("request", grab)
        page = context.new_page()
        page.goto(console_url + "/")
        page.wait_for_timeout(3000)
        if token is None:
            sign_in_form(page, username, password)
        for _ in range(120):
            if token:
                break
            page.wait_for_timeout(1000)
        browser.close()
    if not token:
        raise runner.Refused(f"no signed-in Console session for {username}; nothing sent")
    return token


def token_expiry(token: str) -> float:
    """The JWT ``exp`` claim (not verified: the API verifies the token); 0 when unreadable, so it is renewed."""
    try:
        body = token.split(".")[1]
        return float(json.loads(base64.urlsafe_b64decode(body + "=" * (-len(body) % 4)))["exp"])
    except (IndexError, KeyError, TypeError, ValueError):
        return 0.0


class Tokens:
    """One access token per declared test user, signed in on first use; never written anywhere."""

    def __init__(self, users: dict, console_url: str, root: Path = ROOT, sign_in: Callable = browser_token,
                 clock: Callable[[], float] = time.time):
        self.users, self.console_url, self.root, self.sign_in, self.clock = users, console_url, root, sign_in, clock
        self._tokens: dict[str, str] = {}
        self._lock = threading.Lock()  # the read-only pool's checks share the tokens: one sign-in at a time

    def __call__(self, who: str) -> str:
        with self._lock:
            return self._token(who)

    def _token(self, who: str) -> str:
        if who not in self._tokens or token_expiry(self._tokens[who]) < self.clock() + TOKEN_REFRESH_SECONDS:
            user = self.users[who]
            secret = self.root / user["secret"]
            if not secret.is_file():
                raise runner.Refused(f"{user['secret']} is missing; the {who} test user cannot sign in")
            self._tokens[who] = self.sign_in(self.console_url, user["username"], secret.read_text().strip())
        return self._tokens[who]


CONNECT_ATTEMPTS = 3  # a TCP/TLS reset before the request is sent (Errno 54 seen live, 16 Nov); nothing else retries
_http_client = None


def http_send(method: str, url: str, headers: dict, body: dict | None, *, client=None, sleep: Callable = time.sleep,
              timeout: float | None = None):
    """Send one JSON HTTP request on a kept-alive client; return status, body and response headers. ``timeout``
    bounds this request (else the client's 90 s); past it ``httpx.TimeoutException`` is raised."""
    import httpx

    global _http_client
    if client is None:  # one kept-alive client: a check polls the Console many times
        _http_client = _http_client or httpx.Client(timeout=90, follow_redirects=False)
        client = _http_client
    for attempt in range(1, CONNECT_ATTEMPTS + 1):
        try:
            response = client.request(method, url, headers=headers, json=body,
                                      **({"timeout": timeout} if timeout else {}))
            break
        except httpx.ConnectError:  # the connection never opened, so the request (even a POST) was not sent
            if attempt == CONNECT_ATTEMPTS:
                raise
            sleep(attempt)
    try:
        payload = response.json() if response.content else {}
    except ValueError:
        payload = {"raw": response.text[:4000]}
    return response.status_code, payload, dict(response.headers)


@dataclass
class Console:
    """A Console API client that signs each call with the named test user's token."""
    url: str
    tokens: Callable[[str], str]
    send: Callable = http_send

    def call(self, who: str, method: str, path: str, body: dict | None = None):
        """Call one Console route as a test user (POSTs get an idempotency key); return status, body, headers."""
        headers = {"Authorization": f"Bearer {self.tokens(who)}", "Content-Type": "application/json"}
        if method == "POST":
            headers["Idempotency-Key"] = str(uuid.uuid4())
        status, payload, response_headers = self.send(method, self.url + path, headers, body)
        return status, payload, {key.lower(): value for key, value in response_headers.items()}


# --- Context and receipts ---------------------------------------------------------------------------------

@dataclass
class Context:
    """One smoke or canary run: session, environment data, live state, Console client, clock and the calls it records."""
    session: Any
    config: dict
    live: LiveState
    console: Console
    clock: Any
    identity: dict
    run: str
    calls: list = field(default_factory=list)

    @property
    def settings(self) -> dict:
        """Return demo.toml [demo_acceptance]."""
        return self.config["demo_acceptance"]



def refusal_code(payload) -> str | None:
    """Return the refusal code in a Console or Gateway answer, or None."""
    from aigp.core.refusals import RefusalCode

    detail = payload.get("detail") if isinstance(payload, dict) else None
    if isinstance(detail, dict) and isinstance(detail.get("code"), str):
        return detail["code"]  # the Console API's own refusal (e.g. action_denied), before any Gateway call
    error = payload.get("error") if isinstance(payload, dict) else None
    text = json.dumps(payload, default=str)
    if (isinstance(error, dict) and error.get("code") == -32003) or "Rate limit exceeded" in text:
        return RATE_LIMITED
    for code in (*EXTRA_CODES, POLICY_DENIED, *(item.value for item in RefusalCode)):
        if code in text:
            return code
    return POLICY_DENIED if POLICY_DENIAL.search(text) else None


def assistant_target(ctx: Context) -> tuple[str, str]:
    """The shared Gateway's URL and the Runtime target of the newest onboarded native use case: Execute > Onboarding
    (onboarded_at: a passing Check it's live) names its approval, whose settings artifact names the Gateway target.
    Read as the controller (control:read). No onboarded use case, or none that names a target: refuse (fail closed)."""
    status, plans, _ = ctx.console.call("controller", "GET", "/v1/execute/native/onboarding")
    if status != 200 or not isinstance(plans, list):
        raise runner.Refused(f"Execute > Onboarding answered {status}: {str(plans)[:300]}")
    onboarded = sorted((plan for plan in plans if plan.get("onboarded_at")), key=lambda plan: plan["onboarded_at"])
    if not onboarded:
        raise runner.Refused(f"no use case is onboarded: none of the {len(plans)} approved native use cases has "
                             "passed Check it's live, so there is no agent Runtime target to call")
    approval = onboarded[-1]["approval"]
    ref = approval["use_case_ref"]
    status, changes, _ = ctx.console.call("controller", "GET",
                                          f"/v1/control/native/settings-changes?use_case_ref={quote(ref, safe='')}")
    if status != 200 or not isinstance(changes, list):
        raise runner.Refused(f"{ref}: the settings changes answered {status}: {str(changes)[:300]}")
    target = next(((change.get("gateway_target") or {}).get("name") for change in changes
                   if change.get("digest") == approval["settings_artifact_digest"]), None)
    if not target:
        raise runner.Refused(f"{ref} is onboarded, but its approved settings artifact "
                             f"{approval['settings_artifact_digest']} names no Gateway target")
    return ctx.live.output(ctx.config["stacks"]["gateway_foundation"], "GatewayUrl"), target


def assistant_call(ctx: Context, prompt: str, fault: str | None = None) -> dict:
    """The smoke probe (1.3): one call to the AIGP assistant's Runtime target straight through the shared Gateway with
    the builder test user's own access token (the Gateway's CUSTOM_JWT authorizer, interceptors and policies), no
    Console route. ``timed_out`` is set when it passed demo.toml demo_acceptance.assistant_timeout_seconds (or the Gateway
    answered 504). Other transport errors raise. ``fault: primary_server_error`` asks the agent to request the hub's
    fallback drill alias (the fallback check; only a demo hardening profile honours it)."""
    import httpx

    from aigp.control_plane.gateway.targets.runtime.client import a2a_invocation_url
    from aigp.control_plane.gateway.transport.wire import SESSION_HEADER
    from aigp.shared.identity.propagation import (
        POLICY_SESSION_HEADER,
        RUNTIME_POLICY_SESSION_HEADER,
    )

    url, target = assistant_target(ctx)
    session_id, started = str(uuid.uuid4()), ctx.clock.now()
    headers = {"Authorization": f"Bearer {ctx.console.tokens('builder')}", "Content-Type": "application/json",
               "Accept": "application/json, text/event-stream", POLICY_SESSION_HEADER: session_id,
               SESSION_HEADER: session_id, RUNTIME_POLICY_SESSION_HEADER: session_id,
               "traceparent": f"00-{uuid.uuid4().hex}-{uuid.uuid4().hex[:16]}-01"}
    try:
        status, payload, response_headers = ctx.console.send(
            "POST", a2a_invocation_url(url, target), headers, {"prompt": prompt, **({"fault": fault} if fault else {})},
            timeout=ctx.settings["assistant_timeout_seconds"])
    except httpx.TimeoutException as error:
        status, payload, response_headers = None, {"error": f"{type(error).__name__}: {str(error)[:300]}"}, {}
    response_headers = {key.lower(): value for key, value in response_headers.items()}
    # The Gateway answers with the agent's own body; a refused model call is {"refusal": ..., "error_type": ...}.
    refused = isinstance(payload, dict) and bool({"refusal", "error_type"} & payload.keys())
    ok = status == 200 and not refused and bool(payload)
    # {"raw": text} is Console.send's wrapper for a non-JSON body, not a key of the agent's answer contract.
    answer = ("".join(payload.values()) if set(payload) == {"raw"} else json.dumps(payload)) if ok else ""
    call = {"status": status, "code": refusal_code(payload) if status is None or status >= 400 or refused else None,
            "attempts": 1, "timed_out": status in (None, 504), "target": target,
            "request_id": response_headers.get("x-amzn-requestid"), "session_id": session_id,
            "answer_chars": len(answer), "answer_head": answer[:200], "fault": fault, "refused": refused,
            "declared_json": ok and set(ctx.settings["answer_keys"]) <= payload.keys(),
            "error_body": None if ok else json.dumps(payload, default=str)[:1500],
            "start_utc": started.isoformat(), "end_utc": ctx.clock.now().isoformat()}
    ctx.calls.append(call)
    return call


def find_values(value, key_pattern: str) -> list:
    """Every value whose key matches ``key_pattern``, anywhere in a nested AWS response."""
    found = []
    if isinstance(value, dict):
        for key, item in value.items():
            if re.search(key_pattern, key, re.I) and not isinstance(item, (dict, list)):
                found.append(item)
            found += find_values(item, key_pattern)
    elif isinstance(value, list):
        for item in value:
            found += find_values(item, key_pattern)
    return found


# --- Post-deploy smoke (host.py up, roll-artifact, stack-step; host.py smoke) -------------------------------

# A refusal token in the answer -> the hop that likely broke (first match wins; reasons before their codes).
SMOKE_HOPS = (
    ("control_state_stale", "control-delivery hops 5-gateway-head and 6-interceptors: the Gateway head is not "
                            "deployed, or an interceptor's AppConfig poll is past the staleness bound"),
    ("client_version_mismatch", "control-delivery hop 9-versions: the Gateway head holds versions of another "
                                "approved configuration than the interceptors'"),
    ("client_version_retired", "control-delivery hop 9-versions: the head no longer holds the admitted version"),
    ("BINDING_QUARANTINED", "control-delivery hop 8-binding: no VERIFIED hook-up binding names the client"),
    ("ADMISSION_DENIED", "interceptor IAM or KMS: agentcore-wiring hop runtime-outbound and the deploy preflight's "
                         "runtime_roles (a table, queue or bucket key not granted)"),
    ("TARGET_DISABLED", "control-delivery hop 7-overrides: an Executor pause or route disable is active"),
    (POLICY_DENIED, "policy engine: a Cedar forbid (an Executor pause, revoke or route disable) or no permit"),
)


def smoke_verdict(call: dict) -> str:
    """One line: PASS, FAIL with the status, refusal code and the hop that likely broke, or UNKNOWN on a timeout."""
    if call["status"] == 200 and call["answer_chars"]:
        return f"SMOKE PASS assistant 200, {call['answer_chars']} characters (request {call['request_id']})"
    if call.get("timed_out"):  # no answer in time: the outcome is unknown, never a pass or a refusal
        return f"SMOKE UNKNOWN assistant {call['status'] or 'no answer'} timed out (request {call['request_id']})"
    body = call.get("error_body") or ""
    # The policy engine refused a tool call with no policy session: the agent dropped the conversation ID (S).
    if "-32006" in body or "GatewayTargetError" in body or (call["status"] == 400 and "policy" in body.lower()):
        return (f"SMOKE FAIL assistant {call['status']} policy_session_missing (request {call['request_id']}): "
                "the agent must pass the conversation ID on its own Gateway calls")
    hop = next(((token, where) for token, where in SMOKE_HOPS if token in body), None)
    reason = f"{call['code'] or 'no refusal code'}" + (f" {hop[0]}" if hop and hop[0] != call["code"] else "")
    return (f"SMOKE FAIL assistant {call['status']} {reason} (request {call['request_id']}): likely "
            + (hop[1] if hop else "no known hop; read the body: " + body[:300]))


def smoke_attempts(ctx: Context, prompt: str) -> str:
    """The smoke verdict: one assistant call; only a timeout (the owner-accepted cold start of the first call after a
    deploy, up to 29 s seen) gets one more call, which gives the verdict, and both are reported. Nothing else is
    retried."""
    with runner.timed("smoke-call"):
        first = assistant_call(ctx, prompt)
    if not first["timed_out"]:
        return smoke_verdict(first)
    with runner.timed("smoke-retry"):
        second = assistant_call(ctx, prompt)
    return f"{smoke_verdict(second)} [after a first call that {smoke_verdict(first).removeprefix('SMOKE ')}]"


# T9.7: every GET route in the API contract, once, as a test user whose roles.json role may call it.
OPENAPI = ROOT / "apps/console/api/openapi.json"
ROLES = ROOT / "apps/console/infra/config/roles.json"
AWS_DENIED = re.compile(r"AccessDenied|UnauthorizedOperation|not authorized to perform")
AWS_ACTION = re.compile(r"not authorized to perform:? ([\w-]+:[\w-]+)")


def read_routes(contract: dict) -> list[tuple[str, list[str]]]:
    """The contract's GET routes (fewest path parameters first, so a list route answers before its items), each with
    its required query parameters."""
    routes = [(path, [item["name"] for item in operation.get("parameters", [])
                      if item.get("required") and item["in"] == "query"])
              for path, methods in contract["paths"].items() for verb, operation in methods.items() if verb == "get"]
    return sorted(routes, key=lambda route: route[0].count("{"))


def fill_path(route: str, answers: dict) -> tuple[str | None, str]:
    """The route with each path parameter taken from its list route's answer (the path before it); never invented."""
    path = ""
    for part in re.split(r"(\{\w+\})", route):
        if not part.startswith("{"):
            path += part
            continue
        name, listed = part[1:-1], path.rstrip("/")
        values = [value for value in find_values(answers.get(listed), f"^{name}$") if isinstance(value, str) and value]
        if not values:
            return None, (f"{part}: no {name} in the answer of GET {listed}" if listed in answers
                          else f"{part}: no list route answered at GET {listed}")
        path += quote(values[0], safe="")
    return path, ""


def role_of(actions: set[str], role_actions: dict) -> str:
    """The roles.json roles the user's session actions hold (the widest ones)."""
    held = [name for name, granted in role_actions.items() if set(granted) <= actions]
    return "+".join(name for name in held if not any(set(role_actions[name]) < set(role_actions[other])
                                                     for other in held)) or "no roles.json role"


def read_route_smoke(ctx: Context, contract: dict | None = None) -> dict:
    """T9.7: call each read route once as an allowed test user. 2xx or a typed AIGP refusal passes; an AWS AccessDenied
    fails, naming the route, the role and the AWS action with AWS's message unchanged. Write routes are never called."""
    contract = contract or json.loads(OPENAPI.read_text(encoding="utf-8"))
    role_actions = json.loads(ROLES.read_text(encoding="utf-8"))["role_actions"]
    users, unavailable = {}, {}
    for who in ctx.settings["users"]:
        try:
            status, session, _ = ctx.console.call(who, "GET", "/v1/session")
        except runner.Refused as refused:
            unavailable[who] = str(refused)
            continue
        if status == 200:
            users[who] = set(session.get("actions", []))
        else:
            unavailable[who] = f"GET /v1/session answered {status}"
    if not users:
        raise runner.Refused(f"no test user signed in: {unavailable}")
    answers, passed, skipped, failed = {}, [], [], []
    for route, needs in read_routes(contract):
        path, why = fill_path(route, answers)
        if needs or path is None:
            skipped.append({"route": route, "reason": why or f"required query {', '.join(needs)}: no value is invented"})
            continue
        who = next(iter(users))
        try:
            status, payload, _ = ctx.console.call(who, "GET", path)
            detail = payload.get("detail") if isinstance(payload, dict) else None
            if status == 403 and isinstance(detail, dict) and detail.get("code") == "action_denied":
                action = str(detail.get("message", "")).removesuffix(" is not permitted")
                holder = next((name for name, held in users.items() if action in held), None)
                if holder is None:
                    skipped.append({"route": route, "reason": f"no test user's role holds {action}"})
                    continue
                who = holder
                status, payload, _ = ctx.console.call(who, "GET", path)
        except Exception as error:  # noqa: BLE001 - one route's transport error fails that route only
            status, payload = None, {"error": f"{type(error).__name__}: {str(error)[:300]}"}
        row = {"route": route, "path": path, "user": who, "role": role_of(users[who], role_actions), "status": status}
        messages = [value for value in find_values(payload, "") if isinstance(value, str) and AWS_DENIED.search(value)]
        if messages:
            action = AWS_ACTION.search(messages[0])
            failed.append({**row, "aws_action": action.group(1) if action else "not named by AWS",
                           "aws_message": messages[0]})
        elif status is not None and 200 <= status < 300:
            answers[path] = payload
            passed.append(row)
        elif status is not None and refusal_code(payload):
            passed.append({**row, "refusal": refusal_code(payload)})
        else:
            failed.append({**row, "body": json.dumps(payload, default=str)[:300]})
    receipt = {"at": ctx.clock.now().isoformat(), "passed": passed, "skipped": skipped, "failed": failed,
               "unavailable_users": unavailable}
    runner.write_receipt(ctx.live.root / ctx.config["live_runner"]["receipts_dir"] / "smoke" / "read-routes.json",
                         receipt)
    return receipt


def read_route_line(result: dict) -> str:
    """Return the one-line summary of the read-route calls."""
    if not result["failed"]:
        return f"read routes: {len(result['passed'])} called, {len(result['skipped'])} skipped"
    return "; ".join(f"GET {row['route']} as {row['role']} ({row['user']}): "
                     + (f"AccessDenied {row['aws_action']}: {row['aws_message']}" if "aws_message" in row
                        else f"{row['status']} {row['body']}") for row in result["failed"])


def smoke_with_read_routes(ctx: Context, line: str, contract: dict | None = None) -> str:
    """The assistant line, failed (SMOKE FAIL) when a read route fails; an unrun route smoke is UNKNOWN."""
    try:
        result = read_route_smoke(ctx, contract)
    except Exception as error:  # noqa: BLE001 - report mode: an unrun smoke is UNKNOWN, never a pass
        return f"SMOKE UNKNOWN read-routes not called: {type(error).__name__}: {str(error)[:300]} [assistant: {line}]"
    if result["failed"]:
        return f"SMOKE FAIL read-routes {read_route_line(result)} [assistant: {line}]"
    return f"{line} [{read_route_line(result)}]"


def smoke(session, config: dict, *, sign_in: Callable = browser_token, clock=None, respawn: bool = True,
          run: Callable = subprocess.run) -> str:
    """One governed call (the assistant probe as the builder test user), then every read route once (T9.7), after a
    deploy;
    never raises (report mode).

    host.py runs without Playwright: the browser sign-in then runs in ``uv run --with playwright`` (this file's
    ``smoke`` command), the way the acceptance checks run, and its one SMOKE line is returned."""
    try:
        live = LiveState(session, config)
        url = live.output(config["stacks"]["console"], "ConsoleUrl").rstrip("/")
        tokens = Tokens(config["demo_acceptance"]["users"], url, sign_in=sign_in)
        ctx = Context(session=session, config=config, live=live, console=Console(url, tokens),
                      clock=clock or runner.SystemClock(), identity={}, run="smoke")
        with runner.timed("smoke-sign-in"):
            tokens("builder")  # the call's own sign-in, made first so its time is its own (Tokens keeps the token)
        return smoke_with_read_routes(ctx, smoke_attempts(ctx, config["demo_acceptance"]["try_prompt"]))
    except ModuleNotFoundError as error:  # raised at sign-in, before the one call is sent
        if error.name != "playwright" or not respawn:
            return f"SMOKE UNKNOWN assistant not called: {type(error).__name__}: {str(error)[:300]}"
        return smoke_in_subprocess(run)
    except Exception as error:  # noqa: BLE001 - report mode: an unrun smoke is UNKNOWN, never a pass
        return f"SMOKE UNKNOWN assistant not called: {type(error).__name__}: {str(error)[:300]}"


def canary(session, config: dict, console: Console, *, clock=None) -> str:
    """DR32: after a hub publish, one assistant call must answer 200 with the agent's declared JSON; otherwise one
    CANARY FLAG line with the request id. Report only: the published head stays (no automatic rollback)."""
    try:
        ctx = Context(session=session, config=config, live=LiveState(session, config), console=console,
                      clock=clock or runner.SystemClock(), identity={}, run="canary")
        call = assistant_call(ctx, config["demo_acceptance"]["try_prompt"])
    except Exception as error:  # noqa: BLE001 - report mode: an unrun canary is a FLAG, never a pass
        return f"CANARY FLAG assistant not called: {type(error).__name__}: {str(error)[:300]}"
    if call["declared_json"]:
        return f"CANARY PASS assistant 200 with the declared JSON (request {call['request_id']})"
    return (f"CANARY FLAG assistant {call['status']} {call['code'] or 'no refusal code'} (request {call['request_id']}): "
            f"the answer is not the declared JSON {config['demo_acceptance']['answer_keys']}; the new head stays "
            f"published, check model_request.max_tokens against model-limits.yaml. Answer: {call['answer_head']!r}")


SMOKE_COMMAND = ("uv", "run", "--no-sync", "--with", "playwright", "python", str(Path(__file__).resolve()), "smoke",
                 "--run", "smoke")


def smoke_in_subprocess(run: Callable = subprocess.run) -> str:
    """Run the assistant smoke in a subprocess; return its SMOKE line (UNKNOWN when it could not run)."""
    try:
        done = run(list(SMOKE_COMMAND), cwd=ROOT, capture_output=True, text=True, timeout=600)
    except (OSError, subprocess.TimeoutExpired) as error:
        return f"SMOKE UNKNOWN assistant not called: {' '.join(SMOKE_COMMAND[:6])}: {type(error).__name__}: {error}"
    for item in (done.stderr or "").splitlines():
        if item.startswith("TIMING "):  # the child's phases (AIGP_TIMINGS is inherited)
            print(item, file=sys.stderr)
    line = next((item for item in reversed(done.stdout.splitlines()) if item.startswith("SMOKE ")), None)
    return line or (f"SMOKE UNKNOWN assistant not called: {' '.join(SMOKE_COMMAND[:6])} exited {done.returncode}: "
                    + (done.stderr or done.stdout).strip()[-300:])


# --- CLI ----------------------------------------------------------------------------------------------------

def hub_publisher(session, config: dict, tokens: Callable[[str], str], root: Path = ROOT):
    """``use_case_kit.hub_publish`` with a hub document, signed in as the scripted ``controller`` test user.

    The controller is a ``console-admin`` test user; ``use_case_kit.read_token`` still checks the token's scope, group
    and expiry, and the owner is never prompted.
    """
    settings = config["demo_acceptance"]

    def publish(document: dict) -> dict:
        path = root / "build/demo-acceptance-hub.json"
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(document, indent=2) + "\n", encoding="utf-8")
        return use_case_kit.hub_publish(session, argparse.Namespace(
            environment=config["environment"], region=config["region"], console_stack=config["stacks"]["console"],
            hookup_stack=settings["hookup_stack"], hub_file=path),
            prompt=lambda _prompt: tokens("controller"))
    return publish


def main(argv=None) -> int:
    """Parse the command line and run the post-deploy smoke; return the exit code."""
    import boto3

    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("check", choices=["smoke"])
    parser.add_argument("--run", required=True, help="Run label, e.g. smoke")
    parser.add_argument("--environment", required=True, help="Environment data file apps/console/infra/config/<name>.toml")
    args = parser.parse_args(argv)
    config = runner.load_config(args.environment)
    session = boto3.Session(region_name=config["region"])
    runner.install_guards(session, config)
    line = smoke(session, config, respawn=False)  # host.py's post-deploy smoke, in an environment with Playwright
    print(line)
    return 0 if line.startswith("SMOKE PASS") else 1


if __name__ == "__main__":
    raise SystemExit(main())
