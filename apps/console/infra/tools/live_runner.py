"""demo live runner (plan X-2 PR 3): preflight, lease, batch lock, receipts, await_data and guards.

Every demo live check runs through this library (F10, G16, G17, G19):

- ``doctor`` runs first, before any AWS call: the AWS config names the live-check profile, its source
  (credential_process) resolves and, when the owner's local credential hints name one, its session outlives the run, and the local files the batch's tools need (the kit sibling at its pinned
  commit, a bundle built from HEAD, Playwright, the release public key) are there; each failure names its fix.
- ``preflight`` prints each check and why it failed: the caller is the demo live-check role (never Admin),
  the account and Region, credentials outliving the slot, free disk, DNS, tool versions, a clean checkout
  and the X-11 live drift check (identity_snapshot.py drift).
- ``Lease`` is one DynamoDB conditional put per slot, so a second runner is refused.
- ``install_guards`` refuses, before the request is sent, a Cognito ``DeleteGroup`` outside ``spoke-*`` and
  any account-wide call without an approved row in the account settings ledger.

AWS errors pass through unchanged; only the runner's own refusals carry a reason and a docs link.
"""
from __future__ import annotations

import argparse
import contextlib
import functools
import hashlib
import json
import os
import re
import shlex
import shutil
import socket
import subprocess
import sys
import tempfile
import threading
import time
import tomllib
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from pathlib import Path, PurePosixPath
from typing import Any, Protocol

from aigp.shared.aws import sdk_config
from aigp_console_api.providers.aws.cognito import require_pre_token_attributes

if not __package__:  # run as a script (python apps/console/infra/tools/<tool>.py): import the package from the root
    sys.path.insert(0, str(Path(__file__).resolve().parents[4]))

from apps.console.infra.tools import sibling_tool

CLIENT_CONFIG = sdk_config(connect_timeout=5, read_timeout=15, max_attempts=3)
ROOT = Path(__file__).resolve().parents[4]
DOCS = "apps/console/docs/demo-owner-bootstrap.md#live-runner"
# botocore renews these before they expire: a role profile (role_arn), credential_process and IAM Identity Center.
# A chained role session lasts at most 1 h (IAM role chaining), shorter than a slot, so only renewal outlives it.
RENEWING_METHODS = frozenset({"assume-role", "custom-process", "sso"})
# Account-wide operations (IAM action names). Each must have a ledger row; a test keeps this list covered.
ACCOUNT_WIDE_OPERATIONS = frozenset({
    "logs:PutResourcePolicy", "xray:UpdateTraceSegmentDestination", "xray:UpdateIndexingRule",
    "ce:UpdateCostAllocationTagsStatus", "access-analyzer:CreateAnalyzer", "access-analyzer:DeleteAnalyzer",
    "bedrock:PutModelInvocationLoggingConfiguration", "bedrock:DeleteModelInvocationLoggingConfiguration",
})
# Keys removed wherever they appear, and value patterns replaced, before a receipt is written (G17).
REDACTED_KEYS = re.compile(r"(?i)^(authorization|id_token|access_token|refresh_token|password|secret.*|.*secret|"
                           r"x-amz-security-token|session_token|aws_secret_access_key)$")
REDACTED_VALUES = (
    re.compile(r"(?i)bearer\s+[A-Za-z0-9._~+/=-]+"),
    re.compile(r"eyJ[A-Za-z0-9_-]+\.[A-Za-z0-9_-]+\.[A-Za-z0-9_-]+"),  # JWT
    re.compile(r"\b(?:AKIA|ASIA)[A-Z0-9]{16}\b"),
    re.compile(r"(?i)aws_secret_access_key\s*[=:]\s*\S+"),
    re.compile(r"[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}"),
)


class Refused(RuntimeError):
    """An AIGP refusal: a short reason and the docs link (G17). AWS errors never become one."""

    def __init__(self, reason: str):
        super().__init__(f"{reason} (see {DOCS})")


class Clock(Protocol):
    def now(self) -> datetime: ...

    def sleep(self, seconds: float) -> None: ...


class SystemClock:
    def now(self) -> datetime:
        return datetime.now(UTC)

    def sleep(self, seconds: float) -> None:
        import time
        time.sleep(seconds)


def use_cases_tool():
    from apps.console.infra.tools import use_cases

    return use_cases


def environments_tool():
    from apps.console.infra.tools import environments

    return environments


def load_config(environment: str, path: Path | None = None) -> dict:
    """Environment ``environment``'s data (environments.py; ``path`` overrides its file), checked for the runner."""
    config = use_cases_tool().derive(environments_tool().load(environment, path))
    runner = config.get("live_runner")
    required = {"live_check_role", "lease_table", "evidence_bucket", "receipts_dir", "slot_minutes", "lease_minutes",
                "min_free_disk_gb", "dns_hosts", "drift_tool", "identity_snapshot", "deletable_group_prefix", "scripted_user_prefix",
                "tools", "deadlines_seconds", "doctor", "credential_timeout_seconds"}
    if not isinstance(runner, dict) or required - set(runner):
        raise ValueError(f"{config['environment']}.toml [live_runner] lacks {sorted(required - set(runner or {}))}")
    for row in config.get("account_settings", []):
        if {"setting", "operations", "before", "approval", "x9_action"} - set(row) or not row["x9_action"]:
            raise ValueError(f"Account settings ledger row {row.get('setting')!r} is incomplete")
    return config


# --- Preflight (F10.1) -------------------------------------------------------------------------------

@dataclass(frozen=True)
class Check:
    name: str
    ok: bool
    detail: str


def _version(text: str) -> tuple[int, ...]:
    match = re.search(r"\d+(?:\.\d+)+", text)
    return tuple(int(part) for part in match.group(0).split(".")) if match else ()


