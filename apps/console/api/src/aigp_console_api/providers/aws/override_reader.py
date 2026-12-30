"""AppConfig reader for Gateway overrides and the per-client version head.

Native first: Control writes both documents as AppConfig hosted
configurations (separate environments, zero-bake strategy). This reader polls
``appconfigdata`` ``GetLatestConfiguration`` and records the instant of its last
successful poll, because the AppConfig Lambda extension does not expose poll
age. A document older than the staleness bound, or one that fails validation,
denies every call (fail closed). Deadlines are ``expires_at`` fields; the store
has no physical TTL (F7.1).
"""

from __future__ import annotations

import base64
import hashlib
import json
import logging
from datetime import timedelta
from enum import StrEnum
from typing import Annotated, Literal

from pydantic import BaseModel, Field, model_serializer, model_validator

from aigp.control_plane.routing.resilience.fleet import TargetAvailabilityOverride
from aigp.core.clock import Clock, SystemClock
from aigp.core.control_bundle import (
    BudgetRule,
    GatewayBudget,
    InterceptorRef,
    ModelRequestLimits,
)
from aigp.core.control_catalog import CatalogLevel
from aigp.shared.contracts import ImmutableSchema
from aigp_console_api.control_configuration_contracts import SignedControlSet, control_set_payload
from aigp_console_api.providers.aws.shared_gateway_configuration import Ref

POLL_SECONDS = 45  # owner 2026-11-12
# Two missed polls plus margin before the interceptors refuse (fail closed).
STALENESS_BOUND_SECONDS = 2 * POLL_SECONDS + 30
Digest = Annotated[str, Field(pattern=r"^sha256:[0-9a-f]{64}$")]
# The approved configuration object's coordinates, defined once for the pin profile and the Gateway head (DR24 A5).
PinKey = Annotated[str, Field(pattern=r"^approved-platform/onboarding/[a-f0-9]{64}\.json$")]
PinVersion = Annotated[str, Field(min_length=1, max_length=1024)]
PinSha256 = Annotated[str, Field(pattern=r"^[a-f0-9]{64}$")]


# AppConfig Data refuses RequiredMinimumPollIntervalInSeconds below 15 (live 2026-11-12: every interceptor session
# start failed at 10, so the head was always stale).
MIN_POLL_SECONDS = 15
LOGGER = logging.getLogger(__name__)


class ChainPhase(StrEnum):
    REQUEST = "request"
    RESPONSE = "response"


class ChainKind(StrEnum):
    READ_ONLY = "read_only"  # attested by Control, not trusted by AIGP (I4)
    TRANSFORM = "transform"


class ChainMode(StrEnum):
    LOG_ONLY = "LOG_ONLY"
    ACTIVE = "ACTIVE"


class ChainEntry(InterceptorRef):
    """One registered custom Lambda as Control resolved it for a client (kept in the head schema; no runner)."""

    level: CatalogLevel
    phase: ChainPhase
    kind: ChainKind = ChainKind.READ_ONLY
    mode: ChainMode = ChainMode.LOG_ONLY  # shadow first
    timeout_ms: int = Field(default=1_000, ge=50, le=10_000)
    transform_pointers: tuple[str, ...] = Field(default=(), max_length=16)

    @model_validator(mode="after")
    def _check(self) -> ChainEntry:
        if self.kind is ChainKind.TRANSFORM:
            if self.phase is not ChainPhase.REQUEST or not self.transform_pointers:
                raise ValueError("a transform runs on the request and names the pointers it may change")
        elif self.transform_pointers:
            raise ValueError("a read-only entry cannot name transform pointers")
        for pointer in self.transform_pointers:
            parts = pointer.split("/")
            if parts[:3] != ["", "params", "arguments"] or len(parts) < 4 or len(parts) > 8 \
                    or any(not part or not part.replace("_", "").replace("-", "").isalnum() for part in parts[3:]):
                raise ValueError("a transform may change only plain /params/arguments/... pointers")
        return self


