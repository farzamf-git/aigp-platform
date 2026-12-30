"""One command for the demo deploy and its teardown.

    python -m apps.console.infra.tools.aigp_deploy <owner|up|seed|enforce|teardown> --environment demo [--yes]
    python -m apps.console.infra.tools.aigp_deploy up --only console --environment demo   # the Console pass alone
    python -m apps.console.infra.tools.aigp_deploy delete-use-case --use-case use-case:<id> --environment demo
    python -m apps.console.infra.tools.aigp_deploy gateway-record --init --environment demo   # seed the record once
    python -m apps.console.infra.tools.aigp_deploy <swap-gateway|swap-engine> --environment demo --yes
    python -m apps.console.infra.tools.aigp_deploy delete-gateway --gateway <id> --environment demo --yes
    python -m apps.console.infra.tools.aigp_deploy plan --for <up|swap-gateway|swap-engine> --environment demo

This module only orders and gates the existing tools; it re-implements none of them. host.py plans, preflights,
executes and reads back every stack (stack-step, up, teardown-plan, down), environment_teardown.py builds the
teardown plan, demo_console.py publishes the hub and demo_acceptance.py runs the post-deploy smoke. Every step:

- asserts the caller's account is the environment's account;
- shows the change set (host.py prints it with its digest) and asks for the step name typed back, unless --yes;
- stops at the first failure; the tool's own output, with the AWS error as AWS gave it, is already on screen;
- is safe to rerun: host.py reports a stack that already matches its approved plan as unchanged and skips it.

`up` first runs the IAM-gap preflight: every action CloudFormation's handlers call for the resource types the
live-check role deploys, minus the reviewed exclusions (iam-catalog/live-check-actions.yaml), must appear in that
role's live policies. A gap fails before any change set, with the full list.
"""
from __future__ import annotations

import argparse
import fnmatch
import hashlib
import json
import os
import subprocess
import sys
import time
from collections.abc import Callable, Iterable
from dataclasses import dataclass, field
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parents[4]
INFRA = ROOT / "apps/console/infra"
HOST = "apps.console.infra.tools.host"
TOOLS = "apps.console.infra.tools"
AWAITING_APPROVAL = 2  # host.py exit code: a change set is planned and waits for its approval
# SAM resources expand to these CloudFormation types (the live-check role creates the expanded resources).
SAM_TYPES = {
    "AWS::Serverless::Function": ("AWS::Lambda::Function", "AWS::IAM::Role", "AWS::Lambda::Permission"),
    "AWS::Serverless::HttpApi": ("AWS::ApiGatewayV2::Api", "AWS::ApiGatewayV2::Stage", "AWS::ApiGatewayV2::Route",
                                 "AWS::ApiGatewayV2::Integration", "AWS::ApiGatewayV2::Authorizer"),
}
STREAM_EVENTS = {"SQS", "DynamoDB", "Kinesis", "MSK"}
SCHEDULE_EVENTS = {"Schedule", "EventBridgeRule", "CloudWatchEvent"}
HANDLERS = ("create", "update", "delete")


class Refused(RuntimeError):
    """A step did not run or did not finish; the reason is the message (and the tool output above it)."""


@dataclass
class Run:
    """One invocation: the environment's data, the operator's choices and the injectable effects (tests fake them)."""
    environment: str
    config: dict
    yes: bool = False
    owner_profile: str | None = None  # the owner's own credentials (owner, teardown); None: the current AWS_PROFILE
    deploy_role: str = "live-check"  # who runs up's stacks: live-check, or owner (resolve_deploy_role)
    tool: Callable[[list[str], dict], int] | None = None  # runs `python -m <module> args`; returns the exit code
    ask: Callable[[str], str] = input
    account_of: Callable[[str | None], str] | None = None  # the caller's account for a profile
    approvals: Path = field(default=Path())
    inputs: Path = field(default=Path())
    log: list[str] = field(default_factory=list)
    use_case: str | None = None  # delete-use-case: the use_case_ref
    only: str | None = None  # up --only console: the Console pass alone (owner rule: redeploy only the affected stack)
    git: Callable[[list[str]], subprocess.CompletedProcess] | None = None  # runs git in ROOT (tests fake it)
    init: bool = False  # gateway-record --init
    gateway: str | None = None  # delete-gateway: the Gateway ID to delete
    plan_for: str | None = None  # plan: the command whose stack steps it checks

    def __post_init__(self):
        live = ROOT / self.config["live_runner"]["receipts_dir"] / self.environment
        self.approvals = self.approvals if str(self.approvals) != "." else live / "approved-digests.json"
        self.inputs = self.inputs if str(self.inputs) != "." else live / "stack-inputs.json"


def _subprocess_tool(argv: list[str], env: dict) -> int:
    return subprocess.run([sys.executable, "-m", *argv], cwd=ROOT, env={**os.environ, **env}, check=False).returncode


def _client_config():
    """Connect and read timeouts for every client this tool makes (F6.2); a new Config per client (sdk_config)."""
    from aigp.shared.aws import sdk_config  # lazy

    return sdk_config(connect_timeout=5, read_timeout=30)


def _sts_account(profile: str | None) -> str:
    import boto3  # lazy: importing this module makes no AWS client

    return boto3.Session(profile_name=profile).client("sts", config=_client_config()).get_caller_identity()["Account"]


def assert_account(run: Run, profile: str | None) -> None:
    found = (run.account_of or _sts_account)(profile)
    if found != run.config["account"]:
        raise Refused(f"the caller is in account {found}, not {run.environment}'s {run.config['account']}")


def confirm(run: Run, token: str, what: str) -> None:
    """Typed confirmation: the operator types ``token`` back (``--yes`` skips it)."""
    if run.yes:
        return
    try:
        answer = run.ask(f"{what}\nType {token} to approve: ").strip()
    except EOFError:
        answer = ""
    if answer != token:
        raise Refused(f"{token} was not confirmed; nothing executed")


def tool(run: Run, module: str, args: list[str], profile: str | None) -> int:
    run.log.append(" ".join([module, *args]))
    # host.py: aigp_deploy confirms and writes approvals itself, so host.py prints no "run host.py approve" line.
    env = {"AIGP_DEPLOY_CONFIRMS": "1", **({"AWS_PROFILE": profile} if profile else {})}
    return (run.tool or _subprocess_tool)([module, *args], env)


