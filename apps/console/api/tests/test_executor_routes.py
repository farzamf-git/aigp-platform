"""CON-5: the Executor's Pause, Disable route, Revoke credential and Restore (a security control); no network."""

from __future__ import annotations

from datetime import timedelta

import pytest
from fastapi.testclient import TestClient

from aigp.shared.identity import PrincipalIdentity, PrincipalType
from aigp_console_api import main as module
from aigp_console_api.auth import ConsolePrincipal, resolve_principal
from aigp_console_api.contracts import utc_now
from aigp_console_api.providers.aws.override_publisher import overrides_publisher_from_environment
from aigp_console_api.state import ConsoleState
from apps.console.api.tests.test_control_bundles import FakeAppConfig

SCOPE = "application:spoke-a"
OPERATOR = frozenset({"execute:read", "execute:prepare", "execute:approve", "execute:promote", "execute:resilience"})
PERSONAS = {
    "reader": (frozenset({"fleet:read", "releases:read", "evidence:query"}), frozenset({SCOPE})),
    "builder": (frozenset({"build:read", "build:edit", "build:nominate"}), frozenset({SCOPE})),
    "executor-of-another-spoke": (OPERATOR, frozenset({"application:spoke-b"})),
    "executor": (OPERATOR, frozenset({SCOPE})),
}


class Publisher:
    """Fake AppConfig overrides publisher; can be set to fail."""
    def __init__(self, fail=False):
        self.documents, self.fail = [], fail

    def publish(self, documents, *, description):
        """Record the published documents, or raise the configured failure."""
        if self.fail:
            raise self.fail if isinstance(self.fail, Exception) else RuntimeError("AppConfig unavailable")
        self.documents.append(documents())


@pytest.fixture
def console(monkeypatch):
    return _console(monkeypatch)


@pytest.fixture
def console_v2(monkeypatch):
    """GatewayOverridesSchema v2: every interceptor reads budget caps."""
    monkeypatch.setenv("AIGP_GATEWAY_OVERRIDES_SCHEMA", "v2")
    return _console(monkeypatch)


def _console(monkeypatch):
    monkeypatch.setenv("AIGP_CONSOLE_AUTH_MODE", "development")
    publisher = Publisher()
    monkeypatch.setattr("aigp_console_api.executor_routes.overrides_publisher", lambda: publisher)
    state = ConsoleState()
    app = module.create_app(state)
    holder = ["executor"]

    def principal():
        actions, scopes = PERSONAS[holder[0]]
        identity = PrincipalIdentity(principal_type=PrincipalType.HUMAN, subject_key="actor:" + holder[0],
                                     identity_provider="local", security_domain_id="security-domain:reference")
        return ConsolePrincipal(identity, actions, scopes)

    app.dependency_overrides[resolve_principal] = principal
    return TestClient(app, raise_server_exceptions=False), state, holder, publisher


def body(kind="pause", **extra):
    """A pause or restore request body for the test routing scope."""
    return {"routing_scope": SCOPE, "kind": kind, "expires_at": (utc_now() + timedelta(hours=1)).isoformat(), **extra}


@pytest.mark.parametrize("persona", ["reader", "builder", "executor-of-another-spoke"])
@pytest.mark.parametrize("path, payload", [
    ("/v1/execute/pause", body()),
    ("/v1/execute/pause", body("disable_route", tool_name="search")),
    ("/v1/execute/pause", body("revoke_credential")),
    ("/v1/execute/restore", {"routing_scope": SCOPE, "target_ref": "*"}),
])
def test_only_an_executor_of_the_scope_may_pause_or_restore(console, persona, path, payload):
    client, state, holder, publisher = console
    holder[0] = persona
    response = client.post(path, json=payload, headers={"Idempotency-Key": "k-" + persona})
    assert response.status_code == 403, response.text
    assert state.overrides == {} and publisher.documents == []


