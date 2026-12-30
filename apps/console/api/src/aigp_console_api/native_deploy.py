"""Execute > Deploy approved stack (W5c): the Console deploys the one approved CloudFormation template as the executor.

The template is the candidate's own text; its SHA-256 must equal the approved template digest, or nothing is created
(fail closed). The change set is created with the candidate's parameters (Console placeholders filled), shown, and run
only when the Executor clicks Execute. Every AWS call uses the executor role (sts:AssumeRole); boto3 is imported
lazily and the session factory is injectable, so importing this module makes no AWS client.

The same executor session asks one question through the Gateway as the use case's caller client (``ask``), so the
journey needs no shell step after the deploy.
"""
from __future__ import annotations

import hashlib
import json
import re
import secrets
import time
import urllib.parse
import urllib.request
from collections.abc import Callable
from datetime import UTC, datetime

import yaml

from aigp_console_api.native_contracts import (
    NativeApproval,
    NativeCandidate,
    StackDeployState,
    StackEvent,
    StackProgress,
)
from aigp_console_api.native_stack_checks import _Loader

TEMPLATE_BODY_LIMIT = 51_200  # CreateChangeSet TemplateBody; a larger template needs TemplateURL (not built)
CAPABILITIES = ["CAPABILITY_IAM", "CAPABILITY_NAMED_IAM"]
DIGEST_TAG = "aigp:approved-digest"  # the stack tag each change set sets to the approved template digest
_PLACEHOLDER = re.compile(r"\{\{([a-z_]+)(?::([A-Za-z0-9]+))?\}\}")
# CloudWatch Logs RetentionInDays accepts only these; an in-effect minimum rounds up to the next one (tighter).
LOG_RETENTION_DAYS = (1, 3, 5, 7, 14, 30, 60, 90, 120, 150, 180, 365, 400, 545, 731, 1096, 1827, 2192, 2557, 2922,
                      3288, 3653)


class DeployRefused(ValueError):
    """Nothing was created or changed; the reason says why."""


def caller_name(use_case_id: str, environment: str) -> str:
    """The use case's Gateway caller client and its Token Vault provider: the one name both are created and deleted by."""
    return f"{use_case_id}-{environment}-caller"


def change_set_name(approval: NativeApproval) -> str:
    return f"aigp-v{approval.version}-{approval.stack_artifact.template_digest.removeprefix('sha256:')[:12]}"