def host_args(run: Run, operation: str, *extra: str) -> list[str]:
    config = run.config
    return [operation, "--environment", run.environment, "--account", config["account"], "--region",
            config["region"], "--stack", config["stacks"]["console"], *extra]


def pending(run: Run, steps: Iterable[str]) -> list[tuple[str, str]]:
    """(step, digest) of each step whose latest saved plan is not the approved one."""
    from apps.console.infra.tools import host

    approved = json.loads(run.approvals.read_text()) if run.approvals.is_file() else {}
    found = []
    for step in steps:
        try:
            digest = host.planned_approval(run.config, ROOT / "build/console", step)
        except ValueError:
            continue  # never planned (or its preflight failed: host.py already said why)
        if approved.get(step) != digest:
            found.append((step, digest))
    return found


def approve(run: Run, step: str, digest: str) -> None:
    from apps.console.infra.tools import host

    host.approve(run.config, step, digest, bundle=ROOT / "build/console", approvals=run.approvals,
                 environment=run.environment, replace=True)


def replacements(run: Run, step: str, also: Iterable[str] = ()) -> list[str]:
    """The replaced resources of ``step``'s saved plan whose type is not on the environment's reviewed allow-list
    ([deploy] allow_replacement_types), as "<logical id> (<type>)"."""
    from apps.console.infra.tools import host

    plan = json.loads(host.planned_plan_path(run.config, ROOT / "build/console", step).read_text())
    allowed = set(run.config.get("deploy", {}).get("allow_replacement_types", ())) | set(also)
    return [f"{row['logical_id']} ({row['type']})" for row in host.change_set_summary({"effects": plan.get("effects") or []})
            if row["replacement"] in {"True", "Conditional"} and row["type"] not in allowed]


def gated(run: Run, operation: str, steps: list[str], extra: list[str], profile: str | None,
          replaceable: Iterable[str] = ()) -> None:
    """Run a host.py operation until it applies: each STOP shows its plan, is confirmed, approved and rerun.
    ``replaceable``: resource types this command's --yes may replace too (a swap's Retained Gateway or engine)."""
    for _ in range(len(steps) + 2):  # each rerun approves at least one more planned stack
        code = tool(run, HOST, host_args(run, operation, *extra), profile)
        if code == 0:
            return
        waiting = pending(run, steps) if code == AWAITING_APPROVAL else []
        if not waiting:
            raise Refused(f"host.py {operation} {' '.join(extra)} failed (exit {code}); see its output above")
        for step, digest in waiting:
            replaced = replacements(run, step, replaceable)
            if replaced and run.yes:
                raise Refused(f"{step}: its change set replaces {', '.join(replaced)} (not on [deploy] "
                              "allow_replacement_types); --yes never approves that, nothing executed")
            confirm(run, step, f"{step}: change set above, digest {digest}"
                               + (f"; it REPLACES {', '.join(replaced)}" if replaced else ""))
            approve(run, step, digest)
    raise Refused(f"host.py {operation} still waits for approval after {len(steps) + 2} passes")


# --- the checkout -------------------------------------------------------------------------------------------------

def _git(argv: list[str]) -> subprocess.CompletedProcess:
    return subprocess.run(["git", *argv], cwd=ROOT, capture_output=True, text=True, check=False)


def require_current_checkout(run: Run) -> None:
    """Refuse a checkout behind origin/main (git fetch first): a pass from it ships old code (28 Dec: a Console pass
    reported success on an unfetched checkout)."""
    git = run.git or _git
    fetched = git(["fetch", "--quiet", "origin", "main"])
    if fetched.returncode != 0:
        raise Refused(f"git fetch origin main failed, so the checkout cannot be compared: {fetched.stderr.strip()}")
    behind = git(["rev-list", "--count", "HEAD..origin/main"])
    if behind.returncode != 0 or not behind.stdout.strip().isdigit():
        raise Refused(f"cannot compare HEAD with origin/main: {behind.stderr.strip()}")
    if int(behind.stdout) > 0:
        raise Refused(f"the checkout is {int(behind.stdout)} commits behind origin/main; pull (or check out "
                      "origin/main) first, nothing ran")


def warn_if_nothing_deployed(run: Run) -> None:
    """A loud WARNING when the Console pass changed nothing while HEAD is not the bundle's source revision."""
    bundle = ROOT / "build/console"
    try:
        receipt = json.loads((bundle / "hosting-receipt.json").read_text())
        pinned = json.loads((bundle / "bundle.json").read_text())["source_revision"]
    except (OSError, ValueError, KeyError):
        return
    head = (run.git or _git)(["rev-parse", "HEAD"]).stdout.strip()
    if receipt.get("no_changes") and pinned != head:
        print(f"WARNING: deployed nothing: the bundle is pinned to {pinned[:12]}, HEAD is {head[:12]}", flush=True)


# --- the IAM-gap preflight ----------------------------------------------------------------------------------------

def deployed_types(templates: Iterable[dict]) -> set[str]:
    """CloudFormation types of the rendered templates, SAM expanded (aliases, stream mappings, schedules)."""
    types = {"AWS::S3::Bucket"}  # host.py bootstrap: the inline <console>-artifacts stack
    for template in templates:
        for body in template.get("Resources", {}).values():
            kind, props = body["Type"], body.get("Properties") or {}
            if kind.startswith("Custom::"):
                continue
            types.update(SAM_TYPES.get(kind, (kind,)))
            if kind == "AWS::Serverless::Function":
                if props.get("AutoPublishAlias"):
                    types.update({"AWS::Lambda::Version", "AWS::Lambda::Alias"})
                events = {event.get("Type") for event in (props.get("Events") or {}).values()}
                if events & STREAM_EVENTS:
                    types.add("AWS::Lambda::EventSourceMapping")
                if events & SCHEDULE_EVENTS:
                    types.add("AWS::Events::Rule")
    return types


def missing_actions(needed: Iterable[str], granted: Iterable[str], excluded: Iterable[str]) -> list[str]:
    """Needed actions that no Allow statement names (IAM actions are case-insensitive; patterns may use *)."""
    patterns = [item.lower() for item in granted]
    skip = {item.lower() for item in excluded}
    return sorted({action for action in needed if action.lower() not in skip
                   and not any(fnmatch.fnmatchcase(action.lower(), pattern) for pattern in patterns)})


