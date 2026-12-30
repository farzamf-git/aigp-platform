"""demo Console actions as the scripted test users (runbook demo-live-batch-1 sections 9 and 10).

- ``aws-config``: prints the AWS config file the demo tools read (``AWS_CONFIG_FILE``) from ``demo-aws-config.template``,
  with the live-check role ARN from demo.toml (``account``, ``live_runner.live_check_role``). It holds no credentials.
- ``seed-hub [--edition demo|production]``: a brand-new account's bootstrap. The controller saves the next hub control-set
  version from ``control_seed.json`` (every hub field, box-prefixed, plus the edition's ``deployment.edition.*`` switches;
  head-only fields such as ``rate.rpm`` are kept) through ``POST /v1/control/control-sets``, so ControlSetStore checks,
  signs and audits it, and records the head in the register. The live system never reads the seed afterwards.
- ``hub-publish``: the controller (``console-admin``) publishes the next hub version built from the hub control-set head's
  in-effect values (``GET /v1/control/layers?scope_ref=hub``; the bundle records its version and digest).
  Then one canary Try-the-agent call must answer the agent's declared JSON, or a CANARY FLAG line names the request id
  and the exit code is 1 (no rollback). ``--canary``/``--no-canary``; on by default in demo.
- ``live-checks``: batch-1 B1-auth and C2-personas, one receipt each under ``build/live/<environment>/checks``
  (``live_runner.write_check_receipt``: the latest PASS or FAIL stays the file of record; every run is appended to
  ``<check>.history.jsonl``).
- ``release``: Control's release path (DR39): the builder submits the request's first-stage records as a release, the
  controller approves the evidence and the release; ``--stage S --release-ref R`` approves a promoted stage's copies.
- ``approve-records [--stage S] [--kit-digest D] [--reject] [--reason R]``: the controller approves (or rejects) the
  records Build submitted for the request's kit directly, without a release (demo has no certified candidate).

The Console URL and every stack output come from the live-state register; the test users and their secret files
are demo.toml ``[demo_acceptance.users]``, and each password is read from ``.local-secrets/`` (git-ignored), never the
owner's account. Tokens stay in memory. ``--visible`` shows the browser. Console answers pass through unchanged;
nothing is retried. The Console hook-up commands (prepare, approve, the C2-self-approval re-approve) are gone (2.K).
"""

from __future__ import annotations

import argparse
import base64
import hashlib
import json
import secrets
import sys
import urllib.parse
from datetime import UTC, datetime
from pathlib import Path

from aigp.control_plane.gateway.mcp import mcp_endpoint_url

if not __package__:  # run as a script (python apps/console/infra/tools/<tool>.py): import the package from the root
    sys.path.insert(0, str(Path(__file__).resolve().parents[4]))

from apps.console.infra.tools import demo_acceptance as acceptance

ROOT = Path(__file__).resolve().parents[4]
TEMPLATE = Path(__file__).with_name("demo-aws-config.template")
# C2-personas: routes a console-operator may never call (admin, build, control and governance).
FORBIDDEN = ("/v1/admin/users", "/v1/admin/settings", "/v1/build/systems", "/v1/control/profiles",
             "/v1/enterprise/governance")


runner, live_state = acceptance.runner, acceptance.sibling_tool("live_state")


def _hub_layers(desk) -> dict:
    status, layers, _ = desk.call("controller", "GET", "/v1/control/layers?scope_ref=hub")
    if status != 200:
        raise runner.Refused(f"GET /v1/control/layers?scope_ref=hub answered {status}: {json.dumps(layers)[:400]}")
    return layers


def seed_hub(desk, register, edition: str, environment: str) -> dict:
    """Save the seed as the next hub control-set version (ControlSetStore signs and audits it); record the head."""
    seed = live_state.control_seed()
    body = seed.seed_save(_hub_layers(desk), edition, environment)
    status, saved, _ = desk.call("controller", "POST", "/v1/control/control-sets", body)
    if status >= 300:
        raise runner.Refused(f"POST /v1/control/control-sets answered {status}: {json.dumps(saved)[:4000]}")
    register.record("control_set_heads", "hub", live_state.ControlSetHeadRecord, scope_ref="hub",
                    version=saved["version"], digest=saved["digest"], controls=body["controls"])
    return {"hub": f"hub@{saved['version']}", "digest": saved["digest"], "fields": len(body["controls"])}