def test_pause_blocks_the_whole_use_case_and_publishes_the_gateway_document(console):
    client, state, _, publisher = console
    response = client.post("/v1/execute/pause", json=body(), headers={"Idempotency-Key": "pause-1"})
    assert response.status_code == 200, response.text
    view = response.json()
    assert view["blocking_target_refs"] == ["*"] and view["gateway_published"] is True
    assert view["overrides"][0]["reason_code"] == "executor_pause"
    [document] = publisher.documents
    assert [item.target_ref for item in document.overrides] == ["*"]
    # A replay with the same key returns the same record and republishes the same set.
    replay = client.post("/v1/execute/pause", json=body() | {"expires_at": view["overrides"][0]["expires_at"]},
                         headers={"Idempotency-Key": "pause-1"})
    assert replay.status_code == 200 and replay.json()["overrides"] == view["overrides"]
    assert len(state.overrides) == 1


def test_disable_route_and_revoke_credential_use_the_same_override_path(console):
    client, _, _, publisher = console
    route = client.post("/v1/execute/pause", json=body("disable_route", tool_name="search"),
                        headers={"Idempotency-Key": "route-1"})
    assert route.json()["blocking_target_refs"] == ["search"]
    revoke = client.post("/v1/execute/pause", json=body("revoke_credential"), headers={"Idempotency-Key": "revoke-1"})
    assert revoke.json()["blocking_target_refs"] == ["*", "search"]
    assert {item.reason_code for item in publisher.documents[-1].overrides} == {"route_disabled", "credential_revoked"}


def test_a_v1_writer_refuses_a_budget_cap_and_keeps_writing_the_v1_document(console):
    """GatewayOverridesSchema empty (v1): interceptors older than v2 may still run, so nothing is capped."""
    from aigp_console_api.providers.aws.override_reader import OVERRIDES_V1

    client, state, _, publisher = console
    refused = client.post("/v1/execute/pause", json=body("cap_budget", budget_limit_usd="0.000001"),
                          headers={"Idempotency-Key": "cap-v1"})
    assert refused.status_code == 409 and refused.json()["detail"]["code"] == "GATEWAY_OVERRIDES_SCHEMA_V1"
    assert state.overrides == {} and publisher.documents == []
    assert client.post("/v1/execute/pause", json=body(), headers={"Idempotency-Key": "p-v1"}).status_code == 200
    [document] = publisher.documents
    content = document.model_dump_json()
    assert document.schema_version == OVERRIDES_V1 and "budget_limit_usd" not in content  # what a v1 reader reads
    from aigp_console_api.executor_routes import overrides_schema
    assert overrides_schema({}) == "v1" and overrides_schema({"AIGP_GATEWAY_OVERRIDES_SCHEMA": "v2"}) == "v2"
    with pytest.raises(RuntimeError):
        overrides_schema({"AIGP_GATEWAY_OVERRIDES_SCHEMA": "v4"})


def test_a_budget_cap_is_its_own_expiring_record_on_the_same_override_path_and_restores_by_cas(console_v2):
    """The demo budget check's probe: no hub publish, a scoped expiring cap that blocks no target, lifted by a CAS."""
    from aigp_console_api.providers.aws.control_bundle_outbox import gateway_document
    from aigp_console_api.providers.aws.override_reader import OVERRIDES_V2, GatewayOverrides

    client, state, _, publisher = console_v2
    client.post("/v1/execute/pause", json=body(), headers={"Idempotency-Key": "pause-c"})  # a Pause stays separate
    cap = client.post("/v1/execute/pause", json=body("cap_budget", budget_limit_usd="0.000001"),
                      headers={"Idempotency-Key": "cap-1"})
    assert cap.status_code == 200, cap.text
    view = cap.json()
    assert view["capped_target_refs"] == ["budget:use_case"] and view["blocking_target_refs"] == ["*"]
    record = next(item for item in view["overrides"] if item["target_ref"] == "budget:use_case")
    assert (record["action"], record["reason_code"], record["budget_limit_usd"]) == (
        "cap_budget", "budget_capped", "0.000001")
    document = publisher.documents[-1]
    assert document.schema_version == OVERRIDES_V2 and len(document.overrides) == 2
    assert GatewayOverrides.model_validate_json(gateway_document(document)) == document  # the #398 writer check
    restore = {"routing_scope": SCOPE, "target_ref": "budget:use_case"}
    assert client.post("/v1/execute/restore", json=restore, headers={"Idempotency-Key": "r"}).status_code == 409
    lifted = client.post("/v1/execute/restore", json=restore | {"expected_version": record["version"]},
                         headers={"Idempotency-Key": "r1"}).json()
    assert lifted["capped_target_refs"] == [] and lifted["blocking_target_refs"] == ["*"]  # the Pause is untouched
    assert [item.target_ref for item in publisher.documents[-1].overrides if item.action == "cap_budget"] == []
    for payload in (body("cap_budget"), body(budget_limit_usd="1"), body("cap_budget", budget_limit_usd="0"),
                    body("disable_route", tool_name="budget:use_case")):
        assert client.post("/v1/execute/pause", json=payload, headers={"Idempotency-Key": "bad"}).status_code == 422
    assert len(state.overrides) == 2


