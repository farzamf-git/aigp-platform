"""Hub model routes: Gateway inference targets on the shared AIGP demo Gateway, one routes stack, one AppConfig list.

A route is a Gateway ``inference`` target (``model-routes.yaml``, one target per filled ``Route<N>`` slot). Access to a
route is Gateway target access control: the use case's permit names the route target's action group, and its
``max_tokens`` forbid scopes to that group (native_settings.render_use_case), so a call above the use case's cap is
denied by the Gateway. The routes stack is the live truth; the hub AppConfig document ``routes`` publishes its list
so Build can pick an existing route. Build suggests a route in the settings artifact; at approval a route already in
the list is pre-approved, otherwise approving the candidate approves the new route, and Execute creates it (an update
of the routes stack that fills one more slot) before the settings run writes the per-use-case permit.

Each deployed use case has its own application inference profile on its route (a ``Route<N>UseCase<M>`` slot holding
its ID, 4 per route), and the route's target serves exactly those profiles, so the Bedrock invocation log names the
use case for every call (the daily cost rollup). Execute fills the use case's slot through the same routes-stack
update (``create``), and the use case's ``ModelRouteModelArn`` is that profile; delete-use-case empties it
(``release``).

``AIGP_MODEL_ROUTES`` is one JSON object (the routes stack output ``ModelRoutesConfig``): ``application_id``,
``environment_id``, ``profile_id``, ``strategy_id``, ``stack_name``. boto3 is never imported here; callers pass clients.
"""
from __future__ import annotations

import hashlib
import json
import os
import re

import yaml

from aigp_console_api.native_contracts import (
    CandidateModelRoute,
    HubModelRoute,
    ModelRouteChoice,
    ModelRoutesRead,
    SettingsChangeArtifact,
)
from aigp_console_api.native_stack_checks import _Loader

KEYS = ("application_id", "environment_id", "profile_id", "strategy_id", "stack_name")
SLOT = re.compile(r"Route[0-9]+")  # model-routes.yaml slots: <target name>=<system profile ID>=<max tokens>
USE_CASE_SLOT = re.compile(r"(Route[0-9]+)UseCase[0-9]+")  # a use case's own profile on that route: its use-case ID
BUSY = ("_IN_PROGRESS",)


class RouteRefused(ValueError):
    """The route cannot be resolved or created; nothing was changed."""


def config_from_environment(environ=None) -> dict | None:
    """The routes configuration, or None when this Console has none (routes read as an empty list with a reason)."""
    raw = (os.environ if environ is None else environ).get("AIGP_MODEL_ROUTES", "")
    try:
        config = json.loads(raw) if raw else None
    except ValueError:
        config = None
    if not isinstance(config, dict) or set(config) != set(KEYS) or not all(
            isinstance(config[key], str) and config[key] for key in KEYS):
        return None
    return config


def new_route(model_id: str, max_tokens: int) -> HubModelRoute:
    """A new route's stable name: one route per (model, cap), so two use cases asking the same share it."""
    suffix = hashlib.sha256(f"{model_id}\n{max_tokens}".encode()).hexdigest()[:10]
    return HubModelRoute(route_ref=f"route:r-{suffix}", model_id=model_id, max_tokens=max_tokens,
                      target_name=f"aigp-route-r-{suffix}", status="pending")


def resolve(choice: ModelRouteChoice, routes: tuple[HubModelRoute, ...]) -> HubModelRoute:
    """Build's choice as one route: an existing route by ref, or a new one (the list's route when it already exists)."""
    if choice.route_ref is not None:
        found = next((item for item in routes if item.route_ref == choice.route_ref), None)
        if found is None:
            raise RouteRefused(f"{choice.route_ref} is not in the hub routes list")
        return found
    route = new_route(choice.new.model_id, choice.new.max_tokens)
    return next((item for item in routes if item.route_ref == route.route_ref), route)


def candidate_route(artifact: SettingsChangeArtifact, routes: tuple[HubModelRoute, ...]) -> CandidateModelRoute | None:
    """Pre-approved when the hub list holds the same route live; new otherwise (approving the candidate approves it)."""
    route = artifact.model_route
    if route is None:
        return None
    live = any(item.route_ref == route.route_ref and item.model_id == route.model_id
               and item.max_tokens == route.max_tokens and item.status == "live" for item in routes)
    return CandidateModelRoute(route_ref=route.route_ref, state="pre-approved" if live else "new")