def hub_head_document(desk, register) -> dict:
    """The hub document of the hub control-set head's in-effect values, with its ``source`` version and digest; the
    head is also recorded in the register (the deploy reads use it)."""
    layers = _hub_layers(desk)
    controls = {item["field"]: item["in_effect"] for item in layers["fields"] if item.get("in_effect") is not None}
    if layers.get("hub") is None or not live_state.control_seed().seeded(controls):
        raise runner.Refused("the hub control set is not seeded yet: run demo_console.py seed-hub first")
    record = layers["hub"]
    register.record("control_set_heads", "hub", live_state.ControlSetHeadRecord, scope_ref="hub",
                    version=record["version"], digest=record["digest"], controls=controls)
    return {**live_state.control_seed().hub_document(controls),
            "source": {"version": record["version"], "digest": record["digest"]}}


def aws_config(config: dict, template: Path = TEMPLATE) -> str:
    """Render the AWS config file text with the live-check role, its ARN and the Region from the environment data."""
    name = config["live_runner"]["live_check_role"]
    return template.read_text(encoding="utf-8").format(role_arn=f"arn:aws:iam::{config['account']}:role/{name}",
                                                       role=name, region=config["region"])


def console(config: dict, register, *, visible: bool = False, root: Path = ROOT, send=acceptance.http_send):
    """Return a Console client that signs in the demo test users from the register's Console URL."""
    url = register.require(f"stacks.{config['stacks']['console']}.outputs.ConsoleUrl").rstrip("/")
    sign_in = lambda *args: acceptance.browser_token(*args, headless=not visible)  # noqa: E731
    return acceptance.Console(url, acceptance.Tokens(config["demo_acceptance"]["users"], url, root=root,
                                                     sign_in=sign_in), send=send)


def release(config: dict, desk, request: dict, *, stage: str | None = None, release_ref: str | None = None,
            candidate_ref: str | None = None, conformance_report_digest: str | None = None) -> dict:
    """Control's release path as the scripted users (DR39). Without ``stage``: the builder submits the release of the
    request's first-stage records (``build:nominate``), then the controller, a second person, approves the evidence and
    the release (``control:activate``), which approves those records in the stage registry. With ``stage``: the
    controller approves that promoted stage's copied records (a request recorded before 2.K removed ``aigp promote``)."""
    from aigp_delivery.deployment.hookup_kit import REGISTRY_RECORD_IDS, HookupKit

    records = request["inputs"].get(REGISTRY_RECORD_IDS)
    if not records:
        raise runner.Refused(f"the request names no {REGISTRY_RECORD_IDS}; run the hook-up request first")

    def answer(status, view, what):
        if status not in (200, 201):
            raise runner.Refused(f"{what} answered {status}: {json.dumps(view)[:4000]}")
        return view

    def path(ref, step):
        return f"/v1/control/releases/{urllib.parse.quote(ref, safe='')}/{step}"

    scope = live_state.hub_value(config, "scope_ref")
    if stage is not None:
        if not release_ref:
            raise runner.Refused("a stage approval names the approved release: --release-ref")
        status, listed, _ = desk.call("controller", "GET", f"/v1/control/releases?scope_ref={urllib.parse.quote(scope)}")
        current = next((item for item in answer(status, listed, "list releases") if item["release_ref"] == release_ref),
                       None)
        if current is None:
            raise runner.Refused(f"no release {release_ref} in {scope}")
        return answer(*desk.call("controller", "POST", path(release_ref, f"stages/{stage}/approve"),
                                 {"expected_version": current["version"], "registry_record_ids": records})[:2],
                      f"approve the {stage} records")
    if not candidate_ref or not conformance_report_digest:
        raise runner.Refused("a release names its certified Build candidate: --candidate-ref and "
                             "--conformance-report-digest")
    envelope = json.loads(base64.b64decode(request["kit_envelope"]))
    kit = HookupKit.model_validate_json(base64.b64decode(envelope["payload"]))
    view = answer(*desk.call("builder", "POST", "/v1/control/releases", {
        "candidate_ref": candidate_ref, "kit_digest": kit.digest, "conformance_report_digest": conformance_report_digest,
        "control_scope_ref": scope, "stage": request["stage"], "registry_record_ids": records})[:2], "submit")
    for step in ("evidence/approve", "approve"):
        view = answer(*desk.call("controller", "POST", path(view["release_ref"], step),
                                 {"expected_version": view["version"]})[:2], step)
    return view