class StackDeploy:
    """``session()`` returns a boto3 Session as the executor role; ``values`` the Console placeholders it knows."""

    def __init__(self, *, session: Callable[[], object], values: Callable[[str], dict[str, str]], tags: dict[str, str],
                 clock: Callable[[], datetime] = lambda: datetime.now(UTC), routes: dict | None = None,
                 controls: Callable[[str], dict] | None = None, links: dict[str, str] | None = None) -> None:
        self.session, self.values, self.tags, self.clock = session, values, tags, clock
        self.links = links or {}  # region, settings_function, worker_function: the page's deep-link values
        self.routes = routes  # native_model_routes config (AIGP_MODEL_ROUTES); None: a route cannot be created
        self.controls = controls  # the use case's control-set values in effect (control_sets.in_effect)

    def _client(self, service: str):
        return self.session().client(service)

    def parameters(self, candidate: NativeCandidate, use_case_ref: str) -> list[dict]:
        known = self.values(use_case_ref)
        outputs: dict[str, str] = {}

        def fill(match: re.Match) -> str:
            name, key = match.group(1), match.group(2)
            if name == "identity" and key:
                if not outputs:
                    stack = self._client("cloudformation").describe_stacks(StackName=known["identity_stack"])["Stacks"][0]
                    outputs.update({item["OutputKey"]: item["OutputValue"] for item in stack.get("Outputs") or ()})
                if key not in outputs:
                    raise DeployRefused(f"{known['identity_stack']} has no output {key}")
                return outputs[key]
            if name not in known or not known[name]:
                raise DeployRefused(f"No value for the stack parameter placeholder {{{{{name}}}}}")
            return known[name]

        return [{"ParameterKey": item.key, "ParameterValue": _PLACEHOLDER.sub(fill, item.value)}
                for item in candidate.stack_parameters]

    def _template(self, approval: NativeApproval, candidate: NativeCandidate | None) -> str:
        text = candidate.stack_template if candidate else None
        if not text:
            raise DeployRefused("The candidate carries no template text: nothing to deploy")
        if "sha256:" + hashlib.sha256(text.encode()).hexdigest() != approval.stack_artifact.template_digest:
            raise DeployRefused("The template's SHA-256 is not the approved template digest: nothing was created")
        if len(text.encode()) > TEMPLATE_BODY_LIMIT:
            raise DeployRefused(f"The template is over {TEMPLATE_BODY_LIMIT} bytes (TemplateBody); not supported yet")
        return text

    def _stack(self, cfn, name: str) -> dict | None:
        try:
            return cfn.describe_stacks(StackName=name)["Stacks"][0]
        except Exception as error:
            if "does not exist" in str(error):
                return None
            raise

    def create_change_set(self, approval: NativeApproval, candidate: NativeCandidate | None,
                          poll: bool = False) -> StackDeployState:
        """Create the change set. The use case's own profile on its model route first (and a new route with it): the call starts the routes-stack update and answers
        ``route_pending``; the caller calls again with ``poll`` (which never starts an update) until the route is live,
        then the change set is created in that same call. A routes stack that failed refuses with its reason."""
        template = self._template(approval, candidate)
        cfn, name = self._client("cloudformation"), approval.stack_artifact.stack_name
        filled = self._route(cfn, candidate.settings_artifact.model_route, template, poll, approval)
        if isinstance(filled, StackDeployState):
            return filled
        filled = {**filled, **self._caller(template, approval.use_case_ref)}
        filled.update(self._in_effect(template, candidate, approval.use_case_ref))
        stack = self._stack(cfn, name)
        kind = "CREATE" if stack is None or stack["StackStatus"] == "REVIEW_IN_PROGRESS" else "UPDATE"
        tags = {**self.tags, "aigp:use-case-ref": approval.use_case_ref,
                DIGEST_TAG: approval.stack_artifact.template_digest}
        cfn.create_change_set(StackName=name, ChangeSetName=change_set_name(approval), ChangeSetType=kind,
                              TemplateBody=template, Parameters=[
                                  *(item for item in self.parameters(candidate, approval.use_case_ref)
                                    if item["ParameterKey"] not in filled),
                                  *({"ParameterKey": key, "ParameterValue": value} for key, value in filled.items())],
                              Capabilities=CAPABILITIES, Tags=[{"Key": k, "Value": v} for k, v in tags.items()],
                              Description=f"{approval.use_case_ref} v{approval.version} (approved template)")
        return self.state(approval)

    def _caller(self, template: str, use_case_ref: str) -> dict[str, str]:
        """GatewayCallerProvider, when the template declares it: the caller client's provider (``caller_name``), so the
        kit never spells the name."""
        from aigp_console_api import native_model_routes

        if "GatewayCallerProvider" not in native_model_routes.declared_parameters(template):
            return {}
        environment = self.values(use_case_ref).get("environment", "")
        if not environment:
            raise DeployRefused(f"No environment for {use_case_ref}: GatewayCallerProvider cannot be named")
        return {"GatewayCallerProvider": caller_name(use_case_ref.removeprefix("use-case:"), environment)}

    def _in_effect(self, template: str, candidate: NativeCandidate, use_case_ref: str) -> dict[str, str]:
        """The stack parameters a control set tightens (only those the template declares): log retention at least
        the value in effect, each Guardrail strength at least the value in effect. A stronger strength changes the
        GuardrailVersion's description, so the use case's own Guardrail gets a new numbered version."""
        if self.controls is None:
            return {}
        from aigp_console_api import native_model_routes
        from aigp_console_api.spokes import (
            CONTENT_FILTER_STRENGTH,
            PROMPT_ATTACK_STRENGTH,
            RETENTION_DAYS,
            STRENGTHS,
        )

        controls = self.controls(use_case_ref)
        declared = set(native_model_routes.declared_parameters(template))
        own = {item.key: item.value for item in candidate.stack_parameters}
        filled = {}
        if "LogRetentionDays" in declared and (days := controls.get(RETENTION_DAYS)) is not None:
            asked = int(own["LogRetentionDays"]) if own.get("LogRetentionDays", "").isdigit() else 0
            floor = max(asked, int(days))
            fit = next((item for item in LOG_RETENTION_DAYS if item >= floor), None)
            if fit is None:
                raise DeployRefused(f"{RETENTION_DAYS} {days} is above the longest log retention CloudWatch allows")
            filled["LogRetentionDays"] = str(fit)
        for key, field in (("GuardrailPromptAttackStrength", PROMPT_ATTACK_STRENGTH),
                           ("GuardrailContentFilterStrength", CONTENT_FILTER_STRENGTH)):
            if key in declared and (strength := controls.get(field)) in STRENGTHS:
                asked = own.get(key) if own.get(key) in STRENGTHS else "NONE"
                filled[key] = max(asked, strength, key=STRENGTHS.index)
        return filled

    def _route(self, cfn, route, template: str, poll: bool, approval: NativeApproval):
        """The approved model route's parameter values once it is live (only those the template declares, so the
        approved text and digest stay); a StackDeployState with ``route_pending`` while the routes stack creates it."""
        if route is None:
            return {}
        if self.routes is None:
            raise DeployRefused("The candidate names a model route and no routes stack is configured (AIGP_MODEL_ROUTES)")
        from aigp_console_api import native_model_routes

        stack_name = self.routes["stack_name"]
        at = native_model_routes.progress(cfn, self.routes, route, approval.use_case_ref)
        if not at["present"] and not at["busy"]:
            if poll:  # the update this deploy started is gone: it rolled back
                raise DeployRefused(f"{route.route_ref} was not created in {stack_name} ({at['status']}): "
                                    f"{at['reason'] or 'the route or use-case slot is empty'}")
            try:
                native_model_routes.create(cfn, self.routes, route, approval.use_case_ref)
            except native_model_routes.RouteRefused as error:
                raise DeployRefused(str(error)) from error
            at = {**at, "busy": True, "status": "UPDATE_IN_PROGRESS"}
        if at["busy"]:
            return StackDeployState(use_case_ref=approval.use_case_ref, stack_name=approval.stack_artifact.stack_name,
                                    change_set_name=change_set_name(approval), route_pending=True,
                                    route_ref=route.route_ref,
                                    route_status=at["status"], observed_at=self.clock())
        if at["arn"] is None:
            raise DeployRefused(f"{route.route_ref} is not live in {stack_name} ({at['status']}): "
                                f"{at['reason'] or 'no profile output for its use-case slot'}")
        declared = set(native_model_routes.declared_parameters(template))
        return {key: value for key, value in (("ModelRouteTarget", route.target_name),
                                              ("ModelRouteModelArn", at["arn"])) if key in declared}

    def execute(self, approval: NativeApproval) -> StackDeployState:
        self._client("cloudformation").execute_change_set(StackName=approval.stack_artifact.stack_name,
                                                          ChangeSetName=change_set_name(approval))
        return self.state(approval)

    def retire(self, approval: NativeApproval) -> StackDeployState:
        """Retire: delete the generation's stack. CloudFormation keeps each resource whose DeletionPolicy is Retain
        (the developer's template decides); AIGP chooses nothing."""
        self._client("cloudformation").delete_stack(StackName=approval.stack_artifact.stack_name)
        return self.state(approval)

    def state(self, approval: NativeApproval, candidate: NativeCandidate | None = None) -> StackDeployState:
        """The change set (status, reason, changes) and the stack (status, the first failure reason verbatim)."""
        cfn, name = self._client("cloudformation"), approval.stack_artifact.stack_name
        base = {"use_case_ref": approval.use_case_ref, "stack_name": name, "change_set_name": change_set_name(approval),
                "observed_at": self.clock(), "edges": template_edges(candidate.stack_template if candidate else None),
                **{key: value for key, value in self.links.items() if value}}
        stack = self._stack(cfn, name)
        if stack is None:
            return StackDeployState(**base)
        change = {}
        try:
            change = cfn.describe_change_set(StackName=name, ChangeSetName=change_set_name(approval))
        except Exception as error:
            if "does not exist" not in str(error) and "ChangeSetNotFound" not in str(error):
                raise
            # CloudFormation drops a change set once it executed (live, 29 Dec): a stack past review that carries
            # the approved digest tag ran the approved change set, so a reopened page resumes after the deploy.
            tags = {item.get("Key"): item.get("Value") for item in stack.get("Tags") or ()}
            if stack["StackStatus"] != "REVIEW_IN_PROGRESS" \
                    and tags.get(DIGEST_TAG) == approval.stack_artifact.template_digest:
                change = {"ExecutionStatus": "EXECUTE_COMPLETE"}
        changes = tuple(f"{item['ResourceChange']['Action']} {item['ResourceChange']['LogicalResourceId']} "
                        f"{item['ResourceChange']['ResourceType']}" for item in change.get("Changes") or ())
        reason, progress, status = None, None, stack["StackStatus"]
        failing = status.endswith(("FAILED", "ROLLBACK_COMPLETE", "ROLLBACK_IN_PROGRESS"))
        physical: dict[str, str] = {}
        # Busy, failed or finished: the last events too, so a finished stack's tiles keep their durations.
        if status != "REVIEW_IN_PROGRESS":
            events = cfn.describe_stack_events(StackName=name).get("StackEvents") or ()  # newest first
            if failing:
                failed = [item for item in events if item.get("ResourceStatus", "").endswith("FAILED")]
                reason = (f"{failed[-1]['LogicalResourceId']}: {failed[-1].get('ResourceStatusReason')}" if failed
                          else stack.get("StackStatusReason"))
            resources = [item for item in cfn.describe_stack_resources(StackName=name).get("StackResources") or ()
                         if item.get("LogicalResourceId") != name]
            progress = self._progress(resources, events, len(change.get("Changes") or ()))
            physical = {item["LogicalResourceId"]: item["PhysicalResourceId"] for item in resources
                        if item.get("PhysicalResourceId")}
        functions = custom_functions(candidate.stack_template if candidate else None, physical)
        return StackDeployState(**base, custom_functions=functions, change_set_status=change.get("Status"),
                                change_set_reason=change.get("StatusReason"), changes=changes[:200],
                                parameters=tuple(f"{item['ParameterKey']}={item.get('ParameterValue', '')}"
                                                 for item in change.get("Parameters") or ())[:200],
                                execution_status=change.get("ExecutionStatus"), stack_status=status,
                                stack_reason=reason, progress=progress)

    @staticmethod
    def _progress(resources: list[dict], events, changes: int) -> StackProgress:
        """Resources done out of the change set's total (the resources listed so far when that is larger)."""
        done = sum(1 for item in resources if item.get("ResourceStatus", "").endswith("_COMPLETE"))
        busy = tuple(item["LogicalResourceId"] for item in resources
                     if item.get("ResourceStatus", "").endswith("IN_PROGRESS"))
        newest = events[0] if events else None
        return StackProgress(resources_total=max(changes, len(resources)), resources_complete=done, in_progress=busy,
                             latest_event=StackEvent(logical_id=newest["LogicalResourceId"],
                                                     status=newest["ResourceStatus"],
                                                     reason=newest.get("ResourceStatusReason"),
                                                     at=newest["Timestamp"]) if newest else None,
                             events=tuple(_event(item) for item in events[:100]))

    def ask(self, *, pool_id: str, client_id: str, gateway_url: str, target: str, question: str,
            max_tokens: int | None = None) -> dict:
        """One question through the Gateway as the caller client (client credentials); the secret never leaves."""
        cognito = self._client("cognito-idp")
        client = cognito.describe_user_pool_client(UserPoolId=pool_id, ClientId=client_id)["UserPoolClient"]
        domain = cognito.describe_user_pool(UserPoolId=pool_id)["UserPool"]["Domain"]
        region = pool_id.split("_", 1)[0]
        form = urllib.parse.urlencode({"grant_type": "client_credentials",
                                       "scope": " ".join(client.get("AllowedOAuthScopes") or ())}).encode()
        request = urllib.request.Request(f"https://{domain}.auth.{region}.amazoncognito.com/oauth2/token", data=form,
                                         headers={"Content-Type": "application/x-www-form-urlencoded"})
        request.add_unredirected_header("Authorization", "Basic " + __import__("base64").b64encode(
            f"{client_id}:{client['ClientSecret']}".encode()).decode())
        with urllib.request.urlopen(request, timeout=10) as response:  # noqa: S310 - the pool's own HTTPS domain
            token = json.load(response)["access_token"]
        # The Console starts the trace so the reply can name it: the Gateway passes it to the Runtime (live 29 Dec).
        trace = f"{int(time.time()):08x}{secrets.token_hex(12)}"
        call = urllib.request.Request(f"{gateway_url.rstrip('/')}/{target}/invocations",
                                      data=json.dumps({"prompt": question, **(
                                          {"max_tokens": max_tokens} if max_tokens else {})}).encode(),
                                      headers={"Authorization": f"Bearer {token}", "Content-Type": "application/json",
                                               "X-Amzn-Trace-Id": f"Root=1-{trace[:8]}-{trace[8:]};Sampled=1",
                                               "traceparent": f"00-{trace}-{secrets.token_hex(8)}-01"})
        try:
            with urllib.request.urlopen(call, timeout=25) as response:  # noqa: S310 - the shared Gateway's URL
                reply = json.load(response)
        except urllib.error.HTTPError as error:  # the Gateway's answer verbatim, never a made-up outcome
            reply = {"outcome": "error", "status": error.code,
                     "detail": error.read().decode("utf-8", "replace")[:2048]}
        return {**reply, "trace_id": trace} if isinstance(reply, dict) else reply