def preflight(config: dict, *, identity: dict, region: str, credential_expiry: datetime | None, clock: Clock,
              credential_method: str = "",
              run: Callable[..., subprocess.CompletedProcess] = subprocess.run,
              resolve: Callable[[str], Any] = lambda host: socket.getaddrinfo(host, 443),
              disk_free: Callable[[Path], int] = lambda path: shutil.disk_usage(path).free,
              root: Path = ROOT, environment: str | None = None, deploys: bool = True) -> list[Check]:
    """Run every live preflight check; never stops at the first failure, so the report is complete. ``deploys``
    False (a read-only command): the round check is reported, never refused, since nothing pinned is deployed."""
    runner, checks = config["live_runner"], []
    environment = environment or config["environment"]
    arn = identity.get("Arn", "")
    role = re.fullmatch(r"arn:aws:sts::(\d{12}):assumed-role/([^/]+)/.+", arn)
    if role and "admin" in role.group(2).lower():
        checks.append(Check("caller", False, f"{arn} is an Admin role; live checks never run as Admin (G16)"))
    elif not role or role.group(2) != runner["live_check_role"]:
        checks.append(Check("caller", False, f"{arn or 'no caller'} is not the assumed role {runner['live_check_role']}; "
                                             "assume it directly (apps/console/docs/demo-owner-bootstrap.md)"))
    else:
        checks.append(Check("caller", True, arn))
    account_ok = identity.get("Account") == config["account"]
    checks.append(Check("account", account_ok, f"caller account {identity.get('Account')}, demo is {config['account']}"))
    checks.append(Check("region", region == config["region"], f"session Region {region}, demo is {config['region']}"))
    slot_end = clock.now() + timedelta(minutes=runner["slot_minutes"])
    if credential_method in RENEWING_METHODS:
        # shortcut: an assume-role profile lasts only as long as its source; the runbook requires a renewing
        # source (credential_process or SSO). Check the source's own end if a static source ever bites.
        checks.append(Check("credentials", True, f"{credential_method} credentials; botocore renews them before expiry"))
    elif credential_expiry is None:
        checks.append(Check("credentials", False, "credential expiry is unknown; use the aigp-demo-live-check role profile "
                                                  "(apps/console/docs/demo-owner-bootstrap.md#credentials)"))
    else:
        checks.append(Check("credentials", credential_expiry > slot_end,
                            f"credentials expire {credential_expiry.isoformat()}, the slot ends {slot_end.isoformat()}"))
    free_gb = disk_free(root) / 1024 ** 3
    checks.append(Check("disk", free_gb >= runner["min_free_disk_gb"],
                        f"{free_gb:.1f} GB free, {runner['min_free_disk_gb']} GB needed"))
    unresolved = []
    for host in runner["dns_hosts"]:
        try:
            resolve(host)
        except OSError as error:
            unresolved.append(f"{host} ({error})")
    checks.append(Check("dns", not unresolved, "unresolved: " + ", ".join(unresolved) if unresolved
                        else f"{len(runner['dns_hosts'])} endpoints resolve"))
    for tool, minimum in runner["tools"].items():
        found = shutil.which(tool) is not None and run([tool, "--version"], capture_output=True, text=True, check=False)
        version = _version(found.stdout) if found and found.returncode == 0 else ()
        checks.append(Check(f"tool:{tool}", bool(version) and version >= _version(minimum),
                            f"{tool} {'.'.join(map(str, version)) or 'missing'}, needs {minimum} or later"))
    status = run(["git", "status", "--porcelain"], cwd=root, capture_output=True, text=True, check=False)
    locked = (root / ".git/index.lock").exists()
    clean = status.returncode == 0 and not status.stdout.strip() and not locked
    checks.append(Check("single-writer", clean, "clean checkout, no git lock" if clean else
                        "another writer: the checkout has changes or .git/index.lock exists; use a fresh clone"))
    # The live-state register: the round (read-only), kms-unmapped and tag-policy checks read it.
    from apps.console.infra.tools import live_state

    register = live_state.Register(root / runner["receipts_dir"] / environment / "live-state.json", environment)
    try:
        state = register.load()
        refusals, warnings = live_state.unmapped_key_refusals(state, clock.now()), live_state.key_warnings(state)
    except live_state.LiveStateError as error:
        state, refusals, warnings = None, [str(error)], []
    pinned = round_check(config, root=root, run=run)
    if not deploys and not pinned.ok:
        # A read-only command checks the live release: it runs on a moved HEAD only while that is the pinned one.
        differs = deployed_differs(config, state, root=root, console=live_state.CONSOLE_ARTIFACT)
        pinned = Check("round", not differs, f"report only, this command deploys nothing: {pinned.detail}"
                       if not differs else f"{pinned.detail}; and the deployed code is not the pinned bundle's "
                       f"({'; '.join(differs)}), so this check would test neither release")
    checks.append(pinned)
    # X-11 drift: the live pool against the committed snapshot. Exit 0 with an empty blocking list is the only pass.
    drift = root / runner["drift_tool"]
    if not drift.is_file():
        checks.append(Check("x11-drift", False, f"{runner['drift_tool']} is missing; X-11 must merge first"))
    else:
        result = run(["uv", "run", "--no-sync", "python", "-m", runner["drift_tool"].removesuffix(".py").replace("/", "."), "drift", "--environment", environment,
                      "--account", config["account"], "--region", config["region"]],  # the pool: the live-state register's
                     cwd=root, capture_output=True, text=True, check=False)
        try:
            found = json.loads(result.stdout) if result.returncode == 0 else None
        except json.JSONDecodeError:
            found = None
        if not isinstance(found, dict) or found.get("blocking") != []:
            tail = (result.stderr or result.stdout or "").strip()[-300:]
            checks.append(Check("x11-drift", False, f"pool drift or drift check failed (exit {result.returncode}): {tail}"))
        else:
            checks.append(Check("x11-drift", True, "shared pool matches the X-11 snapshot; report-only drift: "
                                + (", ".join(found.get("report_only", [])) or "none")))
    # Every Enabled customer managed key has a kms-access-matrix row (live_state.py refresh records the inventory).
    owned = [key for key in (state.kms_keys.values() if state else ()) if key.owner == "aigp"]
    checks.append(Check("kms-unmapped", not refusals, "; ".join(refusals) or "; ".join(
        [f"{len(owned)} AIGP keys, each mapped or being deleted; {len(state.kms_keys) - len(owned)} other keys "
         "report-only", *(f"WARN {item}" for item in warnings)])))
    # Every AIGP resource changed since the tag policy's enforced_from carries the required tags (refresh records it).
    tag_refusals = live_state.tag_refusals(state, clock.now()) if state else ["no live-state register"]
    tag_warnings = live_state.tag_warnings(state) if state and not tag_refusals else []
    checks.append(Check("tag-policy", not tag_refusals, "; ".join(tag_refusals) or "; ".join(
        [f"{len(state.tags)} AIGP resources; no new one lacks a required tag; {len(tag_warnings)} older gaps "
         "report-only", *(f"WARN {item}" for item in tag_warnings)])))
    return checks