class OverridesStale(RuntimeError):
    """No valid document was polled within the staleness bound."""


def _without(data, *names: str):
    return {key: value for key, value in data.items() if key not in names} if isinstance(data, dict) else data


class ClientControl(ImmutableSchema):
    binding: Literal["verified", "quarantined"]
    # Head N first, then N-1 during the pointer lag; anything older is refused.
    versions: tuple[Digest, ...] = Field(min_length=1, max_length=2)
    # Resolved custom interceptor chain (EXE-5): hub entries, then spoke entries.
    interceptors: tuple[ChainEntry, ...] = Field(default=(), max_length=16)
    # Resolved budget rules (CTL-7): at most one per level, held in one ledger transaction.
    budgets: tuple[BudgetRule, ...] = Field(default=(), max_length=5)
    # The enforced hub bundle's Gateway caps; with none, every call is refused (Control owns budgets).
    gateway_budget: GatewayBudget | None = None
    # The enforced hub bundle's model request limits (T10.3); with none, every model route is refused.
    model_request: ModelRequestLimits | None = None

    @model_validator(mode="before")
    @classmethod
    def _drop_v1_guardrails(cls, data):
        # shortcut: a Gateway head written before 3.0.0 still carries the retired CTL-9 Guardrail fields; they are
        # dropped on load for one roll. Remove once the outbox has rewritten the Gateway head (after the hub v10 roll).
        return _without(data, "guardrails", "guardrails_required")

    @model_validator(mode="after")
    def _distinct(self):
        if len(set(self.versions)) != len(self.versions):
            raise ValueError("Client versions must be distinct")
        if len({rule.level for rule in self.budgets}) != len(self.budgets):
            raise ValueError("A client has at most one budget rule per level")
        if len({(item.function_arn, item.phase) for item in self.interceptors}) != len(self.interceptors):
            raise ValueError("A custom interceptor runs at most once per phase")
        return self


class EnforcedBundle(ImmutableSchema):
    """The enforced hub bundle and its paired catalog; both fold into every client version (T1)."""

    bundle_digest: Digest
    catalog_digest: Digest | None = None


class HeadPin(ImmutableSchema):
    """DR24 A5: the approved configuration pin the outbox computed this head's versions from (a copy; the bucket is
    the Console manifest bucket). ``host.py approved-configuration`` stays the pin's only writer."""

    key: PinKey
    version: PinVersion
    sha256: PinSha256


HEAD_V1, HEAD_V2 = "aigp.gateway-head.v1", "aigp.gateway-head.v2"


class GatewayHead(ImmutableSchema):
    # v2 carries the pin, v1 never does. shortcut: v1 is accepted for one roll, then dropped (runbook
    # demo-live-batch-1.md, "Approved configuration pin in the Gateway head").
    schema_version: Literal["aigp.gateway-head.v1", "aigp.gateway-head.v2"] = HEAD_V1
    approved_configuration: HeadPin | None = None
    # The bundle head N was computed with; the interceptor folds the same value into its version.
    enforced: EnforcedBundle
    # Keyed by binding (SharedGatewayConfiguration.binding_key, T8.3): a client ID, or a scope_ref for a shared client.
    clients: dict[Ref, ClientControl] = Field(max_length=64)
    # The enforced hub head's budget rules and Gateway caps, so a spoke head re-resolves every client too.
    budget_rules: tuple[BudgetRule, ...] = Field(default=(), max_length=256)
    gateway_budget: GatewayBudget | None = None
    model_request: ModelRequestLimits | None = None

    @model_validator(mode="before")
    @classmethod
    def _drop_v1_guardrails(cls, data):
        return _without(data, "guardrail_scopes")  # shortcut: one roll, as ClientControl above

    @model_validator(mode="after")
    def _pinned_only_in_v2(self):
        if (self.schema_version == HEAD_V2) != (self.approved_configuration is not None):
            raise ValueError("A v2 Gateway head carries the approved configuration pin; a v1 head never does")
        return self