def approve_records(config: dict, desk, request: dict, *, stage: str | None = None, kit_digest: str | None = None,
                    reject: bool = False, reason: str = "demo registry flow") -> dict:
    """The controller decides on the request's Build-submitted records without a release
    (``POST /v1/control/registry/records/approve|reject``); the Console refuses another kit's or a non-pending record."""
    from aigp_delivery.deployment.hookup_kit import REGISTRY_RECORD_IDS, HookupKit

    records = request["inputs"].get(REGISTRY_RECORD_IDS)
    if not records:
        raise runner.Refused(f"the request names no {REGISTRY_RECORD_IDS}; run the hook-up request first")
    envelope = json.loads(base64.b64decode(request["kit_envelope"]))
    digest = HookupKit.model_validate_json(base64.b64decode(envelope["payload"])).digest
    if kit_digest not in (None, digest):
        raise runner.Refused(f"--kit-digest {kit_digest} is not the request's kit {digest}")
    status, view, _ = desk.call("controller", "POST", f"/v1/control/registry/records/{'reject' if reject else 'approve'}",
                                {"control_scope_ref": live_state.hub_value(config, "scope_ref"),
                                 "stage": stage or request["stage"], "kit_digest": digest,
                                 "registry_record_ids": records, "reason": reason})
    if status != 200:
        raise runner.Refused(f"registry records answered {status}: {json.dumps(view)[:4000]}")
    return view


# --- batch-1 live checks ------------------------------------------------------------------------------------

def claims(token: str) -> dict:
    """Return the authorization claims of a JWT without verifying it (evidence only)."""
    body = token.split(".")[1]
    found = json.loads(base64.urlsafe_b64decode(body + "=" * (-len(body) % 4)))
    return {key: found.get(key) for key in ("client_id", "token_use", "scope", "cognito:groups", "exp", "iss")}


def gateway_call(url: str, token: str | None, send=acceptance.http_send) -> dict:
    """Send one MCP tools/list call to the Gateway's MCP route and return its status, body excerpt and request id.
    ``url`` is the GatewayUrl output, which names no route: its root answers 200 UnknownOperationException."""
    url = mcp_endpoint_url(url)
    headers = {"Content-Type": "application/json", "Accept": "application/json, text/event-stream"}
    if token:
        headers["Authorization"] = f"Bearer {token}"
    status, body, response = send("POST", url, headers, {"jsonrpc": "2.0", "id": 1, "method": "tools/list"})
    return {"status": status, "body": json.dumps(body)[:300], "x-amzn-requestid": response.get("x-amzn-requestid")}


def auth_verdict(no_token: int, other_client: int | None) -> str:
    """B1-auth: no token is 401 and another pool client's token is refused (no other token: BLOCKED)."""
    if no_token != 401:
        return "FAIL"
    if other_client is None:
        return "BLOCKED"
    return "PASS" if other_client in (401, 403) else "FAIL"


def persona_row(desk, who: str, groups: list[str], role_actions: dict) -> tuple[bool, dict]:
    """C2-personas: the session's actions are roles.json's for the user's groups, its roles and sections the API's
    own session_visibility of them, and every forbidden route answers 403."""
    from aigp_console_api.enterprise import session_visibility

    actions = sorted({action for group in groups for action in role_actions.get(group, ())})
    roles, sections = session_visibility(set(actions))
    status, session, _ = desk.call(who, "GET", "/v1/session")
    row = {"groups": groups, "session_status": status, "console_roles": session.get("console_roles"),
           "visible_sections": session.get("visible_sections"), "subject": session.get("subject"),
           "actions_match_roles_json": session.get("actions") == actions, "forbidden": {}}
    ok = status == 200 and row["actions_match_roles_json"] and list(row["console_roles"] or []) == list(roles) \
        and list(row["visible_sections"] or []) == list(sections)
    for path in FORBIDDEN:
        code, view, _ = desk.call(who, "GET", path)
        row["forbidden"][path] = {"status": code, "detail": str(view.get("detail"))[:120]}
        ok &= code == 403
    return ok, row