def test_restore_is_idempotent_and_a_moved_record_is_a_conflict(console):
    client, _, _, publisher = console
    never = client.post("/v1/execute/restore", json={"routing_scope": SCOPE, "target_ref": "*"})
    assert never.status_code == 200 and never.json()["blocking_target_refs"] == []
    client.post("/v1/execute/pause", json=body(), headers={"Idempotency-Key": "pause-2"})
    stale = client.post("/v1/execute/restore", json={"routing_scope": SCOPE, "target_ref": "*"},
                        headers={"Idempotency-Key": "restore-stale"})
    assert stale.status_code == 409
    restore = {"routing_scope": SCOPE, "target_ref": "*", "expected_version": 1}
    first = client.post("/v1/execute/restore", json=restore, headers={"Idempotency-Key": "restore-1"})
    assert first.status_code == 200 and first.json()["blocking_target_refs"] == []
    again = client.post("/v1/execute/restore", json=restore, headers={"Idempotency-Key": "restore-2"})
    assert again.status_code == 200 and again.json()["overrides"] == first.json()["overrides"]
    assert publisher.documents[-1].overrides[0].action == "restore"


def expire(state):
    """Age every record past its expiry, as demo's credential revoke was (run s24, 7 Dec): no route writes this."""
    for key, item in state.overrides.items():
        state.overrides[key] = item.model_copy(update={"created_at": utc_now() - timedelta(hours=2),
                                                       "expires_at": utc_now() - timedelta(hours=1)})


def test_an_expired_override_is_marked_expired_and_blocks_nothing(console):
    client, state, _, _ = console
    client.post("/v1/execute/pause", json=body("revoke_credential"), headers={"Idempotency-Key": "revoke-x"})
    expire(state)
    view = client.get("/v1/execute/pause", params={"routing_scope": SCOPE}).json()
    assert view["expired_target_refs"] == ["*"] and view["blocking_target_refs"] == []


def test_restoring_an_expired_override_marks_it_restored_at_a_new_version(console):
    client, state, _, publisher = console
    client.post("/v1/execute/pause", json=body("revoke_credential"), headers={"Idempotency-Key": "revoke-y"})
    expire(state)
    restored = client.post("/v1/execute/restore", json={"routing_scope": SCOPE, "target_ref": "*",
                                                         "expected_version": 1}, headers={"Idempotency-Key": "r-y"})
    assert restored.status_code == 200, restored.text
    [record] = restored.json()["overrides"]
    assert record["action"] == "restore" and record["version"] == 2
    assert restored.json()["expired_target_refs"] == [] and publisher.documents[-1].overrides[0].action == "restore"


def test_pause_validation_refuses_before_any_write(console):
    client, state, _, _ = console
    for payload in (body("disable_route"), body(tool_name="search"), body("disable_route", tool_name="*"),
                    body() | {"expires_at": (utc_now() - timedelta(minutes=1)).isoformat()}):
        assert client.post("/v1/execute/pause", json=payload, headers={"Idempotency-Key": "bad"}).status_code == 422
    assert client.post("/v1/execute/pause", json=body()).status_code == 400
    assert state.overrides == {}


def test_a_failed_gateway_deploy_is_retryable_with_the_same_key(console):
    client, state, _, publisher = console
    publisher.fail = True
    assert client.post("/v1/execute/pause", json=body(), headers={"Idempotency-Key": "p"}).status_code == 502
    publisher.fail = False
    record = next(iter(state.overrides.values()))
    retry = client.post("/v1/execute/pause", json=body() | {"expires_at": record.expires_at.isoformat()},
                        headers={"Idempotency-Key": "p"})
    assert retry.status_code == 200 and len(publisher.documents) == 1