OVERRIDES_V1, OVERRIDES_V2, OVERRIDES_V3 = (
    "aigp.gateway-overrides.v1", "aigp.gateway-overrides.v2", "aigp.gateway-overrides.v3")
CONTROL_SET_ALGORITHM = "ECDSA_SHA_256"
# The Control signing key (control_bundles.SIGNING_KEY_ALIAS, console.ControlBundleSigningKey) signs control sets.
CONTROL_SET_KEY_ALIAS = "alias/aigp-control-bundle-signing"


class GatewayOverrides(ImmutableSchema):
    # v2 records may carry a budget cap (``budget_limit_usd``); v1 never does. The Console writes v2 only when its
    # parameter GatewayOverridesSchema is v2, set once every interceptor reads both (runbook demo-live-batch-1.md,
    # "Budget caps in the Gateway overrides"). v1 stays readable: the foundation's first document is v1.
    # v3 adds the signed control-set heads (control_sets.py); only v3 carries them.
    schema_version: Literal["aigp.gateway-overrides.v1", "aigp.gateway-overrides.v2", "aigp.gateway-overrides.v3"] = OVERRIDES_V1
    overrides: tuple[TargetAvailabilityOverride, ...] = Field(default=(), max_length=256)
    control_sets: tuple[SignedControlSet, ...] = Field(default=(), max_length=256)

    @model_validator(mode="after")
    def _caps_only_in_v2(self):
        if self.schema_version == OVERRIDES_V1 and any(item.budget_limit_usd is not None for item in self.overrides):
            raise ValueError("A v1 overrides document carries no budget cap")
        if self.schema_version != OVERRIDES_V3 and self.control_sets:
            raise ValueError("Only a v3 overrides document carries control sets")
        if len({item.record.scope_ref for item in self.control_sets}) != len(self.control_sets):
            raise ValueError("An overrides document carries one control-set head per scope")
        return self

    @model_serializer(mode="wrap")
    def _omit_empty_control_sets(self, handler):
        # A v1 or v2 document keeps its exact bytes, so an interceptor that predates v3 still reads it.
        data = handler(self)
        if not self.control_sets:
            data.pop("control_sets", None)
        return data


class ControlSetUnverified(RuntimeError):
    """A control set in the overrides document is unsigned, altered or signed by another key (fail closed)."""


class ControlSetVerifier:
    """kms:Verify of every control set the Gateway reads with the Control signing key alias (the one trusted key: KMS
    answers with the key the alias names, which must be the set's signing_key_ref). A verified (computed digest, signature) pair
    is cached, so KMS is called once per new head, not per request. boto3 is imported on first use."""

    def __init__(self, *, trusted_key_alias: str | None = CONTROL_SET_KEY_ALIAS, client_factory=None) -> None:
        self._trusted, self._client_factory, self._client, self._verified = trusted_key_alias, client_factory, None, set()

    def verify(self, document: GatewayOverrides) -> tuple[SignedControlSet, ...]:
        for item in document.control_sets:
            if not self._trusted:
                raise ControlSetUnverified("No trusted control-set key: every control set is refused")
            payload = control_set_payload(item.record, item.controls)
            computed = "sha256:" + hashlib.sha256(payload).hexdigest()
            if computed != item.record.digest:  # checked before the cache: altered content never rides a cached pair
                raise ControlSetUnverified(f"{item.record.scope_ref} does not match its digest")
            if (computed, item.signature) in self._verified:
                continue
            try:
                result = self._kms().verify(KeyId=self._trusted, Message=hashlib.sha256(payload).digest(),
                                            MessageType="DIGEST", SigningAlgorithm=CONTROL_SET_ALGORITHM,
                                            Signature=base64.b64decode(item.signature, validate=True))
            except Exception as error:  # KMSInvalidSignatureException included: unknown is never valid
                raise ControlSetUnverified(f"{item.record.scope_ref}: {error}") from None
            if not result.get("SignatureValid") or result.get("KeyId") != item.record.signing_key_ref:
                raise ControlSetUnverified(f"{item.record.scope_ref} failed kms:Verify with the trusted key")
            self._verified.add((computed, item.signature))
        return document.control_sets

    def _kms(self):
        if self._client is None:
            if self._client_factory is None:
                import boto3

                from aigp.shared.aws import sdk_config
                self._client_factory = lambda: boto3.client(  # noqa: E731
                    "kms", config=sdk_config(connect_timeout=2, read_timeout=3, total_max_attempts=2))
            self._client = self._client_factory()
        return self._client