def report(checks: list[Check], stream=None) -> None:
    stream = stream or sys.stdout
    for check in checks:
        print(f"{'PASS' if check.ok else 'FAIL'} {check.name}: {check.detail}", file=stream, flush=True)
    failed = [check.name for check in checks if not check.ok]
    if failed:
        raise Refused(f"preflight failed: {', '.join(failed)}")


# --- Doctor: local posture before any AWS call ------------------------------------------------------------

# The owner's local hints file (demo.toml [live_runner.doctor] credential_hints, git-ignored) may set only these keys:
# the credential_process program they apply to, the command that renews its session, the error words that mean the
# session lapsed, and a Netscape cookie file plus cookie name whose expiry must outlive the run.
HINT_KEYS = frozenset({"process", "renew", "error_patterns", "session_file", "session_cookie"})
GENERIC_RENEW = "renew your SSO or credential_process session (for example: aws sso login)"


def credential_hints(config: dict, root: Path = ROOT) -> dict:
    """The owner's credential hints, or {} when the file is absent (then only the generic checks run). An unknown key
    or a session file without its cookie name is refused, so a typo cannot silently turn a check off."""
    path = root / config["live_runner"]["doctor"]["credential_hints"]
    if not path.is_file():
        return {}
    hints = tomllib.loads(path.read_text(encoding="utf-8"))
    unknown = set(hints) - HINT_KEYS
    if unknown or ("session_file" in hints) != ("session_cookie" in hints) or not all(
            isinstance(item, str) for item in hints.get("error_patterns", [])):
        raise ValueError(f"{path}: allowed keys are {sorted(HINT_KEYS)} (error_patterns a list of strings, "
                         f"session_file with session_cookie); found {sorted(hints)}")
    return hints


def renew_fix(hints: dict) -> str:
    return f"run {hints['renew']}" if hints.get("renew") else GENERIC_RENEW


def rebuild_command(config: dict) -> str:
    return (f"uv run --no-sync python apps/console/infra/tools/build_bundle.py --rebuild --environment "
            f"{config['environment']} (the signed SDK candidate "
            "and the bundle at HEAD; host.py up, round and stack-step run it themselves on a stale pin; only web "
            "assets changed: --web-only)")


def build_bundle_tool():
    return sibling_tool("build_bundle")


def bundle_check(config: dict, *, root: Path = ROOT, run: Callable[..., Any] = subprocess.run) -> Check:
    """build/console/bundle.json is fresh at HEAD by the build_bundle rule (T1.2): host.py up refuses a stale one."""
    path = Path(config["live_runner"]["doctor"]["bundle"]) / "bundle.json"
    head = run(["git", "rev-parse", "HEAD"], cwd=root, capture_output=True, text=True, check=False).stdout.strip()
    try:
        manifest = json.loads((root / path).read_text(encoding="utf-8"))
        built = manifest["source_revision"]
    except (OSError, ValueError, KeyError, TypeError):
        return Check("bundle", False, f"no readable {path}; build the bundle: {rebuild_command(config)}")
    build_bundle = build_bundle_tool()
    stale = build_bundle.stale_components(manifest, root=root, run=run)
    if stale:
        return Check("bundle", False, f"{path}: " + "; ".join(f"{name}: {why}" for name, why in stale.items())
                     + f"; it was built from {built[:12]}, the checkout is at {head[:12]}; "
                     f"rebuild the bundle: {rebuild_command(config)}")
    built_at = f"was built from HEAD {head[:12]}" if built == head else \
        f"was built from {built[:12]}; no component's sources changed up to HEAD {head[:12]}"
    candidate = root / path.parent / build_bundle.SIGNED_MANIFEST
    if candidate.is_file():  # signed-candidate bundles copy the candidate manifest; published releases pin a version
        try:
            sdk = build_bundle.require_fresh_sdk_candidate(candidate, root=root, run=run)
        except build_bundle.StaleSdkCandidate as stale:
            return Check("bundle", False, str(stale))
        return Check("bundle", True, f"{path} {built_at}; its SDK candidate {sdk[:12]} has the SDK sources of HEAD")
    return Check("bundle", True, f"{path} {built_at}")


# The step templates a round deploys (demo.toml stack_steps); the kit is checked by the values they read (kit_check).
ROUND_TEMPLATE_PATHS = ("apps/console/infra/templates",)


def planned_digest(path: Path, environment: str | None = None, **sources: Path) -> str:
    """The digest of a template as host.py plans it for ``environment`` (load_planned_template: its catalog-rendered
    policies and its Environment parameter filled), rendered with the catalogs ``sources`` names (iam_render.SOURCES)."""
    host = sibling_tool("host")
    return hashlib.sha256(host.canonical(host.load_planned_template(path, environment, **sources))).hexdigest()


