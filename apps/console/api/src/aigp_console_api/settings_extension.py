"""AppConfig hooks of the settings route (owner 22 Dec 16:30, 18:34): the validator and the PRE_START_DEPLOYMENT
extension Lambda that makes an approved settings artifact live on AgentCore Policy and the Gateway.

- ``validate_handler`` (AppConfig Lambda validator, 15 s): schema, digest and Cedar structure only; raising fails it.
- ``extension_handler`` (PRE_START_DEPLOYMENT, synchronous, receives the content; an error blocks the deployment):
  snapshot the live policies and rate entries this artifact owns, apply Create/Update/DeletePolicy with each policy's
  enforcementMode and the rate entries, poll until ACTIVE or a *_FAILED status (``statusReasons`` verbatim), and on
  any failure restore the snapshot itself (AppConfig rollback never undoes Cedar writes), then raise.
ON_DEPLOYMENT_STEP is not used: it is asynchronous and its errors are ignored. Environment: ``AWS_REGION``,
the active Gateway record (gateway_binding: ``AIGP_GATEWAY_ACTIVE_PARAMETER`` and ``AIGP_POLICY_ENGINE_MODE``;
locally ``AIGP_POLICY_ENGINE`` and ``AIGP_HUB_GATEWAY_ID``). Policy and rate-limit APIs are 5 TPS per account; the SDK helpers
send each write once and read ListPolicies pages.
"""
from __future__ import annotations

import base64
import copy
import logging
import os
import time

from aigp_console_api import gateway_binding
from aigp_console_api.native_contracts import (
    CedarPolicySpec,
    RateLimitSpec,
    SettingsChangeArtifact,
    statement_of,
)
from aigp_console_api.native_settings import artifact_digest, cedar_syntax_findings, policy_name

LOGGER = logging.getLogger(__name__)
WAIT_SECONDS = 240.0  # inside the extension Lambda's timeout; docs saw "a few seconds", demo saw about 1 min


class SettingsNotApplied(RuntimeError):
    """The artifact did not become live; the previous policy set was restored (or the restore failure is named)."""


def parse(content: bytes | str) -> SettingsChangeArtifact:
    artifact = SettingsChangeArtifact.model_validate_json(content)
    if artifact_digest(artifact) != artifact.digest:
        raise ValueError(f"The content's digest {artifact.digest} does not match its canonical bytes")
    if findings := cedar_syntax_findings(artifact):
        raise ValueError("; ".join(findings))
    return artifact


def _content(event: dict, key: str) -> bytes:
    return base64.b64decode(event[key])


def validate_handler(event, _context=None):
    """AppConfig validator: raising fails validation, so a bad version never deploys."""
    parse(_content(event, "content"))


def owned_prefix(artifact: SettingsChangeArtifact) -> str:
    ref = artifact.use_case_ref
    level, scope = (("hub", "all") if ref == "hub" else ("spoke", ref.removeprefix("spoke:"))
                    if ref.startswith("spoke:") else ("use-case", ref.removeprefix("use-case:")))
    return policy_name(level, scope, "")


def _spec(policy: CedarPolicySpec, guardrail: bool = False):
    return _sdk_spec(policy.name, policy.definition, policy.enforcement_mode.value, guardrail)


def _sdk_spec(name: str, statement: str, enforcement_mode: str, guardrail: bool):
    from aigp.governance.policies.contracts import CedarPolicySpec as SdkSpec
    from aigp.governance.policies.contracts import (
        DogwoodPolicySpec,
        PolicyEnforcementMode,
        PolicyValidationMode,
    )

    if not guardrail:
        return SdkSpec(name=name, statement=statement, enforcement_mode=PolicyEnforcementMode(enforcement_mode))
    # A `when guardrails { ... }` statement is sent as definition.policy (CreatePolicy refuses it as definition.cedar),
    # and validation cannot read a guardrail condition, so FAIL_ON_ANY_FINDINGS would refuse the forbid as overly
    # restrictive (policy-guardrails-in-policies.html).
    return DogwoodPolicySpec(name=name, statement=statement, enforcement_mode=PolicyEnforcementMode(enforcement_mode),
                             validation_mode=PolicyValidationMode.IGNORE_ALL_FINDINGS)


def _entry(spec: RateLimitSpec, entry) -> dict:
    period = "minute" if entry.period_seconds == 60 else "second"
    rate = entry.limit if period == "minute" or entry.period_seconds == 1 else entry.limit / entry.period_seconds
    return {"dimensions": dict(zip(spec.dimension_keys, entry.values, strict=True)),
            entry.metric.value: [{"rate": rate, "period": period}]}