class ApprovedConfigurationPin(ImmutableSchema):
    """DR24 A1: the approved onboarding configuration the interceptors and the outbox enforce, read at run time.

    ``host.py approved-configuration`` is its only writer (one hosted version in the Gateway control application);
    the reader re-checks the object's version, size and SHA-256 (platform_onboarding.configured_reference).
    """

    schema_version: Literal["aigp.approved-configuration-pin.v1"] = "aigp.approved-configuration-pin.v1"
    bucket: str = Field(pattern=r"^[a-z0-9][a-z0-9.-]{1,61}[a-z0-9]$")
    key: PinKey
    version: PinVersion
    sha256: PinSha256


class AppConfigDocumentReader[Document: BaseModel]:
    """In-process cache of one AppConfig profile with a fail-closed age bound."""

    def __init__(self, client, model: type[Document], *, application: str, environment: str,
                 profile: str, poll_interval_seconds: int = POLL_SECONDS, clock: Clock | None = None,
                 staleness_bound_seconds: int = STALENESS_BOUND_SECONDS):
        if type(poll_interval_seconds) is not int or not MIN_POLL_SECONDS <= poll_interval_seconds <= POLL_SECONDS:
            raise ValueError(f"AppConfig poll interval must be {MIN_POLL_SECONDS} to {POLL_SECONDS} seconds")
        self.client, self.model = client, model
        self.session = dict(ApplicationIdentifier=application, EnvironmentIdentifier=environment,
                            ConfigurationProfileIdentifier=profile,
                            RequiredMinimumPollIntervalInSeconds=poll_interval_seconds)
        self.interval = timedelta(seconds=poll_interval_seconds)
        self.bound = timedelta(seconds=staleness_bound_seconds)
        self.clock = clock or SystemClock()
        self.token = None
        self.document: Document | None = None
        self.invalid = False
        self.last_success = None
        self.next_poll = None

    def _poll(self):
        if self.token is None:
            self.token = self.client.start_configuration_session(**self.session)["InitialConfigurationToken"]
        result = self.client.get_latest_configuration(ConfigurationToken=self.token)
        self.token = result["NextPollConfigurationToken"]
        raw = result["Configuration"].read()
        if raw:  # empty means unchanged since the last poll
            try:
                self.document, self.invalid = self.model.model_validate(json.loads(raw)), False
            except ValueError:
                # Every call now refuses with 503 control_state_stale: say why (writer and reader schema drift).
                LOGGER.error("AppConfig document for %s failed validation",
                             self.session["ConfigurationProfileIdentifier"], exc_info=True)
                self.document, self.invalid = None, True
        self.last_success = self.clock.now()

    def poll_age_seconds(self) -> float | None:
        return None if self.last_success is None else (self.clock.now() - self.last_success).total_seconds()

    def current(self) -> Document:
        now = self.clock.now()
        if self.next_poll is None or now >= self.next_poll:
            self.next_poll = now + self.interval
            try:
                self._poll()
            except Exception:
                LOGGER.warning("AppConfig poll failed for %s", self.session["ConfigurationProfileIdentifier"],
                               exc_info=True)
                self.token = None  # keep the cache; the age bound decides
        if self.invalid:
            raise OverridesStale("The deployed AppConfig document failed validation")
        if self.document is None or self.last_success is None or now - self.last_success > self.bound:
            raise OverridesStale("AppConfig document is older than the staleness bound")
        return self.document