def catalog_paths() -> list[str]:
    """The catalogs iam_render renders templates with (iam_render.SOURCES), relative to the repository root."""
    render = sibling_tool("iam_render")
    return [path.relative_to(render.ROOT).as_posix() for path in render.SOURCES.values()]


def revision_tree(revision: str, scratch: Path, *, root: Path, run: Callable[..., Any]) -> dict[str, Path]:
    """The catalogs iam_render reads, as they are at ``revision``, written under ``scratch``; returns the
    iam_render.SOURCES keywords pointing into it. A catalog absent at ``revision`` stays absent (a render that
    needs it fails)."""
    relative = dict(zip(sibling_tool("iam_render").SOURCES, catalog_paths(), strict=True))
    listed = run(["git", "ls-tree", "-r", "-z", "--name-only", revision, "--", *relative.values()], cwd=root,
                 capture_output=True, check=False)
    if listed.returncode != 0:
        raise ValueError(f"the catalogs are not readable at {revision}")
    for name in filter(None, listed.stdout.decode().split("\0")):
        shown = run(["git", "show", f"{revision}:{name}"], cwd=root, capture_output=True, check=False)
        if shown.returncode != 0:
            raise ValueError(f"{name} is not readable at {revision}")
        (scratch / name).parent.mkdir(parents=True, exist_ok=True)
        (scratch / name).write_bytes(shown.stdout)
    return {name: scratch / path for name, path in relative.items()}


def planned_templates_moved(pinned: str, paths: list[str], *, root: Path, run: Callable[..., Any],
                            planned: Callable[..., str]) -> list[str]:
    """The templates of ``paths`` whose planned form at HEAD differs from ``pinned``'s, each side rendered with its
    own revision's catalogs (a catalog-only change that renders differently moves the template; a text change that
    renders the same deploys nothing new). Missing, unreadable or unrenderable on either side counts as moved
    (fail closed)."""
    with tempfile.TemporaryDirectory() as scratch:
        revisions = (pinned, "HEAD")
        try:
            sources = [revision_tree(revision, Path(scratch) / str(index), root=root, run=run)
                       for index, revision in enumerate(revisions)]
        except Exception:  # noqa: BLE001 - no catalogs to plan with, cannot call any template unchanged
            return list(paths)
        moved = []
        for number, path in enumerate(paths):
            try:
                digests = set()
                for index, revision in enumerate(revisions):
                    shown = run(["git", "show", f"{revision}:{path}"], cwd=root, capture_output=True, check=False)
                    if shown.returncode != 0:
                        raise ValueError(f"{path} is not readable at {revision}")
                    # the name picks its IAM grants
                    file = Path(scratch) / f"template-{number}-{index}" / PurePosixPath(path).name
                    file.parent.mkdir()
                    file.write_bytes(shown.stdout)
                    digests.add(planned(file, **sources[index]))
            except Exception:  # noqa: BLE001 - cannot plan it, cannot call it unchanged
                moved.append(path)
                continue
            if len(digests) != 1:
                moved.append(path)
        return moved


def round_check(config: dict, *, root: Path = ROOT, run: Callable[..., Any] = subprocess.run,
                planned: Callable[..., str] = planned_digest) -> Check:
    """T1.1: a round deploys the release bundle.json names (its source_revision). A live step refuses when HEAD
    differs from it in a path the round deploys: a component's sources (build_bundle's rule) or a step template's
    planned form (``planned``: a rendered digest; a render-identical text change moves nothing)."""
    path = Path(config["live_runner"]["doctor"]["bundle"]) / "bundle.json"
    head = run(["git", "rev-parse", "HEAD"], cwd=root, capture_output=True, text=True, check=False).stdout.strip()
    try:
        manifest = json.loads((root / path).read_text(encoding="utf-8"))
        pinned = manifest["source_revision"]
    except (OSError, ValueError, KeyError, TypeError):
        return Check("round", False, f"no readable {path}, so no round revision; build the bundle: "
                                     f"{rebuild_command(config)}")
    build_bundle = build_bundle_tool()
    moved = build_bundle.stale_components(manifest, root=root, run=run)
    templates = build_bundle.changed_paths(pinned, ROUND_TEMPLATE_PATHS, root=root, run=run)
    if templates is not None and build_bundle.changed_paths(pinned, catalog_paths(), root=root, run=run) != []:
        # a catalog moved (or cannot be compared): any template may render differently, so plan every one
        listed = run(["git", "ls-tree", "-r", "--name-only", "HEAD", "--", *ROUND_TEMPLATE_PATHS], cwd=root,
                     capture_output=True, text=True, check=False)
        templates = sorted(set(templates) | set(listed.stdout.split())) if listed.returncode == 0 else None
    if templates:
        templates = planned_templates_moved(pinned, templates, root=root, run=run,  # both sides for this environment
                                            planned=functools.partial(planned, environment=config["environment"]))
    if templates is None:
        moved["templates"] = f"cannot compare {str(pinned)[:12]} with HEAD"
    elif templates:
        moved["templates"] = f"{', '.join(templates[:3])}{' and more' if len(templates) > 3 else ''} changed"
    if moved:
        return Check("round", False, f"the round is pinned to {str(pinned)[:12]}, HEAD is {head[:12]}, and it moved "
                     "what the round deploys: " + "; ".join(f"{name}: {why}" for name, why in moved.items())
                     + f"; finish the round from a checkout at {str(pinned)[:12]}, or start a new round from a "
                     "rebuilt bundle")
    return Check("round", True, f"the round is pinned to {pinned[:12]}; HEAD {head[:12]} changes nothing it deploys")


