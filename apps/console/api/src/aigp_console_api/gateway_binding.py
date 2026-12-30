"""The active Gateway and policy engine record: the one place the Console learns which Gateway and engine are live.

The deploy tool (``aigp_deploy gateway-record`` / ``swap-gateway`` / ``swap-engine``) writes one SSM String parameter,
named by ``[gateway] active_parameter`` in the environment config; CloudFormation never writes it. Hosted Console
functions read it through ``AIGP_GATEWAY_ACTIVE_PARAMETER`` and cache it for 60 s, so a swap reaches every warm
Lambda within a minute without a Console redeploy. Fail closed: a hosted function without the parameter name, or
with an unreadable or malformed record, raises. Local development (no Lambda, or development auth mode) keeps the
old variables ``AIGP_HUB_GATEWAY_ID``, ``AIGP_GATEWAY_ARN``, ``AIGP_HUB_GATEWAY_URL`` and ``AIGP_POLICY_ENGINE``.

The policy enforcement mode stays its own setting (``AIGP_POLICY_ENGINE_MODE``); it is not part of the record.
"""
from __future__ import annotations

import json
import os
import re
import time
from collections.abc import Callable, Mapping
from dataclasses import dataclass, fields

PARAMETER_ENV = "AIGP_GATEWAY_ACTIVE_PARAMETER"
MODE_ENV = "AIGP_POLICY_ENGINE_MODE"
CACHE_SECONDS = 60
GATEWAY_ARN = re.compile(r"arn:aws[a-z-]*:bedrock-agentcore:[a-z0-9-]+:\d{12}:gateway/[A-Za-z0-9-]+")
ENGINE_ARN = re.compile(r"arn:aws[a-z-]*:bedrock-agentcore:[a-z0-9-]+:\d{12}:policy-engine/[A-Za-z0-9_-]+")
_CACHE: dict[str, tuple[float, GatewayRecord]] = {}


class GatewayRecordInvalid(RuntimeError):
    """The record is missing, unreadable or malformed; nothing that needs the Gateway may proceed."""


@dataclass(frozen=True, slots=True)
class GatewayRecord:
    """One active Gateway and policy engine, as the deploy tool last wrote them."""

    version: int
    gateway_id: str
    gateway_arn: str
    gateway_url: str
    policy_engine_id: str
    policy_engine_arn: str
    previous_gateway_id: str
    updated_at: str
    updated_by: str

    @classmethod
    def parse(cls, raw: str | Mapping) -> GatewayRecord:
        """Validate a record (JSON text or mapping); raise :class:`GatewayRecordInvalid` naming every problem."""
        try:
            data = json.loads(raw) if isinstance(raw, str) else dict(raw)
        except (TypeError, ValueError) as error:
            raise GatewayRecordInvalid(f"the Gateway record is not JSON: {error}") from error
        names = [item.name for item in fields(cls)]
        problems = [f"missing {name}" for name in names if name not in data]
        problems += [f"unknown {name}" for name in data if name not in names]
        if not problems:
            if not isinstance(data["version"], int) or data["version"] < 1:
                problems.append("version must be a positive integer")
            if not GATEWAY_ARN.fullmatch(str(data["gateway_arn"])):
                problems.append("gateway_arn is not a Gateway ARN")
            elif str(data["gateway_arn"]).rsplit("/", 1)[-1] != data["gateway_id"]:
                problems.append("gateway_id does not match gateway_arn")
            if not ENGINE_ARN.fullmatch(str(data["policy_engine_arn"])):
                problems.append("policy_engine_arn is not a policy engine ARN")
            elif str(data["policy_engine_arn"]).rsplit("/", 1)[-1] != data["policy_engine_id"]:
                problems.append("policy_engine_id does not match policy_engine_arn")
            if not str(data["gateway_url"]).startswith("https://"):
                problems.append("gateway_url must be an https URL")
            problems += [f"{name} must be a string" for name in names[1:] if not isinstance(data[name], str)]
        if problems:
            raise GatewayRecordInvalid("the Gateway record is invalid: " + "; ".join(problems))
        return cls(**data)

    def as_json(self) -> str:
        return json.dumps({item.name: getattr(self, item.name) for item in fields(self)}, separators=(",", ":"))