def role_allowed_actions(iam, role: str) -> list[str]:
    documents = [iam.get_role_policy(RoleName=role, PolicyName=name)["PolicyDocument"]
                 for name in iam.list_role_policies(RoleName=role)["PolicyNames"]]
    for attached in iam.list_attached_role_policies(RoleName=role)["AttachedPolicies"]:
        version = iam.get_policy(PolicyArn=attached["PolicyArn"])["Policy"]["DefaultVersionId"]
        documents.append(iam.get_policy_version(PolicyArn=attached["PolicyArn"], VersionId=version)
                         ["PolicyVersion"]["Document"])
    actions = []
    for document in documents:
        statements = document["Statement"]
        for statement in [statements] if isinstance(statements, dict) else statements:
            if statement["Effect"] == "Allow":
                named = statement.get("Action", [])
                actions += [named] if isinstance(named, str) else named
    return actions


def live_check_templates(config: dict) -> list[dict]:
    from apps.console.infra.tools import host

    paths = ["apps/console/infra/templates/console.yaml"] + [
        step["template"] for step in config["stack_steps"].values()
        if step.get("executor") != "owner" and not step.get("role_from") and step["template"].startswith("apps/")]
    return [host.load_planned_template(ROOT / path) for path in paths]


def iam_gap_preflight(run: Run, session=None) -> None:
    """Fail before any change set when the live-check role lacks an action CloudFormation will call."""
    import boto3  # lazy

    session = session or boto3.Session(profile_name=run.owner_profile)
    cfn = session.client("cloudformation", region_name=run.config["region"], config=_client_config())
    iam = session.client("iam", config=_client_config())
    needed = set()
    for kind in sorted(deployed_types(live_check_templates(run.config))):
        schema = json.loads(cfn.describe_type(Type="RESOURCE", TypeName=kind)["Schema"])
        for handler in HANDLERS:
            needed.update(schema.get("handlers", {}).get(handler, {}).get("permissions", ()))
    evidence = yaml.safe_load((INFRA / "iam-catalog/live-check-actions.yaml").read_text(encoding="utf-8"))
    excluded = evidence["excluded"]
    needed.update(evidence["observed_through_cloudformation"])  # service-side calls no handler lists (vended logs)
    gaps = missing_actions(needed, role_allowed_actions(iam, run.config["live_runner"]["live_check_role"]
                                                       .format(environment=run.environment)), excluded)
    if gaps and run.deploy_role != "live-check":  # a broad deploy role: the live-check gaps are for prod, not a block
        print(f"REPORT iam-gaps (live-check, prod): {len(gaps)} actions missing: {', '.join(gaps)}")
        return
    if gaps:
        raise Refused(f"the live-check role lacks {len(gaps)} actions CloudFormation will call: {', '.join(gaps)}")
    print(f"PASS iam-gaps: {len(needed)} handler actions are granted or excluded by review")


# --- subcommands ----------------------------------------------------------------------------------------------------

# The owner stacks with no dependency on the Console: they run first (owner). Other owner steps (the Guardrail reads
# the Console key) run inside `up`, in file order, as the owner.
FIRST_OWNER_STEPS = ("demo-gw-key", "demo-bootstrap")
PACKAGES_TEMPLATE = ROOT / "infra/cloudformation/delivery/codeartifact.yaml"


def deploy_profile(run: Run) -> str | None:
    """The AWS profile up's stacks run with: the owner's for --deploy-role owner, else the current (live-check)."""
    return run.owner_profile if run.deploy_role == "owner" else None


def deploy_flags(run: Run) -> list[str]:
    return ["--deploy-role", "owner"] if run.deploy_role == "owner" else []


def step_args(run: Run, step: str) -> tuple[list[str], str | None]:
    """host.py stack-step arguments and profile: an executor = "owner" step runs with --owner as the owner; every
    other step as the deploy role."""
    if run.config["stack_steps"][step].get("executor") == "owner":
        return (["--step", step, "--owner", "--disable-rollback", "--inputs", str(run.inputs), "--approvals",
                 str(run.approvals)], run.owner_profile)
    return (["--step", step, *deploy_flags(run), "--disable-rollback", "--inputs", str(run.inputs), "--approvals",
             str(run.approvals)], deploy_profile(run))


def resolve_deploy_role(run: Run, requested: str, session=None) -> str:
    """executor (the demo default, owner 23 Dec): one of the broad demo roles, if it may create the platform stacks;
    otherwise the owner's own credentials, said out loud. live-check and owner are taken as asked."""
    if requested != "executor":
        return requested
    import boto3  # lazy

    iam = (session or boto3.Session(profile_name=run.owner_profile)).client("iam", config=_client_config())
    account, region, console = run.config["account"], run.config["region"], run.config["stacks"]["console"]
    result = iam.simulate_principal_policy(
        PolicySourceArn=f"arn:aws:iam::{account}:role/aigp-{run.environment}-executor",
        ActionNames=["cloudformation:CreateChangeSet"],
        ResourceArns=[f"arn:aws:cloudformation:{region}:{account}:stack/{console}/*"])["EvaluationResults"][0]
    if result["EvalDecision"] == "allowed":
        raise Refused("the executor role may deploy the platform stacks, but host.py has no executor deploy path yet")
    print(f"FALLBACK deploy role owner: aigp-{run.environment}-executor may not create {console} "
          f"({result['EvalDecision']}; it deploys use-case stacks only)")
    return "owner"


def up_steps(config: dict) -> list[str]:
    from apps.console.infra.tools import host

    return list(host.up_stacks(config))