def deployed_differs(config: dict, state: Any, *, root: Path = ROOT, console: str = "console-lambda") -> list[str]:
    """The pinned bundle's code artifacts whose deployed zip (the register's artifacts.<name>, recorded at deploy,
    confirmed by refresh) has another SHA-256; an artifact the register has no record of is not deployed, so it
    cannot differ. No register or no readable bundle: everything differs (fail closed)."""
    path = root / config["live_runner"]["doctor"]["bundle"] / "bundle.json"
    try:
        manifest = json.loads(path.read_text(encoding="utf-8"))
        pinned = {console: manifest["lambda_sha256"],
                  **{name: item["sha256"] for name, item in manifest.get("artifacts", {}).items()}}
    except (OSError, ValueError, KeyError, TypeError, AttributeError):
        return [f"no readable {path.relative_to(root)}"]
    if state is None:
        return ["no live-state register"]
    return [f"{name}: deployed {state.artifacts[name].sha256[:12]}, pinned {sha[:12]}"
            for name, sha in pinned.items() if name in state.artifacts and state.artifacts[name].sha256 != sha]


def cookie_expiry(path: Path, name: str) -> datetime | None:
    """The expiry of cookie ``name`` in a Netscape cookie file (the form a sign-in tool's session file often takes)."""
    for line in path.read_text(encoding="utf-8", errors="replace").splitlines():
        fields = line.split("\t")
        if len(fields) >= 7 and fields[5] == name and fields[4].isdigit():
            return datetime.fromtimestamp(int(fields[4]), UTC)
    return None


def aws_config_path(environ: dict, home: Path = Path.home()) -> Path:
    return Path(environ.get("AWS_CONFIG_FILE") or home / ".aws/config").expanduser()


def credential_checks(config: dict, *, environ: dict, credential_error: Exception | None,
                      home: Path = Path.home(), root: Path = ROOT) -> list[Check]:
    """The AWS config file (in the workspace or home, never under /tmp, which macOS cleans: finding 42) and the
    credential chain (finding 24); host.py runs them before any AWS call of a live step, the doctor before its own."""
    import configparser

    profile = config["live_runner"]["live_check_role"]
    path = aws_config_path(environ, home)
    parsed = configparser.ConfigParser(interpolation=None)
    temporary = path.resolve().is_relative_to(Path("/tmp").resolve())
    readable = not temporary and path.is_file() and bool(parsed.read(path))
    named, chosen = parsed.has_section(f"profile {profile}"), environ.get("AWS_PROFILE", "")
    name = config["environment"]
    fix = (f"write it with: uv run --no-sync python apps/console/infra/tools/demo_console.py aws-config --environment {name} > "
           f".local-secrets/{name}-aws-config, then export AWS_CONFIG_FILE=.local-secrets/{name}-aws-config AWS_PROFILE={profile}")
    problem = ("is under /tmp, which the OS cleans" if temporary else "is missing" if not readable
               else f"has no [profile {profile}]" if not named else "is read")
    checks = [Check("aws-config", readable and named and chosen == profile,
                    f"{path} names [profile {profile}]; AWS_PROFILE={chosen}" if readable and named and chosen == profile
                    else f"{path} {problem}, AWS_PROFILE={chosen or 'unset'}; {fix}")]
    hints = credential_hints(config, root) if credential_error is not None else {}
    fix, error = renew_fix(hints), str(credential_error)
    if credential_error is None:
        checks.append(Check("credential-source", True, f"the {profile} profile resolves credentials"))
    elif isinstance(credential_error, CredentialTimeout):
        checks.append(Check("credential-source", False, f"the {profile} profile resolved no credentials in "
                            f"{credential_error.seconds:g} s (demo.toml [live_runner] credential_timeout_seconds); its "
                            f"credential_process is most likely waiting on its session: {fix}, then retry"))
    elif any(pattern.lower() in error.lower() for pattern in hints.get("error_patterns", [])):
        checks.append(Check("credential-source", False, "the credential_process cannot get the source credentials "
                            f"(its session lapsed): {error[-300:]}; {fix}, then retry"))
    else:
        checks.append(Check("credential-source", False, f"the {profile} profile resolves no credentials (expired or "
                            f"missing): {error[-300:]}; {fix}, then retry"))
    return checks


class CredentialTimeout(Exception):
    """The credential chain did not resolve in demo.toml [live_runner] credential_timeout_seconds (18 Nov: host.py up
    waited 51 min, silent, on a credential_process while its session was being renewed)."""

    def __init__(self, seconds: float):
        super().__init__(f"no answer in {seconds:g} s")
        self.seconds = seconds


def credential_error(session, timeout_seconds: float) -> Exception | None:
    """Resolve the credential chain now (the profile's source credential_process and its AssumeRole): the failure, or None; past
    ``timeout_seconds`` a CredentialTimeout (fail closed, never wait on a credential_process that does not answer)."""
    import threading

    found: list[Exception | None] = []

    def resolve():
        try:
            credentials = session.get_credentials()
            if credentials is None:
                raise RuntimeError("no credentials found")
            credentials.get_frozen_credentials()
            found.append(None)
        except Exception as failure:  # noqa: BLE001 - raised in the worker, so returned: a failed chain, never a pass
            found.append(failure)

    # shortcut: a daemon thread is abandoned on timeout (its credential_process child lives on until it exits);
    # botocore offers no cancel. The step stops either way.
    worker = threading.Thread(target=resolve, name="credential-chain", daemon=True)
    worker.start()
    worker.join(timeout_seconds)
    return found[0] if found else CredentialTimeout(timeout_seconds)