def other_client_token(domain: str, client_id: str, redirect_uri: str, user: tuple[str, str], *, visible=False):
    """Authorization code + PKCE on another pool client; the redirect is caught in the browser, never served."""
    import httpx
    from playwright.sync_api import sync_playwright

    verifier = secrets.token_urlsafe(48)
    challenge = base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest()).rstrip(b"=").decode()
    url = domain + "/oauth2/authorize?" + urllib.parse.urlencode({
        "response_type": "code", "client_id": client_id, "redirect_uri": redirect_uri, "scope": "openid email",
        "code_challenge": challenge, "code_challenge_method": "S256", "state": secrets.token_hex(8)})
    caught: dict = {}
    with sync_playwright() as playwright:
        browser = playwright.chromium.launch(headless=not visible, channel="chrome")
        context = browser.new_context()
        context.on("request", lambda item: item.url.startswith(redirect_uri) and caught.setdefault("url", item.url))
        page = context.new_page()
        page.goto(url)
        acceptance.sign_in_form(page, *user)
        for _ in range(60):
            if "url" in caught:
                break
            page.wait_for_timeout(1000)
        browser.close()
    query = urllib.parse.parse_qs(urllib.parse.urlparse(caught.get("url", "")).query)
    if "code" not in query:
        return None, {"error": query.get("error") or "no redirect to the client callback"}
    response = httpx.post(domain + "/oauth2/token", timeout=30, data={
        "grant_type": "authorization_code", "client_id": client_id, "code": query["code"][0],
        "redirect_uri": redirect_uri, "code_verifier": verifier})
    if response.status_code != 200:
        return None, {"token_exchange_status": response.status_code, "body": response.text[:200]}
    return response.json()["access_token"], {"token_exchange_status": 200}


def check_receipt(check: str, result: str, summary: str, evidence: dict) -> dict:
    """One batch check receipt (schema: check_receipt.schema.json; the X-8 milestone reads it)."""
    return {"check": check, "result": result, "summary": summary, "evidence": evidence,
            "at": datetime.now(UTC).isoformat()}


def live_checks(config: dict, register, desk, session, args) -> list[dict]:
    """Run the batch-1 B1-auth and C2-personas checks; write one receipt each."""
    out = ROOT / config["live_runner"]["receipts_dir"] / config["environment"] / "checks"
    role_actions = json.loads((ROOT / "apps/console/infra/config/roles.json").read_text("utf-8"))["role_actions"]
    gateway = register.require(f"stacks.{config['stacks']['gateway_foundation']}.outputs.GatewayUrl")
    tokens, receipts = desk.tokens, []

    def write(check, result, summary, evidence):
        receipts.append(runner.write_check_receipt(out / f"{check}.json", check_receipt(check, result, summary, evidence)))
        print(check, result, "|", summary, flush=True)

    evidence = {"no_token": gateway_call(gateway, None), "allowed_client": gateway_call(gateway, tokens("operator"))}
    other = None
    if args.other_client_id:
        user = config["demo_acceptance"]["users"]["operator"]
        password = (ROOT / user["secret"]).read_text("utf-8").strip()
        other, evidence["other_client_sign_in"] = other_client_token(
            config["identity"]["ExternalLoginOrigin"], args.other_client_id, args.other_redirect_uri,
            (user["username"], password), visible=args.visible)
    if other:
        evidence["other_client"] = {**gateway_call(gateway, other), "claims": claims(other)}
    verdict = auth_verdict(evidence["no_token"]["status"], evidence["other_client"]["status"] if other else None)
    write("B1-auth", verdict, f"no token -> {evidence['no_token']['status']}; other client -> "
          f"{evidence['other_client']['status'] if other else 'not obtained'}", evidence)
    rows, ok = {}, True
    for who in ("operator", "preparer"):
        passed, rows[who] = persona_row(desk, who, claims(tokens(who))["cognito:groups"] or [], role_actions)
        ok &= passed
    write("C2-personas", "PASS" if ok else "FAIL", "sessions match roles.json and session_visibility; forbidden "
          "routes 403" if ok else "see evidence", rows)
    return receipts


