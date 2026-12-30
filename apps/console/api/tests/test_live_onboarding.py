"""3.L: Execute > Onboarding, Check it's live and Roll back, on fakes (no AWS call)."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from decimal import Decimal
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient

from aigp.shared.identity import PrincipalIdentity, PrincipalType
from aigp_console_api import main as module
from aigp_console_api.auth import ConsolePrincipal, resolve_principal
from aigp_console_api.contracts import HealthProjection, ReleaseCandidate
from aigp_console_api.live_onboarding import ROLLBACK_KIND, LiveOnboarding, denied_in
from aigp_console_api.onboarding_repository import MemoryOnboardingRepository
from aigp_console_api.operations_contracts import RollbackRecord
from aigp_console_api.providers.aws.live_check import AwsLiveCheckReader
from aigp_console_api.providers.aws.live_reads import LiveReadUnavailable
from aigp_console_api.qualification import ReleaseRecord
from aigp_console_api.state import ConsoleState
from apps.console.api.tests.aws_shapes import shaped
from apps.console.api.tests.support.hub_head import seed_console_hub, seed_document

# The denied IAM actions come from their owner, the demo hub file (value-owners.yaml denied-iam-actions).
HUB = seed_document()
UC = "use-case:demo"
V1, V2 = "sha256:" + "1" * 64, "sha256:" + "2" * 64
T0 = datetime(2026, 12, 20, tzinfo=UTC)
NOW = T0 + timedelta(days=1)


def release(n: int, digest: str) -> tuple[ReleaseCandidate, ReleaseRecord]:
    ref = f"candidate:demo-{n}"
    candidate = ReleaseCandidate(candidate_ref=ref, release_id=f"release:{n}", system_ref="system:demo",
                                 system_digest=digest, control_profile_ref="control:hub", control_profile_digest=digest,
                                 source_revision=f"commit:{n}", signature_ref="issuer:fixture",
                                 ci_profile_ref="ci:reference@1", state="certified", evidence_refs=(),
                                 created_at=T0 + timedelta(hours=n))
    record = ReleaseRecord(release_ref=f"release:{ref}", candidate_ref=ref, application_ref=UC,
                           control_scope_ref="hub:root", bundle_version=1, bundle_digest=digest, kit_digest=digest,
                           conformance_report_digest=digest, signature_ref="issuer:fixture", stage="approved",
                           evidence="approved", submitted_by_ref="user:builder", approved_by_ref="user:controller",
                           registry_records={"prod": {"demo.Target": {"record_id": "abcdefABCDEF", "name": "demo.Target",
                                                                       "record_version": "1"}}},
                           updated_at=T0 + timedelta(hours=n))
    return candidate, record


def health(status="healthy") -> HealthProjection:
    return HealthProjection(component_ref="runtime:demo", scope_ref=UC, status=status, facets={},
                            observed_at=NOW - timedelta(minutes=1), expires_at=NOW + timedelta(hours=1))


def seeded(*digests) -> ConsoleState:
    from apps.console.api.tests.support.cost_rows import row

    state = ConsoleState()
    state.health["runtime:demo"] = health()
    state.usage_cost_daily[f"{UC}#{NOW.date()}"] = row(UC, NOW.date())  # a priced v2 cost row: cost-measured PASS
    for n, digest in enumerate(digests, start=1):
        candidate, record = release(n, digest)
        state.candidates[candidate.candidate_ref] = candidate
        state.release_records[record.release_ref] = record
    return state


class FakeReader:
    """The AWS describes of a healthy deploy; tests change one answer at a time."""
    def __init__(self, digest=V1):
        self.digest, self.fail, self.unencrypted, self.statements, self.total = digest, None, False, [], Decimal("1.2")
        self.target_status = "READY"

    def stacks(self, prefix, tag_key, tag_value):
        if self.fail:
            raise LiveReadUnavailable(self.fail)
        assert (prefix, tag_key, tag_value) == ("aigp-demo-uc-demo-", "aigp:use-case-ref", UC)
        return [{"StackName": "aigp-demo-uc-demo-prod", "Tags": [{"Key": tag_key, "Value": tag_value},
                                                               {"Key": "aigp:approved-digest", "Value": self.digest}]}]

    def resources(self, stack_name):
        return [{"ResourceType": "AWS::DynamoDB::Table", "PhysicalResourceId": "demo-table"},
                {"ResourceType": "AWS::IAM::Role", "PhysicalResourceId": "demo-runtime"}]

    def encryption(self, resource_type, physical_id):
        return None if self.unencrypted else "key:demo-use-case"

    def role_statements(self, role_name):
        return self.statements

    def gateway_targets(self, gateway_id):
        return [{"targetId": "T1", "name": "demo-agent", "status": self.target_status}]


class FakeRegistry:
    def __init__(self, digest=V1):
        self.digest = digest

    def current(self, stage, refs):
        return {ref.record_id: {"status": "APPROVED", "customMetadata": {"artifact_digest": self.digest}}
                for ref in refs.values()}


class FakeFeed:
    def __init__(self):
        from aigp_console_api.providers.aws.consumer_projection import MetricPayload, TracePayload
        self.bindings = (SimpleNamespace(application_ref=UC, scope_ref=UC, environment="environment:prod"),)
        self.rows = [SimpleNamespace(payload=object.__new__(kind), observed_at=NOW) for kind in (TracePayload, MetricPayload)]

    def query(self, *, application_ref, environment, limit):
        return self.rows, False


def service(state, reader=None, **changes) -> LiveOnboarding:
    hub = SimpleNamespace(denied_iam_actions=tuple(HUB["denied_iam_actions"]))  # the demo hub owns the list
    options = dict(reader=reader or FakeReader(), hub=lambda: hub, registry=FakeRegistry(), feed=FakeFeed(),
                   environ={"AIGP_HUB_GATEWAY_ID": "hub-gw", "AIGP_BUILD_SOURCE_BUCKET": "build-src",
                            "AIGP_CONSOLE_ENVIRONMENT": "demo"},
                   clock=lambda: NOW)
    return LiveOnboarding(state, MemoryOnboardingRepository(), **{**options, **changes})


def outcomes(result) -> dict[str, str]:
    return {item.kind.value: item.outcome.value for item in result.checks}


def test_an_approved_candidate_is_allowed_to_deploy_with_its_digest_and_numbered_commands():
    entry = service(seeded(V1)).entry(UC)
    assert entry.state == "allowed-to-deploy" and entry.last_check is None
    assert entry.allowed.approved_digest == V1 and entry.allowed.version == 1
    assert [item.step for item in entry.allowed.commands] == [1, 2, 3]
    assert "s3://build-src/hookup-kits/" + "1" * 64 in entry.allowed.commands[0].command
    assert "--stack-name aigp-demo-uc-demo-prod" in entry.allowed.commands[1].command
    assert f"aigp:approved-digest={V1}" in entry.allowed.commands[1].command


def test_all_six_checks_pass_then_the_use_case_is_onboarded():
    live = service(seeded(V1))
    result = live.check(UC, "user:executor")
    assert set(outcomes(result).values()) == {"PASS"}, result.checks
    assert result.onboarded and result.observed_digest == V1
    assert live.entry(UC).state == "onboarded"


def test_an_onboarded_use_case_that_fails_the_health_gate_is_a_rollback_candidate():
    state = seeded(V1)
    live = service(state)
    assert live.check(UC, "user:executor").onboarded and not live.entry(UC).rollback_candidate
    state.health["runtime:demo"] = health("unhealthy")
    assert outcomes(live.check(UC, "user:executor"))["health-gate"] == "FAIL"
    entry = live.entry(UC)
    assert entry.state == "check-failed" and entry.rollback_candidate


def test_a_digest_mismatch_blocks_onboarding():
    live = service(seeded(V1), FakeReader(digest=V2))
    result = live.check(UC, "user:executor")
    assert outcomes(result)["digest-match"] == "FAIL" and not result.onboarded
    assert live.entry(UC).state == "check-failed"


def test_an_aws_error_is_unknown_with_the_error_passed_through():
    reader = FakeReader()
    reader.fail = "cloudformation describe_stacks: AccessDenied: not authorized"
    result = service(seeded(V1), reader).check(UC, "user:executor")
    for kind in ("digest-match", "hub-security"):
        check = next(item for item in result.checks if item.kind.value == kind)
        assert check.outcome.value == "UNKNOWN" and "AccessDenied: not authorized" in check.detail
    assert not result.onboarded


@pytest.mark.parametrize("change", ["unencrypted", "denied"])
def test_hub_security_fails_on_unencrypted_data_or_a_denied_iam_action(change):
    reader = FakeReader()
    reader.unencrypted = change == "unencrypted"
    reader.statements = [{"Effect": "Allow", "Action": "iam:*", "Resource": "*"}] if change == "denied" else []
    result = service(seeded(V1), reader).check(UC, "user:executor")
    assert outcomes(result)["hub-security"] == "FAIL" and not result.onboarded


def test_a_target_not_ready_does_not_onboard():
    reader = FakeReader()
    reader.target_status = "CREATING"
    result = service(seeded(V1), reader).check(UC, "user:executor")
    assert outcomes(result)["gateway-target-present"] in {"FAIL", "UNKNOWN"} and not result.onboarded


def test_missing_cost_is_unknown_and_only_a_warning():
    state = seeded(V1)
    state.usage_cost_daily.clear()
    result = service(state, FakeReader()).check(UC, "user:executor")
    assert outcomes(result)["cost-measured"] == "UNKNOWN" and result.onboarded


def test_cost_measured_passes_on_a_priced_v2_row_in_the_last_14_days():
    from apps.console.api.tests.support.cost_rows import row

    state = seeded(V1)
    live = service(state, FakeReader())
    today = live.clock().date()
    check = live._cost(UC, live.clock())
    assert check.outcome == "PASS" and "1.5 USD estimated" in check.detail
    state.usage_cost_daily[f"{UC}#{today}"] = row(UC, today, model="0", runtime="0")
    assert live._cost(UC, live.clock()).outcome == "UNKNOWN"  # a row with no cost is not a measured cost


def test_unwired_feed_gateway_and_registry_are_unknown_never_pass():
    state = seeded(V1)
    state.health.clear()
    result = service(state, registry=None, feed=None, environ={"AIGP_CONSOLE_ENVIRONMENT": "demo"}).check(UC, "user:executor")
    assert {key: value for key, value in outcomes(result).items() if value != "PASS"} == {
        "telemetry-seen": "UNKNOWN", "gateway-target-present": "UNKNOWN", "registry-record-present": "UNKNOWN",
        "health-gate": "UNKNOWN"}


def test_denied_actions_match_wildcards_and_notaction_cannot_be_told():
    denied = tuple(HUB["denied_iam_actions"])
    hits, unknown = denied_in([{"Effect": "Allow", "Action": ["s3:GetObject", "IAM:Create*"]},
                               {"Effect": "Deny", "Action": "*"}, {"Effect": "Allow", "NotAction": "s3:*"}], denied)
    assert hits == sorted(item for item in denied if item.lower().startswith("iam:create")) and hits
    assert len(unknown) == 1


def test_the_reader_passes_aws_errors_through_and_makes_no_client_on_import():
    @shaped("cloudformation")
    class Boom:
        def describe_stacks(self, **_):
            raise RuntimeError("ThrottlingException: Rate exceeded")
    with pytest.raises(LiveReadUnavailable, match="ThrottlingException: Rate exceeded"):
        AwsLiveCheckReader(client_factory=lambda service: Boom()).stacks("aigp-demo-uc-demo-", "k", UC)


@pytest.fixture
def console(monkeypatch):
    monkeypatch.setenv("AIGP_CONSOLE_AUTH_MODE", "development")
    monkeypatch.setattr("aigp_console_api.executor_routes.overrides_publisher", lambda: None)
    state = seeded(V1, V2)
    seed_console_hub(state, ("deployment.rollback_pause_days",))
    built = {}

    def wiring(state_, onboarding, environ=None):
        built["live"] = service(state_)
        return built["live"]
    monkeypatch.setattr("aigp_console_api.live_onboarding.live_onboarding_from_environment", wiring)
    app = module.create_app(state)
    actions = ["execute:read", "execute:resilience"]

    def principal():
        identity = PrincipalIdentity(principal_type=PrincipalType.HUMAN, subject_key="actor:executor",
                                     identity_provider="local", security_domain_id="security-domain:reference")
        return ConsolePrincipal(identity, frozenset(actions), frozenset({UC}))
    app.dependency_overrides[resolve_principal] = principal
    return TestClient(app, raise_server_exceptions=False), state, built["live"], actions


def test_routes_list_entries_and_run_check_it_is_live(console):
    client, _, _, _ = console
    [entry] = client.get("/v1/execute/onboarding").json()
    assert entry["allowed"]["version"] == 2 and entry["allowed"]["approved_digest"] == V2
    response = client.post(f"/v1/execute/onboarding/{UC}/check-live")
    assert response.status_code == 200, response.text
    assert response.json()["onboarded"] is False  # the fake stacks carry v1's digest
    assert client.get("/v1/execute/onboarding").json()[0]["state"] == "check-failed"


def test_roll_back_pauses_the_use_case_and_allows_v_n_minus_1(console):
    client, state, live, _ = console
    bad = client.post("/v1/execute/rollback", json={"use_case_ref": UC, "from_version": 3, "to_version": 2,
                                                     "reason": "error rate"}, headers={"Idempotency-Key": "rb-0"})
    assert bad.status_code == 409 and state.overrides == {}  # nothing paused for a wrong version
    response = client.post("/v1/execute/rollback", json={"use_case_ref": UC, "from_version": 2, "to_version": 1,
                                                          "reason": "error rate"}, headers={"Idempotency-Key": "rb-1"})
    assert response.status_code == 200, response.text
    assert response.json()["approved_digest"] == V1 and response.json()["state"] == "allowed-to-deploy"
    [override] = state.overrides.values()
    assert (override.routing_scope, override.target_ref, override.reason_code) == (UC, "*", "executor_pause")
    [entry] = client.get("/v1/execute/onboarding").json()
    assert entry["allowed"]["version"] == 1 and entry["allowed"]["rollback_from_version"] == 2
    assert entry["allowed"]["approved_digest"] == V1
    # Check it's live on the rolled-back v1 passes (the fake stacks carry v1) and moves the rollback record.
    assert client.post(f"/v1/execute/onboarding/{UC}/check-live").json()["onboarded"] is True
    [record] = live.repository.list(UC, ROLLBACK_KIND, RollbackRecord)
    assert record.state == "onboarded" and record.revision == 2