def test_hosted_console_without_a_publisher_refuses(monkeypatch):
    monkeypatch.setenv("AIGP_CONSOLE_AUTH_MODE", "development")
    monkeypatch.setattr("aigp_console_api.executor_routes.overrides_publisher", lambda: None)
    monkeypatch.setattr("aigp_console_api.executor_routes._development", lambda: False)
    state = ConsoleState()
    app = module.create_app(state)
    identity = PrincipalIdentity(principal_type=PrincipalType.HUMAN, subject_key="actor:x",
                                 identity_provider="local", security_domain_id="security-domain:reference")
    app.dependency_overrides[resolve_principal] = lambda: ConsolePrincipal(identity, OPERATOR, frozenset({SCOPE}))
    client = TestClient(app, raise_server_exceptions=False)
    response = client.post("/v1/execute/pause", json=body(), headers={"Idempotency-Key": "p"})
    assert response.status_code == 503
    assert state.overrides == {}  # refused before the record: nothing is paused that the Gateway never sees


def test_publisher_configuration_is_all_or_nothing():
    assert overrides_publisher_from_environment({}) is None
    with pytest.raises(RuntimeError):
        overrides_publisher_from_environment({"AIGP_GATEWAY_APPCONFIG_APPLICATION": "app"})
    from aigp_console_api.providers.aws.override_reader import GatewayOverrides

    appconfig = FakeAppConfig()
    appconfig.seed(application="app", environment="env", profile="profile", content=b"{}")
    environ = {"AIGP_GATEWAY_APPCONFIG_APPLICATION": "app", "AIGP_GATEWAY_OVERRIDES_ENVIRONMENT": "env",
               "AIGP_GATEWAY_OVERRIDES_PROFILE": "profile", "AIGP_GATEWAY_OVERRIDES_STRATEGY": "zero"}
    publisher = overrides_publisher_from_environment(environ, client_factory=lambda: appconfig)
    assert publisher.publish(GatewayOverrides, description="pause") == 2
    assert appconfig.deployed[-1] | {"Description": None} == {
        "ApplicationId": "app", "EnvironmentId": "env", "DeploymentStrategyId": "zero",
        "ConfigurationProfileId": "profile", "ConfigurationVersion": "2", "Description": None}


# DR20: one write path for the overrides; concurrent writers on the record and on the AppConfig document.

def _hosted_console(monkeypatch, appconfig):
    """A Console whose publisher is the real AppConfig publisher on ``appconfig`` (no network)."""
    from aigp_console_api.providers.aws.override_reader import GatewayOverrides

    monkeypatch.setenv("AIGP_CONSOLE_AUTH_MODE", "development")
    appconfig.seed(application="app", environment="env", profile="profile",
                   content=GatewayOverrides().model_dump_json().encode())  # the foundation's first document
    environ = {"AIGP_GATEWAY_APPCONFIG_APPLICATION": "app", "AIGP_GATEWAY_OVERRIDES_ENVIRONMENT": "env",
               "AIGP_GATEWAY_OVERRIDES_PROFILE": "profile", "AIGP_GATEWAY_OVERRIDES_STRATEGY": "zero"}
    publisher = overrides_publisher_from_environment(environ, client_factory=lambda: appconfig)
    monkeypatch.setattr("aigp_console_api.executor_routes.overrides_publisher", lambda: publisher)
    state = ConsoleState()
    app = module.create_app(state)
    identity = PrincipalIdentity(principal_type=PrincipalType.HUMAN, subject_key="actor:executor",
                                 identity_provider="local", security_domain_id="security-domain:reference")
    app.dependency_overrides[resolve_principal] = lambda: ConsolePrincipal(identity, *PERSONAS["executor"])
    return TestClient(app, raise_server_exceptions=False), state


def _served(appconfig):
    from aigp_console_api.providers.aws.override_reader import GatewayOverrides

    version = int(appconfig.deployed[-1]["ConfigurationVersion"])
    return GatewayOverrides.model_validate_json(appconfig.hosted["profile"][version - 1])