def _event(item: dict) -> StackEvent:
    return StackEvent(logical_id=item["LogicalResourceId"], status=item["ResourceStatus"],
                      reason=item.get("ResourceStatusReason"), at=item["Timestamp"])


def _template_resources(template: str | None) -> dict:
    """The template's Resources mapping; {} when there is no template or it does not parse."""
    if not template:
        return {}
    try:
        resources = (yaml.load(template, Loader=_Loader) or {}).get("Resources") or {}  # noqa: S506 - intrinsics only
    except (yaml.YAMLError, AttributeError):
        return {}
    return resources if isinstance(resources, dict) else {}


def custom_functions(template: str | None, physical: dict[str, str]) -> tuple[str, ...]:
    """"A F" for each Custom resource A whose ServiceToken names Lambda function F: a literal or Fn::Sub ARN
    (``...:function:F``), or Ref / Fn::GetAtt of a function in this stack once it has a physical ID. Others are left out."""
    found = []
    for name, body in _template_resources(template).items():
        if not isinstance(body, dict) or not str(body.get("Type", "")).startswith(("Custom::", "AWS::CloudFormation::CustomResource")):
            continue
        token = (body.get("Properties") or {}).get("ServiceToken")
        if isinstance(token, dict):
            got, sub = token.get("Fn::GetAtt"), token.get("Fn::Sub")
            token = (physical.get(token["Ref"]) if isinstance(token.get("Ref"), str)
                     else physical.get(got[0]) if isinstance(got, list) and got and isinstance(got[0], str)
                     else sub if isinstance(sub, str) else sub[0] if isinstance(sub, list) and sub else None)
        if not isinstance(token, str):
            continue
        function = token.split(":function:", 1)[1].split(":")[0] if ":function:" in token else token
        if function and "${" not in function and ":" not in function:
            found.append(f"{name} {function}")
    return tuple(sorted(found))[:200]