def packages(run: Run, session=None) -> None:
    """O4: the aigp-packages stack (CodeArtifact domain aigp and its release-signing key), created once. The change
    set is printed and confirmed like every other step; an existing stack is left alone (rerun safe)."""
    import boto3  # lazy

    from aigp_delivery.deployment.codeartifact import CodeArtifactStackParameters

    session = session or boto3.Session(profile_name=run.owner_profile)
    cfn = session.client("cloudformation", region_name=run.config["region"], config=_client_config())
    name = "aigp-packages"
    try:
        status = cfn.describe_stacks(StackName=name)["Stacks"][0]["StackStatus"]
    except cfn.exceptions.ClientError as error:
        if "does not exist" not in str(error):
            raise
        status = None
    if status in {"CREATE_COMPLETE", "UPDATE_COMPLETE"}:
        print(f"SKIP {name}: {status}")
        return
    if status is not None:
        raise Refused(f"{name} is {status}: fix it forward (rollback stays disabled), then rerun")
    owner = json.loads(run.inputs.read_text())["demo-bootstrap"]["OperatorPrincipalArn"]
    values = CodeArtifactStackParameters(
        publisher_principal_arn=owner, promoter_principal_arn=owner, reader_principal_arn=owner,
        consumer_name="aigp-platform", github_repository="aigp-foundations/aigp-platform",
        github_subject_prefix="repo:aigp-foundations/aigp-platform", domain_name="aigp")
    values.validate(region=run.config["region"])
    parameters = [{"ParameterKey": key, "ParameterValue": value}
                  for key, value in values.to_cloudformation_parameters(region=run.config["region"]).items()]
    change = cfn.create_change_set(StackName=name, ChangeSetName=f"{name}-create", ChangeSetType="CREATE",
                                   TemplateBody=PACKAGES_TEMPLATE.read_text(), Parameters=parameters,
                                   Capabilities=["CAPABILITY_NAMED_IAM"])
    cfn.get_waiter("change_set_create_complete").wait(ChangeSetName=change["Id"])
    changes = cfn.describe_change_set(ChangeSetName=change["Id"])["Changes"]
    for item in changes:
        rc = item["ResourceChange"]
        print(f"  {rc['Action']} {rc['LogicalResourceId']} {rc['ResourceType']}")
    if any(item["ResourceChange"]["Action"] != "Add" for item in changes):
        raise Refused(f"{name}: a first create must be Add only")
    confirm(run, name, f"{name}: {len(changes)} changes above")
    cfn.execute_change_set(ChangeSetName=change["Id"], DisableRollback=True)
    cfn.get_waiter("stack_create_complete").wait(StackName=name)


def cmd_owner(run: Run) -> None:
    """O2 and O4 as the owner: aigp-packages, then the key and bootstrap stacks (rollback disabled)."""
    assert_account(run, run.owner_profile)
    packages(run)
    for step in FIRST_OWNER_STEPS:
        extra, profile = step_args(run, step)
        gated(run, "stack-step", [step], extra, profile)


def edition_steps(config: dict) -> set[str]:
    """Steps whose template declares an edition switch: they read the published hub bundle's edition."""
    from apps.console.infra.tools import host

    return {name for name, step in config["stack_steps"].items()
            if host.EDITION_PARAMETERS & set(host.load_planned_template(ROOT / step["template"]).get("Parameters", {}))}


def hub_head_version(run: Run, session=None) -> int:
    """The hub scope's published head version, 0 before the first publish."""
    import boto3  # lazy

    from apps.console.infra.tools import use_case_kit

    try:
        _, head = use_case_kit.control_head(session or boto3.Session(), console_stack=run.config["stacks"]["console"],
                                            scope_ref=f"hub:{run.environment}")
    except use_case_kit.NoControlHead:
        return 0
    return head.version


def publish_hub(run: Run) -> str:
    """Publish the hub control-set head as the next bundle head (signed bundle; demo_console.py hub-publish builds it
    from the head's in-effect values, PolicyEngineMode included: the control set is its only owner). The control set
    must be seeded (demo_console.py seed-hub) first. Returns the published PolicyEngineMode."""
    from apps.console.infra.tools import live_state  # lazy, as the other tools

    document = live_state.hub_head_document(run.config)
    source, mode = document["source"], document["edition"]["policy_engine_mode"]
    head = hub_head_version(run)
    digest = hashlib.sha256(json.dumps({**source, "mode": mode}, sort_keys=True).encode()).hexdigest()
    # shortcut: the last publish is remembered locally (build/, per machine); a head published elsewhere since then
    # differs in version, so it publishes again. Upgrade: compare with the head bundle's recorded ControlSetDigest.
    published = ROOT / "build/aigp-deploy" / f"{run.environment}-hub-published.json"
    last = json.loads(published.read_text(encoding="utf-8")) if published.is_file() else {}
    if head and last == {"version": head, "content_mode_sha256": digest}:
        print(f"SKIP seed: hub v{head} already holds control set hub@{source['version']} with PolicyEngineMode {mode}")
        return mode
    version = head + 1
    confirm(run, "seed", f"Publish control set hub@{source['version']} as {run.environment} hub v{version}, "
                         f"PolicyEngineMode {mode}")
    if tool(run, f"{TOOLS}.demo_console", ["hub-publish", "--environment", run.environment,
                                           "--no-canary"],
            run.config["live_runner"]["live_check_role"].replace("{environment}", run.environment)):  # hub-publish runs only as live-check (its profile has the role's name)
        raise Refused("demo_console.py hub-publish failed; see its output above")
    published.parent.mkdir(parents=True, exist_ok=True)
    published.write_text(json.dumps({"version": version, "content_mode_sha256": digest}) + "\n", encoding="utf-8")
    return mode


def cmd_up(run: Run) -> None:
    """O3 and T26. The Console first pass (identity add-only, artifacts, Console), every other demo.toml step in file
    order (owner steps as the owner; before the first step that reads the edition, hub v1 is published from the
    control-set head when no bundle head exists), then the Console again (it reads the Gateway outputs). Rollback disabled."""
    require_current_checkout(run)
    profile = deploy_profile(run)
    assert_account(run, profile)
    iam_gap_preflight(run)
    console = [*deploy_flags(run), "--disable-rollback", "--approvals", str(run.approvals)]
    gated(run, "up", up_steps(run.config), console, profile)
    warn_if_nothing_deployed(run)
    if run.only == "console":
        return
    if tool(run, HOST, host_args(run, "stack-inputs", "--inputs", str(run.inputs)), profile):
        raise Refused("host.py stack-inputs failed; see its output above")
    needs_edition = edition_steps(run.config)
    for step in [name for name in run.config["stack_steps"] if name not in FIRST_OWNER_STEPS]:
        if step in needs_edition and hub_head_version(run) == 0:
            publish_hub(run)
        extra, step_profile = step_args(run, step)
        gated(run, "stack-step", [step], extra, step_profile)
    gated(run, "up", up_steps(run.config), console, profile)
    warn_if_nothing_deployed(run)