def test_two_writers_of_one_record_one_wins_and_the_other_gets_409_then_succeeds_on_reread(monkeypatch):
    appconfig = FakeAppConfig()
    client, state = _hosted_console(monkeypatch, appconfig)
    expires = (utc_now() + timedelta(hours=1)).isoformat()
    first = client.post("/v1/execute/pause", json=body() | {"expires_at": expires}, headers={"Idempotency-Key": "a"})
    # The second writer read the same (empty) state, so it sends the same expected_version.
    second = client.post("/v1/execute/pause", json=body("revoke_credential") | {"expires_at": expires},
                         headers={"Idempotency-Key": "b"})
    assert first.status_code == 200 and second.status_code == 409, second.text
    assert [item.reason_code for item in state.overrides.values()] == ["executor_pause"]
    version = client.get(f"/v1/execute/pause?routing_scope={SCOPE}").json()["overrides"][0]["version"]
    retry = client.post("/v1/execute/pause", json=body("revoke_credential", expected_version=version)
                        | {"expires_at": expires}, headers={"Idempotency-Key": "b2"})
    assert retry.status_code == 200, retry.text
    # Seed, then one hosted version and one deployment per winning write; the served document is the newest.
    assert len(appconfig.hosted["profile"]) == 3 and [item["ConfigurationVersion"] for item in appconfig.deployed] == ["2", "3"]
    assert [item.reason_code for item in _served(appconfig).overrides] == ["credential_revoked"]


def test_concurrent_publishers_never_overwrite_each_other_on_the_appconfig_document():
    """Two Console API instances: B hosts and deploys between A's read and A's write. A's create is refused
    (LatestVersionNumber), A re-reads the records and hosts the next version with both; nothing rolls back."""
    from aigp_console_api.providers.aws.override_publisher import AppConfigOverridesPublisher
    from aigp_console_api.providers.aws.override_reader import GatewayOverrides

    appconfig = FakeAppConfig()
    appconfig.seed(application="app", environment="env", profile="profile",
                   content=GatewayOverrides().model_dump_json().encode())
    a, b = (AppConfigOverridesPublisher(appconfig, application="app", environment="env", profile="profile",
                                        strategy="zero", sleep=lambda _s: None) for _ in "ab")
    records, reads = [], []

    def documents_a():
        reads.append(len(records))
        if len(reads) == 1:  # B commits its record and publishes while A holds its first read
            records.append("b")
            b.publish(lambda: GatewayOverrides(overrides=()), description="b")
        return GatewayOverrides(overrides=())

    records.append("a")
    assert a.publish(documents_a, description="a") == 3
    assert reads == [1, 2]  # A's second attempt re-read the records, B's included
    assert [item["ConfigurationVersion"] for item in appconfig.deployed] == ["2", "3"]
    assert len(appconfig.hosted["profile"]) == 3


def test_a_writer_that_keeps_losing_gets_a_typed_409_and_the_same_key_retries(monkeypatch):
    from aigp_console_api.providers.aws.override_publisher import (
        CONFLICT_ATTEMPTS,
        AppConfigOverridesPublisher,
        OverridesConflict,
    )
    from aigp_console_api.providers.aws.override_reader import GatewayOverrides

    appconfig = FakeAppConfig()
    appconfig.seed(application="app", environment="env", profile="profile", content=b"{}")
    publisher = AppConfigOverridesPublisher(appconfig, application="app", environment="env", profile="profile",
                                            strategy="zero", sleep=lambda _s: None)

    def always_moved():  # another writer hosts a version after every read
        appconfig.create_hosted_configuration_version(ApplicationId="app", ConfigurationProfileId="profile",
                                                      Content=b"{}", ContentType="application/json")
        return GatewayOverrides()

    with pytest.raises(OverridesConflict):
        publisher.publish(always_moved, description="loser")
    assert len(appconfig.hosted["profile"]) == 1 + CONFLICT_ATTEMPTS and appconfig.deployed == []

    monkeypatch.setenv("AIGP_CONSOLE_AUTH_MODE", "development")
    fake = Publisher(fail=OverridesConflict("moved"))
    monkeypatch.setattr("aigp_console_api.executor_routes.overrides_publisher", lambda: fake)
    app = module.create_app(ConsoleState())
    identity = PrincipalIdentity(principal_type=PrincipalType.HUMAN, subject_key="actor:executor",
                                 identity_provider="local", security_domain_id="security-domain:reference")
    app.dependency_overrides[resolve_principal] = lambda: ConsolePrincipal(identity, *PERSONAS["executor"])
    client = TestClient(app, raise_server_exceptions=False)
    payload = body()
    conflict = client.post("/v1/execute/pause", json=payload, headers={"Idempotency-Key": "k"})
    assert conflict.status_code == 409 and "same Idempotency-Key" in conflict.json()["detail"]
    fake.fail = False
    assert client.post("/v1/execute/pause", json=payload, headers={"Idempotency-Key": "k"}).status_code == 200
    assert len(fake.documents) == 1