def _limit_for(spec: RateLimitSpec, limits: dict[str, dict]) -> dict | None:
    """The live limit this spec writes into. Dimension keys are unique per Gateway (a second limit with the same keys
    is a ConflictException), so the limit holding the spec's keys (the foundation's, with its "*" rate 0 default) wins
    over the spec's name."""
    same_keys = [item for item in limits.values() if tuple(item.get("dimensionKeys") or ()) == spec.dimension_keys]
    return same_keys[0] if same_keys else limits.get(spec.name)


def _merged(current, mine: list[dict]) -> list[dict]:
    """Merge per dimensions and per metric: an entry the artifact names keeps the metrics it does not set, so the
    foundation's "*" requests rate 0 survives a hub "*" tokens entry; other entries stay as they are."""
    merged = [copy.deepcopy(item) for item in current]
    for entry in mine:
        same = next((item for item in merged if item.get("dimensions") == entry["dimensions"]), None)
        if same is None:
            merged.append(entry)
        else:
            same.update(entry)
    return merged


class Applier:
    """Applies one artifact with its own restore. ``client`` is a bedrock-agentcore-control client (injectable)."""

    def __init__(self, *, client, engine_id: str, gateway_id: str, region: str, wait_seconds: float = WAIT_SECONDS,
                 sleep=time.sleep, wait: bool = True, gateway_arn: str = ""):
        self.client, self.engine_id, self.gateway_id, self.region = client, engine_id, gateway_id, region
        self.gateway_arn = gateway_arn  # the active Gateway each policy's resource names ("" keeps the artifact's)
        # wait=False (the Console's settings run, inside a 29 s API call): submit every write, do not wait for ACTIVE;
        # a policy still validating is pending, not a failure, and Execute polls the live read for the outcome.
        self.wait_seconds, self.sleep, self.wait = wait_seconds, sleep, wait

    def _policies(self, prefix: str) -> dict[str, dict]:
        from aigp.governance.policies.backends.agentcore.control_plane import _listed_policies

        return {name: item for name, item in _listed_policies(self.client, self.engine_id, "list_policies").items()
                if name.startswith(prefix)}

    def _settled(self, prefix: str) -> None:
        """Wait until no owned policy is CREATING or UPDATING: DeletePolicy or UpdatePolicy on one is a Conflict."""
        deadline = time.monotonic() + self.wait_seconds
        while busy := {name: item.get("status") for name, item in self._policies(prefix).items()
                       if item.get("status") in ("CREATING", "UPDATING")}:
            if time.monotonic() >= deadline:
                raise SettingsNotApplied(f"still validating: {busy}")
            self.sleep(2.0)

    def _limits(self) -> dict[str, dict]:
        from aigp.governance.policies.backends.agentcore.control_plane import _pages

        return {item["rateLimitId"]: item for page in _pages(self.client, "list_gateway_rate_limits",
                                                              gatewayIdentifier=self.gateway_id)
                for item in page.get("rateLimits", ()) if item.get("rateLimitId")}

    def _put_limit(self, rate_id: str, keys, entries, exists: bool) -> None:
        if exists:
            self.client.update_gateway_rate_limit(gatewayIdentifier=self.gateway_id, rateLimitId=rate_id,
                                                  entries=entries)
        else:
            self.client.create_gateway_rate_limit(gatewayIdentifier=self.gateway_id, rateLimitId=rate_id,
                                                  dimensionKeys=list(keys), entries=entries)

    def _converge(self, specs, remove) -> None:
        from aigp.governance.policies.backends.agentcore.control_plane import (
            PolicyNotActiveError,
            delete_policies,
            ensure_policies,
        )

        if specs:
            try:
                ensure_policies(policy_engine_id=self.engine_id, policies=specs, region=self.region,
                                client=self.client, wait_seconds=self.wait_seconds if self.wait else 0.0)
            except PolicyNotActiveError:
                if self.wait:
                    raise
        deadline = time.monotonic() + self.wait_seconds
        while remove and (deleting := delete_policies(policy_engine_id=self.engine_id, names=remove,
                                                      region=self.region, client=self.client)):
            if not self.wait:
                break
            if time.monotonic() >= deadline:  # delete is asynchronous: wait until the engine lists none of them
                raise SettingsNotApplied(f"still deleting: {deleting}")
            self.sleep(2.0)

    def apply(self, artifact: SettingsChangeArtifact) -> None:
        prefix = owned_prefix(artifact)
        before, limits_before = copy.deepcopy(self._policies(prefix)), copy.deepcopy(self._limits())
        artifact = bound_artifact(artifact, engine_id=self.engine_id, gateway_arn=self.gateway_arn)
        wanted = [*artifact.cedar_policies, *artifact.guardrail_rules]
        remove = tuple(sorted(set(before) - {item.name for item in wanted}))
        try:
            self._converge([*(_spec(item) for item in artifact.cedar_policies),
                            *(_spec(item, guardrail=True) for item in artifact.guardrail_rules)], remove)
            live = copy.deepcopy(limits_before)
            for spec in artifact.rate_limits:
                current = _limit_for(spec, live)
                entries = _merged((current or {}).get("entries", ()), [_entry(spec, entry) for entry in spec.entries])
                rate_id = current["rateLimitId"] if current else spec.name
                self._put_limit(rate_id, spec.dimension_keys, entries, current is not None)
                live[rate_id] = {**(current or {"rateLimitId": rate_id, "dimensionKeys": list(spec.dimension_keys)}),
                                 "entries": entries}
        except Exception as error:
            LOGGER.error("settings.apply_failed", extra={"event": "aigp.settings.apply_failed",
                                                         "settings_artifact_digest": artifact.digest})
            restore_errors = []
            try:
                previous = [_sdk_spec(name, statement_of(item), item.get("enforcementMode", "ACTIVE"),
                                      "policy" in (item.get("definition") or {}))
                            for name, item in before.items()]
                self._settled(prefix)
                self._converge(previous, tuple(sorted({item.name for item in wanted} - set(before))))
            except Exception as restore:  # noqa: BLE001 - named in the failure, never hidden
                restore_errors.append(f"policies: {type(restore).__name__}: {restore}")
            for spec in artifact.rate_limits:
                try:
                    current = _limit_for(spec, limits_before)
                    if current is not None:
                        self._put_limit(current["rateLimitId"], spec.dimension_keys, current.get("entries", []), True)
                except Exception as restore:  # noqa: BLE001
                    restore_errors.append(f"{spec.name}: {type(restore).__name__}: {restore}")
            restored = "restore failed: " + "; ".join(restore_errors) if restore_errors else "previous set restored"
            raise SettingsNotApplied(f"{type(error).__name__}: {error} ({restored})") from error