def main(argv=None, *, session_factory=None) -> int:
    """Parse the command line and run one demo Console action; return the exit code."""
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("command", choices=["aws-config", "seed-hub", "hub-publish", "live-checks", "release",
                                            "approve-records"])
    parser.add_argument("--environment", required=True, help="Environment data file apps/console/infra/config/<name>.toml")
    parser.add_argument("--edition", choices=["demo", "production"],
                        help="seed-hub: the seed's edition (default: production/hardening.toml mode)")
    parser.add_argument("--canary", action=argparse.BooleanOptionalAction, default=None,
                        help="hub-publish: one Try-the-agent call after the publish (default: on)")
    parser.add_argument("--other-client-id", help="live-checks B1-auth: another client of the shared pool")
    parser.add_argument("--other-redirect-uri", help="live-checks B1-auth: that client's callback URL")
    parser.add_argument("--visible", action="store_true", help="show the browser while a test user signs in")
    parser.add_argument("--request", type=Path, help="release, approve-records: the hook-up request (default: the newest prepared one; "
                        "approve-records --stage S: S's newest)")
    parser.add_argument("--stage", help="release: approve this promoted stage's copied records (needs --release-ref); "
                                        "approve-records: the stage registry (default: the request's stage)")
    parser.add_argument("--kit-digest", help="approve-records: refuse unless the request's kit has this digest")
    parser.add_argument("--reject", action="store_true", help="approve-records: reject instead of approve")
    parser.add_argument("--reason", default="demo registry flow", help="approve-records: the audit reason")
    parser.add_argument("--release-ref", help="release --stage: the approved release")
    parser.add_argument("--candidate-ref", help="release: the certified Build candidate")
    parser.add_argument("--conformance-report-digest", help="release: the candidate's conformance report digest")
    args = parser.parse_args(argv)
    config = live_state.environment_config(args.environment)
    if args.command == "aws-config":
        print(aws_config(config), end="")
        return 0
    register = live_state.Register.for_environment(args.environment)
    desk = console(config, register, visible=args.visible)
    flagged = False
    try:
        if args.command == "seed-hub":
            from aigp_console_api.demo_mode import hardening_mode

            view = seed_hub(desk, register, args.edition or hardening_mode(), config["environment"])
        elif args.command == "release":
            path = args.request or acceptance.LiveState(None, config).hookup_request()
            view = release(config, desk, json.loads(path.read_text("utf-8")), stage=args.stage,
                           release_ref=args.release_ref, candidate_ref=args.candidate_ref,
                           conformance_report_digest=args.conformance_report_digest)
        elif args.command == "approve-records":  # --stage S: S's own request, so its record IDs are S's
            path = args.request or acceptance.LiveState(None, config).hookup_request(args.stage)
            view = approve_records(config, desk, json.loads(path.read_text("utf-8")), stage=args.stage,
                                   kit_digest=args.kit_digest, reject=args.reject, reason=args.reason)
        else:
            import boto3

            session = (session_factory or boto3.Session)(region_name=config["region"])
            runner.install_guards(session, config)
            if args.command == "hub-publish":
                view = acceptance.hub_publisher(session, config, desk.tokens)(
                    hub_head_document(desk, register))
                if args.canary is not False:
                    line = acceptance.canary(session, config, desk)
                    print(line, file=sys.stderr)
                    view, flagged = {**view, "canary": line}, not line.startswith("CANARY PASS")
            else:
                view = {"receipts": [item["check"] for item in live_checks(config, register, desk, session, args)]}
    except (runner.Refused, live_state.LiveStateError) as refused:
        print(f"STOP: {refused}", file=sys.stderr)
        return 2
    print(json.dumps(view, sort_keys=True, default=str)[:4000])
    return 1 if flagged else 0


if __name__ == "__main__":
    raise SystemExit(main())