def test_a_deployment_in_progress_is_waited_for_and_the_wait_is_bounded():
    from aigp_console_api.providers.aws.control_bundle_outbox import DeploymentInProgress
    from aigp_console_api.providers.aws.override_publisher import (
        IDLE_POLLS,
        AppConfigOverridesPublisher,
    )
    from aigp_console_api.providers.aws.override_reader import GatewayOverrides

    appconfig = FakeAppConfig()
    appconfig.seed(application="app", environment="env", profile="profile", content=b"{}")
    running = {"DeploymentNumber": 2, "ConfigurationProfileId": "profile", "ConfigurationVersion": "1",
               "State": "DEPLOYING"}
    appconfig.deployments["env"].append(running)
    sleeps = []

    def sleep(seconds):
        sleeps.append(seconds)
        if len(sleeps) == 2:
            running["State"] = "COMPLETE"

    publisher = AppConfigOverridesPublisher(appconfig, application="app", environment="env", profile="profile",
                                            strategy="zero", sleep=sleep)
    assert publisher.publish(GatewayOverrides, description="after the running one") == 2
    assert len(sleeps) == 2 and [item["ConfigurationVersion"] for item in appconfig.deployed] == ["2"]

    appconfig.deployments["env"].append({"DeploymentNumber": 4, "ConfigurationProfileId": "profile",
                                         "ConfigurationVersion": "2", "State": "BAKING"})
    sleeps.clear()
    with pytest.raises(DeploymentInProgress):
        publisher.publish(GatewayOverrides, description="never idle")
    assert len(sleeps) == IDLE_POLLS - 1 and len(appconfig.hosted["profile"]) == 2  # nothing hosted while busy


def test_a_refused_start_deployment_is_retried_once_the_environment_is_free():
    from aigp_console_api.providers.aws.override_publisher import AppConfigOverridesPublisher
    from aigp_console_api.providers.aws.override_reader import GatewayOverrides

    appconfig = FakeAppConfig(fail=1)  # StartDeployment: ConflictException (another deployment started)
    appconfig.seed(application="app", environment="env", profile="profile", content=b"{}")
    publisher = AppConfigOverridesPublisher(appconfig, application="app", environment="env", profile="profile",
                                            strategy="zero", sleep=lambda _s: None)
    assert publisher.publish(GatewayOverrides, description="retry") == 2
    assert [item["ConfigurationVersion"] for item in appconfig.deployed] == ["2"]


def test_drain_writes_the_drain_override_on_the_pause_path_and_applies_no_forbid(monkeypatch):
    # 2.K: Drain goes through the executor overrides route (the durable drain route is gone); no Cedar forbid.
    calls = []

    class Forbids:
        def apply(self, **kwargs):
            calls.append("apply")
            return "job:forbid"

        def lift(self, **kwargs):
            calls.append("lift")
            return "job:lift"

        def state(self, **_kwargs):
            return "ACTIVE", None

        def engine_state(self, **_kwargs):
            return {}

    monkeypatch.setattr("aigp_console_api.policy_routes.pause_forbids_from_environment", lambda _service: Forbids())
    client, state, _, _ = _console(monkeypatch)
    drained = client.post("/v1/execute/pause", json=body("drain"), headers={"Idempotency-Key": "d"})
    assert drained.status_code == 200, drained.text
    [record] = state.overrides.values()
    assert (record.action, record.reason_code, record.target_ref) == ("drain", "executor_drain", "*")
    assert drained.json()["policy_operation_ref"] is None and calls == []