def cmd_seed(run: Run) -> None:
    """T27: publish the hub (the next head version) with the control-set head's edition, as the scripted controller."""
    require_current_checkout(run)
    assert_account(run, None)
    publish_hub(run)


def foundation_mode(run: Run, session=None) -> str | None:
    import boto3  # lazy

    cfn = (session or boto3.Session()).client("cloudformation", region_name=run.config["region"],
                                              config=_client_config())
    found = cfn.describe_stacks(StackName=run.config["stacks"]["gateway_foundation"])["Stacks"][0]
    return {item["ParameterKey"]: item.get("ParameterValue") for item in found.get("Parameters", ())}.get("PolicyEngineMode")


def cmd_enforce(run: Run) -> None:
    """T29: publish the hub head (a Controller first saves deployment.edition.policy_engine_mode=ENFORCE in the hub
    control set), then update the foundation (its PolicyEngineMode is the edition's). A foundation already in ENFORCE
    is left alone (rerun safe); a head that is not ENFORCE is refused."""
    assert_account(run, None)
    if foundation_mode(run) == "ENFORCE":
        print("SKIP enforce: the foundation is already ENFORCE")
        return
    if publish_hub(run) != "ENFORCE":
        raise Refused("the hub control set's deployment.edition.policy_engine_mode is not ENFORCE; save it first")
    step = "demo-gw-foundation"
    extra, profile = step_args(run, step)
    gated(run, "stack-step", [step], extra, profile)


def cmd_web(run: Run) -> None:
    """A UI-only change: the web bundle alone (build_bundle --web-only, which refuses a changed backend), then
    host.py web (the assets and one invalidation, no stack update). Anything else needs up."""
    require_current_checkout(run)
    profile = deploy_profile(run)
    assert_account(run, profile)
    if tool(run, f"{TOOLS}.build_bundle", ["--web-only"], None):  # local build: no AWS call
        raise Refused("build_bundle --web-only refused or failed (a changed backend needs up); see its output above")
    if tool(run, HOST, host_args(run, "web"), profile):
        raise Refused("host.py web failed; see its output above")


def cmd_teardown(run: Run) -> None:
    """host.py teardown-plan --everything, the typed confirm of its digest, then down --everything --execute. The
    plan never holds the shared Cognito pool or its users; the identity stack's resources go only with that stack."""
    from apps.console.infra.tools import environment_teardown

    assert_account(run, run.owner_profile)
    if tool(run, HOST, host_args(run, "teardown-plan", "--everything"), run.owner_profile):
        raise Refused("host.py teardown-plan failed; see its output above")
    path = environment_teardown.plan_path(ROOT / "build/console", run.environment)
    plan = json.loads(path.read_text())
    token = f"{run.environment}:{plan['digest']}"
    confirm(run, token, f"Teardown plan above ({path})")
    if tool(run, HOST, host_args(run, "down", "--everything", "--execute", "--confirm", token), run.owner_profile):
        raise Refused("host.py down --everything failed; see its output above")


def cmd_delete_use_case(run: Run, session=None) -> None:
    """Plan everything the use case owns (use_case_delete.py), print it, take the use-case ref typed back, then delete
    in order with readback and append the deletion to the use case's audit chain. Runs as the owner (Admin)."""
    import boto3  # lazy

    from aigp_console_api.providers.aws.state import dynamo_console_state
    from apps.console.infra.tools import use_case_delete

    if not run.use_case or not run.use_case.startswith("use-case:"):
        raise Refused("delete-use-case needs --use-case use-case:<id>")
    assert_account(run, run.owner_profile)
    session = session or boto3.Session(profile_name=run.owner_profile, region_name=run.config["region"])
    region = run.config["region"]

    def clients(service):
        return session.client(service, region_name=region)

    console = run.config["stacks"]["console"]
    outputs = {item["OutputKey"]: item["OutputValue"] for item in clients("cloudformation").describe_stacks(
        StackName=console)["Stacks"][0].get("Outputs", ())}
    state = dynamo_console_state(table_name=outputs["ConsoleStateTableName"], region_name=region, session=session)
    found = use_case_delete.plan(clients, state, use_case_ref=run.use_case, console_stack=console,
                                 pool_id=outputs["ConsoleUserPoolId"], environment=run.environment)
    print(use_case_delete.plan_text(found))
    if found["refused"]:
        raise Refused("the plan is refused; nothing was deleted")
    confirm(run, run.use_case, f"Delete everything above for {run.use_case}")
    caller = clients("sts").get_caller_identity()["Arn"]
    try:
        done = use_case_delete.execute(found, clients, state, values=environment_teardown_settings(run.config),
                                       actor=f"actor:{caller}")
    except use_case_delete.DeleteRefused as error:
        raise Refused(str(error)) from error
    for line in done:
        print(f"  {line}")
    left = use_case_delete.plan(clients, state, use_case_ref=run.use_case, console_stack=console,
                                pool_id=outputs["ConsoleUserPoolId"], environment=run.environment)
    table = use_case_delete.handlers(state)
    remaining = [f"{item['type']} {item['id']}" for item in left["delete"]
                 if table[item["type"]]["state"](clients, item) == "present"]
    if remaining:
        raise Refused("readback: these remain: " + "; ".join(remaining))
    dropped = forget_inputs(run)
    if dropped:
        print(f"FORGOT {run.use_case} in {run.inputs}: {', '.join(dropped)}")
    slots = [item["id"] for item in found["delete"] if item["type"] == use_case_delete.ROUTE_SLOT]
    if slots:
        print(f"READBACK {run.use_case}: model-route profile slots empty: {', '.join(slots)}")
    print(f"READBACK {run.use_case}: nothing it owned remains")


def forget_inputs(run: Run) -> list[str]:
    """Drop every stack-inputs.json value naming the deleted use case (its id or ref, e.g. a model-routes
    Route<N>UseCase<M> slot): the stack no longer holds it, and the next stack-inputs refuses a value it cannot read."""
    from apps.console.infra.tools import host

    if not run.inputs.is_file():
        return []
    names = {run.use_case, run.use_case.removeprefix("use-case:")}
    inputs = json.loads(run.inputs.read_text())
    dropped = [f"{step}.{key}" for step, values in inputs.items() for key, value in values.items()
               if isinstance(value, str) and value in names]
    if dropped:
        host.save(run.inputs, {step: {key: value for key, value in values.items()
                                      if not (isinstance(value, str) and value in names)}
                               for step, values in inputs.items()})
    return dropped