def check_row(artifact: SettingsChangeArtifact, routes: tuple[HubModelRoute, ...],
              allowed=None) -> tuple[str, str] | None:
    """(outcome, detail) for Control's check; a ref the list holds with another model or cap fails (never two meanings),
    and so does a route whose model is outside ``allowed`` (models.allowed in effect; None: no level sets it)."""
    route = artifact.model_route
    if route is None:
        return None
    if allowed is not None and route.model_id not in allowed:
        return "FAIL", f"{route.route_ref} serves {route.model_id}, which is not in the allowed models {list(allowed)}"
    same = next((item for item in routes if item.route_ref == route.route_ref), None)
    if same is not None and (same.model_id, same.max_tokens) != (route.model_id, route.max_tokens):
        return "FAIL", f"{route.route_ref} is in the hub list with another model or cap"
    if same is not None and same.status == "live":
        return "PASS", f"{route.route_ref} is in the hub routes list: pre-approved"
    return "PASS", (f"{route.route_ref} is new ({route.model_id}, max {route.max_tokens} tokens): approving this "
                    "candidate approves the route; Execute creates it")


# --- The routes stack (live truth) and the AppConfig document (the published list) --------------------------------

def slot_value(route: HubModelRoute) -> str:
    return f"{route.target_name}={route.model_id}={route.max_tokens}"


def _parse(value: str) -> HubModelRoute:
    target, model_id, cap = value.split("=")
    return HubModelRoute(route_ref="route:" + target.removeprefix("aigp-route-"), model_id=model_id,
                      max_tokens=int(cap), target_name=target)


def _slots(stack: dict) -> dict[str, str]:
    return {item["ParameterKey"]: item.get("ParameterValue", "") for item in stack.get("Parameters") or ()
            if SLOT.fullmatch(item["ParameterKey"])}


def _use_case_slots(stack: dict) -> dict[str, str]:
    return {item["ParameterKey"]: item.get("ParameterValue", "") for item in stack.get("Parameters") or ()
            if USE_CASE_SLOT.fullmatch(item["ParameterKey"])}


def use_case_id(use_case_ref: str) -> str:
    return use_case_ref.removeprefix("use-case:")


def _route_slot(stack: dict, route: HubModelRoute) -> str | None:
    return next((key for key, value in _slots(stack).items() if value.split("=", 1)[0] == route.target_name), None)


def _held(stack: dict, use_case_ref: str, route_slot: str | None = None) -> list[str]:
    """The use-case slots holding this use case (on one route slot when given)."""
    wanted = use_case_id(use_case_ref)
    return sorted(key for key, value in _use_case_slots(stack).items()
                  if value == wanted and (route_slot is None or USE_CASE_SLOT.fullmatch(key).group(1) == route_slot))


def _stack(cfn, name: str) -> dict:
    return cfn.describe_stacks(StackName=name)["Stacks"][0]


def stack_routes(cfn, config: dict) -> tuple[HubModelRoute, ...]:
    """The routes the routes stack holds (pending while the stack is in progress)."""
    stack = _stack(cfn, config["stack_name"])
    busy = stack["StackStatus"].endswith(BUSY)
    return tuple(_parse(value).model_copy(update={"status": "pending" if busy else "live"})
                 for _key, value in sorted(_slots(stack).items()) if value)


def create(cfn, config: dict, route: HubModelRoute, use_case_ref: str) -> bool:
    """Execute: in one update of the routes stack (same template), put the approved new route in the next empty
    Route<N> slot and the use case in the next empty Route<N>UseCase<M> slot of that route. False: both are there."""
    stack = _stack(cfn, config["stack_name"])
    if stack["StackStatus"].endswith(BUSY):
        raise RouteRefused(f"{config['stack_name']} is {stack['StackStatus']}; wait for it, then deploy again")
    slots, filled = _slots(stack), {}
    slot = _route_slot(stack, route)
    if slot is None:
        free = sorted((key for key, value in slots.items() if not value), key=lambda key: int(key[5:]))
        if not free:
            raise RouteRefused(f"{config['stack_name']} has no empty route slot; add a Route<N> slot to "
                               "model-routes.yaml")
        slot = free[0]
        filled[slot] = slot_value(route)
    if not _held(stack, use_case_ref, slot):
        free = sorted((key for key, value in _use_case_slots(stack).items()
                       if not value and USE_CASE_SLOT.fullmatch(key).group(1) == slot),
                      key=lambda key: int(key.rsplit("UseCase", 1)[1]))
        if not free:
            raise RouteRefused(f"{route.route_ref} has no empty use-case slot in {config['stack_name']} (4 per route); "
                               "delete a use case on it or add a Route<N>UseCase<M> slot to model-routes.yaml")
        filled[free[0]] = use_case_id(use_case_ref)
    if not filled:
        return False
    _update(cfn, config, stack, filled)
    return True


def _update(cfn, config: dict, stack: dict, filled: dict[str, str]) -> None:
    parameters = [{"ParameterKey": item["ParameterKey"], "UsePreviousValue": True}
                  for item in stack.get("Parameters") or () if item["ParameterKey"] not in filled]
    cfn.update_stack(StackName=config["stack_name"], UsePreviousTemplate=True,
                     Parameters=[*parameters, *({"ParameterKey": key, "ParameterValue": value}
                                                for key, value in filled.items())])