def test_pause_publishes_its_forbid_before_the_record_and_restore_lifts_it(monkeypatch):
    from fastapi import HTTPException

    calls = []

    class Forbids:
        def apply(self, **kwargs):
            calls.append(("apply", kwargs["routing_scope"], kwargs["target_ref"]))
            if kwargs["target_ref"] == "refused":
                raise HTTPException(409, "engine is LOG_ONLY")
            return "job:forbid"

        def lift(self, **kwargs):
            calls.append(("lift", kwargs["routing_scope"], kwargs["target_ref"]))
            return "job:lift"

        def state(self, **_kwargs):
            return "ACTIVE", None

        def engine_state(self, **_kwargs):
            return {}

    monkeypatch.setattr("aigp_console_api.policy_routes.pause_forbids_from_environment", lambda _service: Forbids())
    client, state, _, _ = _console(monkeypatch)
    paused = client.post("/v1/execute/pause", json=body(), headers={"Idempotency-Key": "p"})
    assert paused.json()["policy_operation_ref"] == "job:forbid" and len(state.overrides) == 1
    refused = client.post("/v1/execute/pause", json=body("disable_route", tool_name="refused"),
                          headers={"Idempotency-Key": "r"})
    assert refused.status_code == 409 and len(state.overrides) == 1  # no forbid, no record
    stale = client.post("/v1/execute/restore", json={"routing_scope": SCOPE, "target_ref": "*"},
                        headers={"Idempotency-Key": "s"})
    assert stale.status_code == 409  # the record moved: nothing lifted
    restored = client.post("/v1/execute/restore", json={"routing_scope": SCOPE, "target_ref": "*",
                                                        "expected_version": 1}, headers={"Idempotency-Key": "u"})
    assert restored.json()["policy_operation_ref"] == "job:lift", restored.text
    assert calls == [("apply", SCOPE, "*"), ("apply", SCOPE, "refused"), ("lift", SCOPE, "*")]


def test_a_pause_blocks_only_once_its_forbid_is_active_and_cannot_be_restored_while_applying(monkeypatch):
    """demo run-22..24 (15 Nov): pause answered 'blocking *' while its forbid was CREATING, later CREATE_FAILED."""
    from types import SimpleNamespace

    from aigp_console_api.contracts import JobState

    forbid = {"mode": None, "latest": SimpleNamespace(state=JobState.RUNNING, failure=None)}

    class Forbids:
        def apply(self, **_kwargs):
            return "job:forbid"

        def lift(self, **_kwargs):
            raise AssertionError("a pending forbid is never lifted")

        def state(self, **_kwargs):
            return forbid["mode"], forbid["latest"]

        def engine_state(self, **_kwargs):
            return {}

    monkeypatch.setattr("aigp_console_api.policy_routes.pause_forbids_from_environment", lambda _service: Forbids())
    client, _state, _, _ = _console(monkeypatch)
    paused = client.post("/v1/execute/pause", json=body(), headers={"Idempotency-Key": "p"}).json()
    assert paused["blocking_target_refs"] == [] and paused["pending_target_refs"] == ["*"]
    early = client.post("/v1/execute/restore", json={"routing_scope": SCOPE, "target_ref": "*", "expected_version": 1},
                        headers={"Idempotency-Key": "e"})
    assert early.status_code == 409  # refused before the record CAS: nothing restored, nothing lifted
    reason = "Overly Restrictive: Policy Engine will deny every request"
    forbid["latest"] = SimpleNamespace(state=JobState.FAILED, failure=reason)
    failed = client.get("/v1/execute/pause", params={"routing_scope": SCOPE}).json()
    assert failed["blocking_target_refs"] == [] and failed["failed_target_refs"] == {"*": reason}  # verbatim
    forbid.update(mode="ACTIVE", latest=SimpleNamespace(state=JobState.SUCCEEDED, failure=None))
    assert client.get("/v1/execute/pause", params={"routing_scope": SCOPE}).json()["blocking_target_refs"] == ["*"]