def _hosted(environ: Mapping) -> bool:
    """A Lambda outside development auth mode is hosted; it never falls back to the old variables."""
    return bool(environ.get("AWS_LAMBDA_FUNCTION_NAME")) and environ.get("AIGP_CONSOLE_AUTH_MODE") != "development"


def active_record(environ: Mapping | None = None, *, client_factory: Callable | None = None,
                  clock: Callable[[], float] = time.monotonic) -> GatewayRecord | None:
    """The active record, cached 60 s per parameter. None only off-Lambda without the parameter name (local)."""
    environ = os.environ if environ is None else environ
    name = (environ.get(PARAMETER_ENV) or "").strip()
    if not name:
        if _hosted(environ):
            raise GatewayRecordInvalid(f"{PARAMETER_ENV} is not set; a hosted Console reads the Gateway only from it")
        return None
    cached = _CACHE.get(name)
    if cached and clock() - cached[0] < CACHE_SECONDS:
        return cached[1]
    if client_factory is None:
        def client_factory():
            import boto3  # lazy: importing this module makes no AWS call

            from aigp.shared.aws import sdk_config
            return boto3.client("ssm", region_name=environ.get("AWS_REGION"),
                                config=sdk_config(connect_timeout=3, read_timeout=5, max_attempts=2))
    try:
        raw = client_factory().get_parameter(Name=name)["Parameter"]["Value"]
    except Exception as error:  # noqa: BLE001 - named in the failure, never hidden
        raise GatewayRecordInvalid(f"cannot read the Gateway record {name}: {type(error).__name__}: {error}") from error
    record = GatewayRecord.parse(raw)
    _CACHE[name] = (clock(), record)
    return record


def value(environ: Mapping | None, key: str, *, client_factory: Callable | None = None) -> str:
    """One of the old Gateway settings, from the record when one is configured, else the variable itself (local).

    ``AIGP_POLICY_ENGINE`` keeps its old "<mode> <engine ARN>" shape so every reader of it parses the same."""
    environ = os.environ if environ is None else environ
    record = active_record(environ, client_factory=client_factory)
    if record is None:
        return (environ.get(key) or "").strip()
    if key == "AIGP_POLICY_ENGINE":
        mode = (environ.get(MODE_ENV) or "").strip()
        if mode not in {"LOG_ONLY", "ENFORCE"}:
            raise GatewayRecordInvalid(f"{MODE_ENV} must be LOG_ONLY or ENFORCE")
        return f"{mode} {record.policy_engine_arn}"
    by_key = {"AIGP_HUB_GATEWAY_ID": record.gateway_id, "AIGP_GATEWAY_ARN": record.gateway_arn,
              "AIGP_HUB_GATEWAY_URL": record.gateway_url}
    if key not in by_key:
        raise KeyError(f"{key} is not a Gateway record setting")
    return by_key[key]


class LiveId:
    """A reader attribute that follows the active record: with ``_binding_environ`` set and a record configured it
    returns the record's id on every read (within the 60 s cache), so a reader wired at start sees a swap; otherwise
    the value it was built with. ``key``: ``AIGP_HUB_GATEWAY_ID`` or ``AIGP_POLICY_ENGINE`` (the engine id)."""

    def __init__(self, key: str) -> None:
        self.key = key

    def __set_name__(self, owner, name: str) -> None:
        self.slot = f"_{name}_built"

    def __get__(self, obj, owner=None):
        if obj is None:
            return self
        environ = getattr(obj, "_binding_environ", None)
        if environ is not None and active_record(environ) is not None:
            found = value(environ, self.key)
            return found.partition(" ")[2].rsplit("/", 1)[-1] if self.key == "AIGP_POLICY_ENGINE" else found
        return obj.__dict__[self.slot]

    def __set__(self, obj, found: str) -> None:
        obj.__dict__[self.slot] = found


def clear_cache() -> None:
    """Tests and the deploy tool's readback: forget every cached record."""
    _CACHE.clear()


__all__ = ["CACHE_SECONDS", "MODE_ENV", "PARAMETER_ENV", "GatewayRecord", "GatewayRecordInvalid", "LiveId", "active_record",
           "clear_cache", "value"]