def held_slots(cfn, config: dict, use_case_ref: str) -> tuple[str, ...]:
    """The use-case slots of the routes stack that hold this use case (empty once ``release`` completed)."""
    return tuple(_held(_stack(cfn, config["stack_name"]), use_case_ref))


def release(cfn, config: dict, use_case_ref: str) -> tuple[str, ...]:
    """delete-use-case: empty every use-case slot holding this use case in one update (its profiles are deleted and
    leave their route targets). The routes stay. Returns the slots it emptied (none: nothing to do)."""
    stack = _stack(cfn, config["stack_name"])
    held = _held(stack, use_case_ref)
    if not held:
        return ()
    if stack["StackStatus"].endswith(BUSY):
        raise RouteRefused(f"{config['stack_name']} is {stack['StackStatus']}; wait for it, then delete again")
    _update(cfn, config, stack, dict.fromkeys(held, ""))
    return tuple(held)


def progress(cfn, config: dict, route: HubModelRoute, use_case_ref: str) -> dict:
    """Where the use case's profile on the route stands in the routes stack: ``present`` (a route slot names the route
    and one of its use-case slots holds the use case), ``busy`` (the stack is updating), ``status``, ``arn`` (that
    slot's Route<N>UseCase<M>ProfileArn output once live) and ``reason`` (the stack's first failure, verbatim, when it
    is not busy and rolled back or failed)."""
    stack = _stack(cfn, config["stack_name"])
    status = stack["StackStatus"]
    route_slot = _route_slot(stack, route)
    held = _held(stack, use_case_ref, route_slot) if route_slot else []
    slot = held[0] if held else None
    outputs = {item["OutputKey"]: item["OutputValue"] for item in stack.get("Outputs") or ()}
    busy = status.endswith(BUSY)
    reason = None
    if not busy and ("ROLLBACK" in status or status.endswith("FAILED")):
        events = cfn.describe_stack_events(StackName=config["stack_name"]).get("StackEvents") or ()
        failed = [item for item in events if item.get("ResourceStatus", "").endswith("FAILED")]
        reason = (f"{failed[0]['LogicalResourceId']}: {failed[0].get('ResourceStatusReason')}" if failed
                  else stack.get("StackStatusReason") or status)
    arn = outputs.get(f"{slot}ProfileArn") if slot and not busy else None
    return {"present": slot is not None, "busy": busy, "status": status, "arn": arn, "reason": reason}


def declared_parameters(template: str) -> tuple[str, ...]:
    """The parameter names a CloudFormation template (YAML or JSON) declares."""
    parsed = yaml.load(template, Loader=_Loader)  # noqa: S506 - SafeLoader subclass, intrinsics only
    return tuple((parsed.get("Parameters") or {}) if isinstance(parsed, dict) else ())


def publish(appconfig, config: dict, routes: tuple[HubModelRoute, ...]) -> int:
    """Store the list as a hosted version of the routes profile and deploy exactly that version."""
    content = json.dumps(ModelRoutesRead(routes=routes).model_dump(mode="json", exclude={"reason"}),
                         sort_keys=True).encode()
    version = appconfig.create_hosted_configuration_version(
        ApplicationId=config["application_id"], ConfigurationProfileId=config["profile_id"], Content=content,
        ContentType="application/json", Description="hub model routes")["VersionNumber"]
    appconfig.start_deployment(ApplicationId=config["application_id"], EnvironmentId=config["environment_id"],
                               DeploymentStrategyId=config["strategy_id"], ConfigurationProfileId=config["profile_id"],
                               ConfigurationVersion=str(version), Description="hub model routes")
    return version


def read(appconfig, config: dict | None) -> ModelRoutesRead:
    """The newest published routes document; an unconfigured or unreadable one is an empty list with its reason."""
    if config is None:
        return ModelRoutesRead(reason="No routes document is configured for this Console (AIGP_MODEL_ROUTES)")
    try:
        versions = appconfig.list_hosted_configuration_versions(
            ApplicationId=config["application_id"], ConfigurationProfileId=config["profile_id"], MaxResults=1)
        items = versions.get("Items") or ()
        if not items:
            return ModelRoutesRead(reason="The routes document has no published version yet")
        body = appconfig.get_hosted_configuration_version(
            ApplicationId=config["application_id"], ConfigurationProfileId=config["profile_id"],
            VersionNumber=items[0]["VersionNumber"])["Content"]
        return ModelRoutesRead.model_validate(json.loads(body.read() if hasattr(body, "read") else body))
    except Exception as error:  # noqa: BLE001 - the AWS error verbatim, never an invented empty list
        return ModelRoutesRead(reason=f"{type(error).__name__}: {error}"[:2048])


__all__ = ["RouteRefused", "candidate_route", "check_row", "config_from_environment", "create", "declared_parameters",
           "held_slots", "new_route", "progress", "publish", "read", "release", "resolve", "slot_value", "stack_routes",
           "use_case_id"]