def doctor(config: dict, *, operation: str, needs: set[str], environ: dict, credential_error: Exception | None,
           clock: Clock, root: Path = ROOT, run: Callable[..., Any] = subprocess.run,
           home: Path = Path.home()) -> list[Check]:
    """Local checks before any AWS call, each with the command that fixes it; never stops at the first failure."""
    import configparser

    runner, settings, profile = config["live_runner"], config["live_runner"]["doctor"], config["live_runner"]["live_check_role"]
    checks = credential_checks(config, environ=environ, credential_error=credential_error, home=home, root=root)
    hints = credential_hints(config, root)
    parsed = configparser.ConfigParser(interpolation=None)
    named = parsed.read(aws_config_path(environ, home)) and parsed.has_section(f"profile {profile}")
    source = parsed.get(f"profile {profile}", "source_profile", fallback="") if named else ""
    process = parsed.get("default" if source == "default" else f"profile {source}", "credential_process",
                         fallback="") if source else ""
    minutes = settings["run_minutes"][operation]
    end = clock.now() + timedelta(minutes=minutes)
    program = Path(shlex.split(process)[0]).name if process else ""
    if not hints.get("session_file") or not process or hints.get("process", program) != program:
        checks.append(Check("credential-session", True, "no session file hinted for this credential_process (demo.toml "
                            "[live_runner.doctor] credential_hints); the credential chain check covers it"))
    else:
        cookie = Path(hints["session_file"]).expanduser()
        expiry = cookie_expiry(cookie, hints["session_cookie"]) if cookie.is_file() else None
        checks.append(Check("credential-session", bool(expiry and expiry > end), (
            f"{program} session valid until {expiry.isoformat()}, the {operation} run ({minutes} min) ends by "
            f"{end.isoformat()}" if expiry and expiry > end else
            f"{program} session {'ends ' + expiry.isoformat() if expiry else 'not found in ' + str(cookie)}, before "
            f"the {operation} run ({minutes} min) ends at {end.isoformat()}; {renew_fix(hints)}, then retry")))
    if "bundle" in needs:
        checks.append(bundle_check(config, root=root, run=run))
    if "playwright" in needs:
        result = run(["uv", "run", "--no-sync", "python", "-c", "import playwright.sync_api"],
                     cwd=root, capture_output=True, text=True, check=False)
        checks.append(Check("playwright", result.returncode == 0, "playwright imports under uv run --no-sync"
                            if result.returncode == 0 else "playwright does not import under uv run --no-sync (run uv sync): "
                            f"{(result.stderr or '').strip()[-200:]}; demo_console.py and demo_acceptance.py drive Chrome "
                            "through it (install Google Chrome too)"))
    if "release-key" in needs:
        key = root / settings["release_public_key"]
        build_bundle = build_bundle_tool()
        try:
            if not key.is_file():
                raise FileNotFoundError("no such file")
            build_bundle.trusted_release_key(key, build_bundle.release_anchor(config["environment"]))
            checks.append(Check("release-key", True, f"{settings['release_public_key']} is the reviewed release key"))
        except (OSError, ValueError, ImportError) as error:
            checks.append(Check("release-key", False, f"{settings['release_public_key']}: {error}; put the release "
                                "public key there (demo.toml [live_runner.doctor] release_public_key; its SPKI SHA-256 is "
                                f"{config['environment']}.toml [release] public_key_spki_sha256)"))
    stages = [stage for stage in ("agentcore-wiring",) if stage in needs]
    if stages:
        # host.py agentcore-wiring reads every ID from the register: it must hold them before AWS.
        from apps.console.infra.tools import wiring_preflight as wiring

        register = sibling_tool("live_state").Register(
            root / runner["receipts_dir"] / config["environment"] / "live-state.json", config["environment"])
        for stage in stages:
            try:
                ok, detail = wiring.doctor(config, stage, register)
            except Exception as error:  # noqa: BLE001 - an unreadable register is a failed check, with its error
                ok, detail = False, f"the live-state register is unreadable: {error}"
            checks.append(Check(f"register:{stage}", ok, detail))
    return checks


# --- Lease and batch lock (G15) ------------------------------------------------------------------------

class Lease:
    """One DynamoDB conditional put per lease id; a held, unexpired lease refuses a second runner."""

    def __init__(self, dynamodb, table: str, owner: str, clock: Clock):
        self.dynamodb, self.table, self.owner, self.clock = dynamodb, table, owner, clock

    def acquire(self, lease_id: str, minutes: int) -> None:
        now = int(self.clock.now().timestamp())
        try:
            self.dynamodb.put_item(
                TableName=self.table,
                Item={"lease_id": {"S": lease_id}, "owner": {"S": self.owner},
                      "expires_at_epoch": {"N": str(now + minutes * 60)}},
                ConditionExpression="attribute_not_exists(lease_id) OR expires_at_epoch < :now OR #owner = :owner",
                ExpressionAttributeNames={"#owner": "owner"},
                ExpressionAttributeValues={":now": {"N": str(now)}, ":owner": {"S": self.owner}})
        except self.dynamodb.exceptions.ConditionalCheckFailedException:
            held = self.dynamodb.get_item(TableName=self.table, Key={"lease_id": {"S": lease_id}}).get("Item", {})
            raise Refused(f"{lease_id} is held by {held.get('owner', {}).get('S', 'another runner')} until epoch "
                          f"{held.get('expires_at_epoch', {}).get('N', '?')}") from None

    def release(self, lease_id: str) -> None:
        try:
            self.dynamodb.delete_item(TableName=self.table, Key={"lease_id": {"S": lease_id}},
                                      ConditionExpression="#owner = :owner",
                                      ExpressionAttributeNames={"#owner": "owner"},
                                      ExpressionAttributeValues={":owner": {"S": self.owner}})
        except self.dynamodb.exceptions.ConditionalCheckFailedException:
            raise Refused(f"{lease_id} is no longer held by {self.owner}; another runner took it over") from None


# --- Scripted Cognito user registry (F11.1) -------------------------------------------------------------