def environment_teardown_settings(config: dict) -> dict:
    from apps.console.infra.tools import environment_teardown

    return environment_teardown.settings(config)


# --- the active Gateway record and the Gateway / policy-engine swap ----------------------------------------------
# The record (gateway_binding.GatewayRecord) names the live Gateway and engine; only these commands write it.
# CloudFormation keeps owning the Gateway, engine, targets and log deliveries. A Gateway Name change renames in place,
# so swap-gateway flips the foundation's ActiveGatewaySlot (slot A "Gateway", slot B "GatewayB"); both Gateways and
# the engine are Retained, so a swap never deletes the old one.
SWAP_STEPS = ("demo-gw-foundation", "demo-model-routes")
ENGINE_STEPS = ("demo-gw-foundation",)
# What a swap's --yes may replace: the Retained Gateway and engine and what names the Gateway (demo.toml allow_replacement
# limits the logical IDs; a log group is Retained too). Anything else still needs the typed confirmation.
SWAP_REPLACEABLE = ("AWS::BedrockAgentCore::Gateway", "AWS::BedrockAgentCore::PolicyEngine",
                    "AWS::BedrockAgentCore::GatewayRateLimit", "AWS::BedrockAgentCore::GatewayTarget",
                    "AWS::BedrockAgentCore::GatewayRule", "AWS::Logs::LogGroup", "AWS::Logs::DeliverySource",
                    "AWS::Logs::DeliveryDestination", "AWS::Logs::Delivery", "AWS::AppConfig::ExtensionAssociation")


@dataclass
class SwapEffects:
    """The AWS effects of a swap (tests fake them). ``use_cases`` lists the onboarded use_case_refs;
    ``update_use_case`` and ``run_settings`` drive one use case's stack update and settings run."""
    ssm: object
    cfn: object
    control: object
    caller: str
    use_cases: Callable[[], list[str]]
    update_use_case: Callable[[str], None] | None = None
    run_settings: Callable[[str], None] | None = None


def record_parameter(run: Run) -> str:
    return run.config["gateway"]["active_parameter"].replace("{environment}", run.environment)


def read_record(run: Run, ssm):
    from aigp_console_api.gateway_binding import GatewayRecord

    name = record_parameter(run)
    try:
        raw = ssm.get_parameter(Name=name)["Parameter"]["Value"]
    except ssm.exceptions.ParameterNotFound:
        return None
    return GatewayRecord.parse(raw)