def bound_artifact(artifact: SettingsChangeArtifact, *, engine_id: str, gateway_arn: str) -> SettingsChangeArtifact:
    """The artifact's policies with their names on ``engine_id`` and their resource the active Gateway
    (native_settings.bound); the digest stays the approved artifact's."""
    from aigp_console_api.native_settings import bound

    return artifact.model_copy(update={key: tuple(bound(item, engine_id=engine_id, gateway_arn=gateway_arn)
                                                  for item in getattr(artifact, key))
                                       for key in ("cedar_policies", "guardrail_rules")})


def engine_and_gateway(environ) -> tuple[str, str] | None:
    """(engine id, gateway id) of the active record (gateway_binding; locally ``AIGP_POLICY_ENGINE`` and
    ``AIGP_HUB_GATEWAY_ID``)."""
    arn = gateway_binding.value(environ, "AIGP_POLICY_ENGINE").partition(" ")[2]
    gateway = gateway_binding.value(environ, "AIGP_HUB_GATEWAY_ID")
    return (arn.rsplit("/", 1)[-1], gateway) if arn and gateway else None


def applier_from_environment(environ=None) -> Applier:
    from aigp.governance.policies.backends.agentcore.control_plane import agentcore_client

    environ = os.environ if environ is None else environ
    region, ids = environ["AWS_REGION"], engine_and_gateway(environ)
    if ids is None:
        raise RuntimeError("AIGP_POLICY_ENGINE and AIGP_HUB_GATEWAY_ID must name the engine and the Gateway")
    return Applier(client=agentcore_client(region), engine_id=ids[0], gateway_id=ids[1], region=region,
                   gateway_arn=gateway_binding.value(environ, "AIGP_GATEWAY_ARN"))


def extension_handler(event, _context=None):
    """PRE_START_DEPLOYMENT: validate only (schema, digest, Cedar structure) or raise, which blocks the deployment.
    AppConfig gives a synchronous PRE_* action 5 s, so it writes and waits on nothing: the Console's settings run
    applies the approved artifact as the executor (W5c), and this deployment is the versioned record of it."""
    if event.get("Type") not in (None, "PreStartDeployment"):
        raise ValueError(f"This extension runs on PRE_START_DEPLOYMENT only, not {event.get('Type')!r}")
    artifact = parse(_content(event, "Content"))
    LOGGER.info("settings.validated", extra={"event": "aigp.settings.validated",
                                             "settings_artifact_digest": artifact.digest})
    return None  # no "Content" key: AppConfig deploys the version unchanged


__all__ = ["Applier", "SettingsNotApplied", "extension_handler", "owned_prefix", "parse", "validate_handler"]