class UserRegistry:
    """Scripted demo users, the only identity items outside CloudFormation. Rows never expire (no TTL)."""

    def __init__(self, dynamodb, table: str, prefix: str, clock: Clock):
        self.dynamodb, self.table, self.prefix, self.clock = dynamodb, table, prefix, clock

    def register(self, username: str, slot: str) -> None:
        if not username.startswith(self.prefix):
            raise Refused(f"scripted user {username!r} must start with {self.prefix}")
        self.dynamodb.put_item(TableName=self.table, Item={
            "lease_id": {"S": f"user#{username}"}, "slot": {"S": slot},
            "created_at": {"S": self.clock.now().isoformat()}})

    def users(self) -> list[str]:
        request = {"TableName": self.table, "FilterExpression": "begins_with(lease_id, :user)",
                   "ExpressionAttributeValues": {":user": {"S": "user#"}}}
        names = []
        while True:
            page = self.dynamodb.scan(**request)
            names += [item["lease_id"]["S"].removeprefix("user#") for item in page.get("Items", [])]
            if "LastEvaluatedKey" not in page:
                return sorted(names)
            request["ExclusiveStartKey"] = page["LastEvaluatedKey"]

    def forget(self, username: str) -> None:
        self.dynamodb.delete_item(TableName=self.table, Key={"lease_id": {"S": f"user#{username}"}})


# --- Request guards and the account settings ledger -----------------------------------------------------

def approved_operations(config: dict) -> set[str]:
    return {operation for row in config.get("account_settings", []) if row["before"] and row["approval"]
            for operation in row["operations"]}


def guard_request(config: dict, service: str, operation: str, params: dict) -> None:
    """Refuse a request before it is sent. ``service`` is the IAM prefix, e.g. ``cognito-idp``."""
    action = f"{service}:{operation}"
    prefix = config["live_runner"]["deletable_group_prefix"]
    if action == "cognito-idp:DeleteGroup" and not str(params.get("GroupName", "")).startswith(prefix):
        raise Refused(f"DeleteGroup {params.get('GroupName')!r} refused: only {prefix}* groups are deleted")
    if action == "cognito-idp:AdminCreateUser" and params.get("MessageAction") != "RESEND":
        try:
            require_pre_token_attributes(params.get("UserAttributes"))
        except ValueError as error:
            raise Refused(str(error)) from None
    if action in ACCOUNT_WIDE_OPERATIONS and action not in approved_operations(config):
        raise Refused(f"{action} is account-wide; it needs an account settings ledger row with its before value "
                      "and owner approval (demo.toml [[account_settings]])")


def install_guards(session, config: dict) -> None:
    """Register ``guard_request`` on every client the boto3 session creates."""
    def handler(model, params, **_):
        guard_request(config, model.service_model.signing_name, model.name, params)
    session.events.register("before-call", handler)


# --- await_data (G19) -----------------------------------------------------------------------------------

def await_data(source: str, query: Callable[[], Any], deadline_seconds: int, clock: Clock, interval: float = 10.0):
    """Poll a lagging source until it returns data or its deadline passes: ``(status, data)``.

    ``status`` is ``present`` or ``unknown``; a missed deadline is never a pass or a fail.
    """
    end = clock.now() + timedelta(seconds=deadline_seconds)
    while True:
        data = query()
        if data:
            return "present", data
        if clock.now() >= end:
            return "unknown", f"{source} returned nothing within {deadline_seconds} s"
        clock.sleep(interval)


# --- Receipts (F10.2, G17) ------------------------------------------------------------------------------

def redact(value):
    if isinstance(value, dict):
        return {key: redact(item) for key, item in value.items() if not REDACTED_KEYS.match(str(key))}
    if isinstance(value, list):
        return [redact(item) for item in value]
    if isinstance(value, str):
        for pattern in REDACTED_VALUES:
            value = pattern.sub("[redacted]", value)
    return value


def digest(value) -> str:
    return "sha256:" + hashlib.sha256(json.dumps(value, sort_keys=True, separators=(",", ":"),
                                                 default=str).encode()).hexdigest()


def write_receipt(path: Path, receipt: dict) -> dict:
    body = redact(receipt)
    body["receipt_digest"] = digest(body)
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_suffix(".tmp")
    temporary.write_text(json.dumps(body, indent=2, sort_keys=True, default=str) + "\n")
    temporary.replace(path)
    return body


CONCLUSIVE = ("PASS", "FAIL")


def write_check_receipt(path: Path, receipt: dict) -> dict:
    """Write a live check receipt: every run appends to ``<check>.history.jsonl``; ``<check>.json`` (the file of
    record, which the X-8 milestone reads) holds the latest conclusive result (PASS or FAIL). A later BLOCKED, UNKNOWN
    or NOT_APPLICABLE run (nothing to test, e.g. C2-self-approval once its expired approval is used up) never erases
    an earlier proof; a FAIL still replaces a PASS. Returns this run's body."""
    body = redact(receipt)
    body["receipt_digest"] = digest(body)
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.with_suffix(".history.jsonl").open("a", encoding="utf-8") as history:
        history.write(json.dumps(body, sort_keys=True, default=str) + "\n")
    if body.get("result") not in CONCLUSIVE and path.is_file():
        kept = json.loads(path.read_text("utf-8"))
        if kept.get("result", kept.get("status")) in CONCLUSIVE:  # live receipts of 2026-11-11 carry status
            return body
    return write_receipt(path, receipt)


# T5.5: one line per round start, plan, preflight, deploy and verify, next to the register; aigp status counts it.
EXECUTIONS = "executions.jsonl"
KINDS = ("round", "plan", "preflight", "deploy", "verify")
_EXECUTIONS_LOCK = threading.Lock()  # round workers append from their own threads