def foundation_record(run: Run, effects: SwapEffects, *, version: int, previous: str):
    """A record of the foundation stack's live outputs (never a literal), validated before anything writes it."""
    from aigp_console_api.gateway_binding import GatewayRecord

    stack = effects.cfn.describe_stacks(StackName=run.config["stacks"]["gateway_foundation"])["Stacks"][0]
    outputs = {item["OutputKey"]: item["OutputValue"] for item in stack.get("Outputs", ())}
    missing = [key for key in ("GatewayId", "GatewayArn", "PolicyEngineId", "PolicyEngineArn") if not outputs.get(key)]
    if missing:
        raise Refused(f"{stack['StackName']} has no output {', '.join(missing)}; nothing written")
    url = outputs.get("GatewayUrl") or effects.control.get_gateway(gatewayIdentifier=outputs["GatewayId"])["gatewayUrl"]
    return GatewayRecord.parse({
        "version": version, "gateway_id": outputs["GatewayId"], "gateway_arn": outputs["GatewayArn"],
        "gateway_url": url, "policy_engine_id": outputs["PolicyEngineId"],
        "policy_engine_arn": outputs["PolicyEngineArn"], "previous_gateway_id": previous,
        "updated_at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()), "updated_by": effects.caller})


def write_record(run: Run, effects: SwapEffects, record, *, overwrite: bool) -> None:
    effects.ssm.put_parameter(Name=record_parameter(run), Type="String", Value=record.as_json(), Overwrite=overwrite,
                              Description="AIGP active Gateway and policy engine (written by aigp_deploy only)")
    print(f"RECORD {record_parameter(run)} v{record.version}: Gateway {record.gateway_id}, "
          f"engine {record.policy_engine_id}")


def receipt(run: Run, kind: str, body: dict) -> Path:
    path = (ROOT / run.config["live_runner"]["receipts_dir"] / run.environment
            / f"{kind}-{time.strftime('%Y%m%dT%H%M%SZ', time.gmtime())}.json")
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(body, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    print(f"RECEIPT {path}")
    return path


def _swap_effects(run: Run) -> SwapEffects:
    import boto3  # lazy

    from aigp_console_api.providers.aws.state import dynamo_console_state

    session = boto3.Session(profile_name=deploy_profile(run), region_name=run.config["region"])
    cfn = session.client("cloudformation", config=_client_config())

    def use_cases():
        outputs = {item["OutputKey"]: item["OutputValue"] for item in cfn.describe_stacks(
            StackName=run.config["stacks"]["console"])["Stacks"][0].get("Outputs", ())}
        state = dynamo_console_state(table_name=outputs["ConsoleStateTableName"], region_name=run.config["region"],
                                     session=session)
        return sorted(f"use-case:{key}" for key in state.use_cases)
    return SwapEffects(ssm=session.client("ssm", config=_client_config()), cfn=cfn,
                       control=session.client("bedrock-agentcore-control", config=_client_config()),
                       caller=session.client("sts", config=_client_config()).get_caller_identity()["Arn"],
                       use_cases=use_cases)


def cmd_gateway_record(run: Run, effects: SwapEffects | None = None) -> None:
    """--init: seed the record from the live foundation outputs; refuses when a record exists (swap writes it then)."""
    if not run.init:
        raise Refused("gateway-record needs --init (seed once); swap-gateway and swap-engine write it afterwards")
    assert_account(run, deploy_profile(run))
    effects = effects or _swap_effects(run)
    if read_record(run, effects.ssm) is not None:
        raise Refused(f"{record_parameter(run)} already exists; nothing written (swap-gateway or swap-engine update it)")
    record = foundation_record(run, effects, version=1, previous="")
    write_record(run, effects, record, overwrite=False)
    receipt(run, "gateway-record-init", {"parameter": record_parameter(run), "record": json.loads(record.as_json())})


def readback(run: Run, effects: SwapEffects, record) -> dict:
    """Gateway READY, every target READY, every policy on the engine ACTIVE; anything else fails closed."""
    from apps.console.infra.tools import environment_teardown as teardown

    gateway = effects.control.get_gateway(gatewayIdentifier=record.gateway_id)["status"]
    targets = {item["name"]: item["status"] for item in teardown._pages(
        effects.control, "list_gateway_targets", "items", gatewayIdentifier=record.gateway_id)}
    policies = {item["name"]: item["status"] for item in teardown._pages(
        effects.control, "list_policies", "policies", policyEngineId=record.policy_engine_id)}
    found = {"gateway": gateway, "targets": targets, "policies": policies}
    bad = ([f"Gateway {record.gateway_id} {gateway}"] if gateway != "READY" else []) + [
        f"target {name} {status}" for name, status in targets.items() if status != "READY"] + [
        f"policy {name} {status}" for name, status in policies.items() if status != "ACTIVE"]
    if bad:
        receipt(run, "gateway-swap-readback-failed", found)
        raise Refused("readback: " + "; ".join(bad))
    print(f"READBACK Gateway {record.gateway_id} READY, {len(targets)} targets READY, {len(policies)} policies ACTIVE")
    return found


def swap(run: Run, kind: str, effects: SwapEffects | None = None) -> None:
    """swap-gateway / swap-engine: stack steps, then the record, then each use case's settings run, then readback."""
    require_current_checkout(run)
    assert_account(run, deploy_profile(run))
    effects = effects or _swap_effects(run)
    current = read_record(run, effects.ssm)
    if current is None:
        raise Refused(f"{record_parameter(run)} does not exist; seed it first: aigp_deploy gateway-record --init")
    foundation = run.config["gateway"]["foundation"]
    if kind == "gateway":  # a Gateway Name change renames in place, so a swap flips the slot (shared-services.yaml)
        field, live = "ActiveGatewaySlot", current.gateway_id
        wanted = foundation["GatewayBName" if foundation["ActiveGatewaySlot"] == "B" else "GatewayName"]
    else:
        field, live, wanted = "PolicyEngineName", current.policy_engine_id, foundation["PolicyEngineName"]
    if wanted == live.rsplit("-", 1)[0]:
        raise Refused(f"[gateway.foundation] {field} names {wanted}, the record's {live} already: change it first")
    use_cases = effects.use_cases()
    if use_cases and not (effects.update_use_case and effects.run_settings):
        # shortcut: the use-case stack update and settings run are the Console's Execute paths; this tool does not
        # drive them yet. Upgrade when a swap must run with use cases onboarded.
        raise Refused(f"{len(use_cases)} use cases are onboarded ({', '.join(use_cases)}); this tool cannot yet "
                      "update their stacks and settings, nothing ran")
    if not use_cases:
        print("SKIP use cases: none is onboarded, so no use-case stack update and no settings re-run")
    steps = SWAP_STEPS if kind == "gateway" else ENGINE_STEPS
    if tool(run, HOST, host_args(run, "stack-inputs", "--inputs", str(run.inputs)), deploy_profile(run)):
        raise Refused("host.py stack-inputs failed; see its output above")
    for step in steps:
        extra, profile = step_args(run, step)
        gated(run, "stack-step", [step], extra, profile, SWAP_REPLACEABLE)
    for ref in use_cases:
        effects.update_use_case(ref)
    previous = current.gateway_id if kind == "gateway" else current.previous_gateway_id
    record = foundation_record(run, effects, version=current.version + 1, previous=previous)
    if kind == "gateway" and record.gateway_id == current.gateway_id:
        raise Refused(f"the foundation still outputs Gateway {current.gateway_id}; the record is unchanged")
    if kind == "engine" and record.policy_engine_id == current.policy_engine_id:
        raise Refused(f"the foundation still outputs engine {current.policy_engine_id}; the record is unchanged")
    write_record(run, effects, record, overwrite=True)
    for ref in use_cases:
        effects.run_settings(ref)
    found = readback(run, effects, record)
    old = current.gateway_id if kind == "gateway" else current.policy_engine_id
    print(f"KEPT the old {'Gateway' if kind == 'gateway' else 'policy engine'} {old} (Retained, never deleted)")
    receipt(run, f"{kind}-swap", {"steps": list(steps), "use_cases": use_cases, "old": json.loads(current.as_json()),
                                  "new": json.loads(record.as_json()), "readback": found})


def cmd_swap_gateway(run: Run) -> None:
    swap(run, "gateway")


def cmd_swap_engine(run: Run) -> None:
    swap(run, "engine")


def cmd_delete_gateway(run: Run, effects: SwapEffects | None = None, logs=None) -> None:
    """Delete a Gateway the foundation no longer owns (a retired slot, Retained): refuses the record's active Gateway,
    one still in the foundation stack, and one with targets; deletes its leftover log deliveries and sources first."""
    gateway_id = run.gateway or ""
    if not run.yes:
        raise Refused("delete-gateway deletes a live Gateway: pass --yes")
    assert_account(run, deploy_profile(run))
    if effects is None:
        effects = _swap_effects(run)
        import boto3  # lazy

        logs = boto3.Session(profile_name=deploy_profile(run), region_name=run.config["region"]).client(
            "logs", config=_client_config())
    record = read_record(run, effects.ssm)
    if record is None or gateway_id in {record.gateway_id, ""}:
        raise Refused(f"Gateway {gateway_id or '(none)'} is the active one (or no record exists); nothing deleted")
    stack = run.config["stacks"]["gateway_foundation"]
    owned = {item["PhysicalResourceId"] for item in effects.cfn.describe_stack_resources(StackName=stack)[
        "StackResources"] if item["ResourceType"] == "AWS::BedrockAgentCore::Gateway"}
    if gateway_id in owned:
        raise Refused(f"{stack} still owns Gateway {gateway_id}: empty its slot name and deploy the foundation first")
    from apps.console.infra.tools import environment_teardown as teardown

    arn = effects.control.get_gateway(gatewayIdentifier=gateway_id)["gatewayArn"]
    targets = teardown._pages(effects.control, "list_gateway_targets", "items", gatewayIdentifier=gateway_id)
    if targets:
        raise Refused(f"Gateway {gateway_id} has {len(targets)} targets; nothing deleted")
    sources = [item["name"] for item in teardown._pages(logs, "describe_delivery_sources", "deliverySources")
               if arn in item.get("resourceArns", ())]
    deliveries = [item["id"] for item in teardown._pages(logs, "describe_deliveries", "deliveries")
                  if item.get("deliverySourceName") in sources]
    for delivery in deliveries:
        logs.delete_delivery(id=delivery)
    for name in sources:
        logs.delete_delivery_source(name=name)
    effects.control.delete_gateway(gatewayIdentifier=gateway_id)
    print(f"DELETED Gateway {gateway_id} ({len(deliveries)} deliveries, {len(sources)} delivery sources first)")
    receipt(run, "gateway-delete", {"gateway_id": gateway_id, "gateway_arn": arn, "active": record.gateway_id,
                                    "deliveries": deliveries, "delivery_sources": sources, "by": effects.caller})


def plan_steps(run: Run) -> list[str]:
    """The stack steps ``run.plan_for`` runs, in its order (cmd_up's loop, SWAP_STEPS, ENGINE_STEPS)."""
    if run.plan_for == "up":
        return [name for name in run.config["stack_steps"] if name not in FIRST_OWNER_STEPS]
    return list(SWAP_STEPS if run.plan_for == "swap-gateway" else ENGINE_STEPS)


def cmd_plan(run: Run) -> None:
    """Each stack step the command would run: host.py stack-step --plan-only (change set, the same pre-deploy check,
    change set deleted), then one table. Never executes, approves, or writes the record, settings runs or receipts."""
    if run.plan_for not in {"up", "swap-gateway", "swap-engine"}:
        raise Refused("plan needs --for up, swap-gateway or swap-engine")
    assert_account(run, deploy_profile(run))
    report = ROOT / run.config["live_runner"]["receipts_dir"] / run.environment / "plan-report.jsonl"
    report.parent.mkdir(parents=True, exist_ok=True)
    report.unlink(missing_ok=True)
    # The steps read a fresh inputs file, as the real command's stack-inputs gives them: a scratch copy, so plan never
    # rewrites the real one.
    inputs = report.with_name("plan-stack-inputs.json")
    inputs.write_text(run.inputs.read_text() if run.inputs.is_file() else "{}")
    if tool(run, HOST, host_args(run, "stack-inputs", "--inputs", str(inputs)), deploy_profile(run)):
        raise Refused("host.py stack-inputs failed; see its output above")
    run.inputs, codes = inputs, {}
    for step in plan_steps(run):
        extra, profile = step_args(run, step)
        extra = [arg for index, arg in enumerate(extra) if arg != "--approvals" and extra[index - 1] != "--approvals"
                 and arg != "--disable-rollback"]
        codes[step] = tool(run, HOST, host_args(run, "stack-step", *extra, "--plan-only", "--plan-report", str(report)),
                           profile)
    rows = {row["step"]: row for row in map(json.loads, report.read_text().splitlines())} if report.is_file() else {}
    print("step | change summary | check passed? | problems")
    failed = []
    for step, code in codes.items():
        row = rows.get(step) or {"status": f"exit {code}", "passed": False, "changes": {},
                                 "problems": [f"host.py stopped before the check (exit {code}); see its output above"]}
        changes = "; ".join(f"{action} {len(names)}: {', '.join(names)}" for action, names in row["changes"].items()
                            if names) or ("busy" if row["status"] == "busy" else "no changes")
        print(f"{step} | {changes} | {'yes' if row['passed'] else 'NO'} ({row['status']}) | "
              f"{' / '.join(row['problems']) or '-'}")
        if not row["passed"]:
            failed.append(step)
    if run.plan_for == "up":
        print("NOT PLANNED: up's Console pass (identity, artifacts, Console) has no plan-only path yet")
    print(f"PLAN REPORT {report}")
    if failed:
        raise Refused(f"{', '.join(failed)} would fail; nothing was executed")


COMMANDS = {"owner": cmd_owner, "up": cmd_up, "seed": cmd_seed, "enforce": cmd_enforce,
            "teardown": cmd_teardown, "delete-use-case": cmd_delete_use_case, "web": cmd_web,
            "gateway-record": cmd_gateway_record, "swap-gateway": cmd_swap_gateway, "swap-engine": cmd_swap_engine,
            "delete-gateway": cmd_delete_gateway, "plan": cmd_plan}


def main(argv=None) -> int:
    from apps.console.infra.tools import live_state

    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("command", choices=list(COMMANDS))
    parser.add_argument("--environment", required=True)
    parser.add_argument("--yes", action="store_true", help="skip the typed confirmations (the change sets still print)")
    parser.add_argument("--use-case", help="delete-use-case: the use_case_ref (use-case:<id>) to delete")
    parser.add_argument("--owner-profile", help="owner and teardown: the owner's own AWS profile")
    parser.add_argument("--gateway", help="delete-gateway: the Gateway ID to delete (never the active one)")
    parser.add_argument("--init", action="store_true", help="gateway-record: seed the record from the live foundation")
    parser.add_argument("--only", choices=["console"],
                        help="up: run only the Console pass (identity, artifacts, Console), no other stack step")
    parser.add_argument("--deploy-role", choices=["executor", "live-check", "owner"],
                        help="who deploys up's stacks (default: owner for the owner command, else executor: a broad "
                             "demo role, else the owner)")
    parser.add_argument("--for", dest="plan_for", choices=["up", "swap-gateway", "swap-engine"],
                        help="plan: the command whose stack steps to check")
    args = parser.parse_args(argv)
    run = Run(args.environment, live_state.environment_config(args.environment), yes=args.yes,
              owner_profile=args.owner_profile, use_case=args.use_case, only=args.only, init=args.init, gateway=args.gateway,
              plan_for=args.plan_for)
    if args.only and args.command != "up":
        parser.error("--only belongs to up")
    try:
        run.deploy_role = resolve_deploy_role(run, args.deploy_role or ("owner" if args.command == "owner" else "executor"))
        COMMANDS[args.command](run)
    except Refused as refused:
        print(f"STOPPED: {refused}", file=sys.stderr)
        return 1
    print(f"DONE {args.command}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