def template_edges(template: str | None) -> tuple[str, ...]:
    """"A B" for each resource A that needs resource B: DependsOn, Ref, Fn::GetAtt and Fn::Sub ``${B}`` / ``${B.Attr}``.
    A template that does not parse gives no edges (the page draws tiles without arrows)."""
    resources = _template_resources(template)
    if not resources:
        return ()
    names = set(resources)

    def refs(node) -> set[str]:
        if isinstance(node, dict):
            found = set().union(*(refs(value) for value in node.values())) if node else set()
            if isinstance(node.get("Ref"), str):
                found.add(node["Ref"])
            got = node.get("Fn::GetAtt")
            if isinstance(got, list) and got and isinstance(got[0], str):
                found.add(got[0])
            sub = node.get("Fn::Sub")
            text = sub if isinstance(sub, str) else sub[0] if isinstance(sub, list) and sub and isinstance(sub[0], str) else ""
            found.update(match.split(".")[0] for match in re.findall(r"\$\{([A-Za-z0-9.]+)\}", text))
            return found
        if isinstance(node, list):
            return set().union(*(refs(value) for value in node)) if node else set()
        return set()

    edges = set()
    for name, body in resources.items():
        if not isinstance(body, dict):
            continue
        depends = body.get("DependsOn") or []
        needs = refs(body.get("Properties") or {}) | set([depends] if isinstance(depends, str) else depends)
        edges.update(f"{name} {other}" for other in needs if other in names and other != name)
    return tuple(sorted(edges))[:500]


def executor_session_factory(role_arn: str, region: str, session_name: str = "aigp-console-deploy"):
    """A boto3 Session as the executor role, assumed per call (short-lived; never cached across requests)."""
    def session():
        import boto3  # lazy: importing this module makes no AWS client

        from aigp.shared.aws import sdk_config

        credentials = boto3.client("sts", region_name=region, config=sdk_config(
            connect_timeout=3, read_timeout=10)).assume_role(
            RoleArn=role_arn, RoleSessionName=session_name, DurationSeconds=900)["Credentials"]
        return boto3.Session(aws_access_key_id=credentials["AccessKeyId"],
                             aws_secret_access_key=credentials["SecretAccessKey"],
                             aws_session_token=credentials["SessionToken"], region_name=region)
    return session


__all__ = ["DeployRefused", "StackDeploy", "change_set_name", "custom_functions", "executor_session_factory",
           "template_edges"]