def record_execution(config: dict, kind: str, step: str, key: str, *, root: Path = ROOT,
                     now: datetime | None = None) -> None:
    """Append one execution; ``key`` is what it ran on, so a second line with the same kind, step and key in one round
    is a repeat. A ``round`` line (plan-deploy) starts a round; later lines belong to it."""
    if kind not in KINDS:
        raise ValueError(f"unknown execution kind {kind!r}; known: {KINDS}")
    path = root / config["live_runner"]["receipts_dir"] / config["environment"] / EXECUTIONS
    line = json.dumps({"at": (now or datetime.now(UTC)).isoformat(), "kind": kind, "step": step, "key": key},
                      sort_keys=True)
    path.parent.mkdir(parents=True, exist_ok=True)
    with _EXECUTIONS_LOCK, path.open("a", encoding="utf-8") as ledger:
        ledger.write(line + "\n")


# --- Preflight reuse within one deploy chain ---------------------------------------------------------------

# host.py --timings sets it to "1" (child tools inherit it): each ``timed`` phase prints one TIMING line on stderr.
TIMINGS = "AIGP_TIMINGS"


@contextlib.contextmanager
def timed(phase: str):
    """``TIMING <phase> <seconds> s`` on stderr after the block (raised or not) when AIGP_TIMINGS is "1"."""
    start = time.monotonic()
    try:
        yield
    finally:
        if os.environ.get(TIMINGS) == "1":
            print(f"TIMING {phase} {time.monotonic() - start:.1f} s", file=sys.stderr, flush=True)


def reuse_window(config: dict) -> timedelta:
    """demo.toml [live_runner] preflight_reuse_minutes; absent or 0: every step runs its preflight."""
    return timedelta(minutes=config["live_runner"].get("preflight_reuse_minutes", 0))


# The files the live and deploy preflights read (their tools, templates, catalogs and config).
PREFLIGHT_INPUT_PATHS = ("apps/console/infra", "blueprints/delivery/iam")


def inputs_tree(root: Path = ROOT, run: Callable[..., Any] = subprocess.run) -> str:
    """T1.2: the digest of PREFLIGHT_INPUT_PATHS' git trees at HEAD; preflight reuse keys on it, not on the commit,
    so a merge that touches none of them keeps a passed preflight reusable within the round."""
    trees = run(["git", "rev-parse", *(f"HEAD:{path}" for path in PREFLIGHT_INPUT_PATHS)], cwd=root,
                capture_output=True, text=True, check=True).stdout.split()
    return digest(trees)


def reuse_path(config: dict, fingerprint: str, root: Path = ROOT) -> Path:
    """The receipt a passed preflight leaves for a later step with this exact fingerprint (next to the live receipts)."""
    return root / config["live_runner"]["receipts_dir"] / "preflight-reuse" / f"{fingerprint.removeprefix('sha256:')}.json"


def reusable(path: Path, fingerprint: str, *, now: datetime, max_age: timedelta) -> dict | None:
    """The passed preflight receipt this fingerprint wrote at most ``max_age`` ago. Absent, unreadable, edited (its
    receipt or preflight digest does not match), another fingerprint, expired or future-dated: None, run it again."""
    if max_age <= timedelta(0):
        return None
    try:
        body = json.loads(path.read_text(encoding="utf-8"))
        stored = body.pop("receipt_digest")
        if (stored != digest(body) or body["fingerprint"] != fingerprint
                or body["preflight_digest"] != digest(body["preflight"])
                or not timedelta(0) <= now - datetime.fromisoformat(body["at"]) <= max_age):
            return None
    except (OSError, ValueError, KeyError, TypeError, AttributeError):
        return None
    return {**body, "receipt_digest": stored}


def store_reusable(path: Path, fingerprint: str, preflight, *, now: datetime, roles: dict | None = None) -> dict:
    """Record a passed preflight for reuse; ``roles`` the deployed policy digest of each role its checks read."""
    return write_receipt(path, {"fingerprint": fingerprint, "at": now.isoformat(), "preflight": preflight,
                                "preflight_digest": digest(preflight), "roles": roles or {}})


def credential_method(session) -> str:
    """botocore's provider name, e.g. ``assume-role`` for a role profile or ``env`` for exported keys."""
    return getattr(session.get_credentials(), "method", "")


def credential_expiry(session) -> datetime | None:
    credentials = session.get_credentials()
    expiry = getattr(credentials, "_expiry_time", None)
    return expiry.astimezone(UTC) if expiry else None


def main(argv=None):
    import boto3

    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("operation", choices=["preflight", "users"])
    parser.add_argument("--environment", required=True, help="Environment data file apps/console/infra/config/<name>.toml")
    args = parser.parse_args(argv)
    config, clock = load_config(args.environment), SystemClock()
    session = boto3.Session(region_name=config["region"])
    install_guards(session, config)
    print(f"CHECK credential chain: profile {config['live_runner']['live_check_role']}, up to "
          f"{config['live_runner']['credential_timeout_seconds']} s", flush=True)
    error = credential_error(session, config["live_runner"]["credential_timeout_seconds"])
    checks = doctor(config, operation=args.operation, needs=set(), environ=dict(os.environ), credential_error=error,
                    clock=clock)
    identity = session.client("sts", config=CLIENT_CONFIG).get_caller_identity() if error is None else {}
    if error is None:
        checks += preflight(config, identity=identity, region=session.region_name,
                            credential_expiry=credential_expiry(session), credential_method=credential_method(session),
                            clock=clock, deploys=args.operation != "users")
    try:
        report(checks)
    except Refused as refused:
        raise SystemExit(f"STOP: {refused}") from None  # the PASS/FAIL lines above say why; no traceback
    if args.operation == "users":
        registry = UserRegistry(session.client("dynamodb", config=CLIENT_CONFIG), config["live_runner"]["lease_table"],
                                config["live_runner"]["scripted_user_prefix"], clock)
        print(json.dumps({"scripted_users": registry.users(),
                          "teardown": "delete each through the CON-3 persona role and its prefix guard"}, indent=2))


if __name__ == "__main__":
    main()
