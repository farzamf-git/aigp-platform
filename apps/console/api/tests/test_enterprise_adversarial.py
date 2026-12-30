"""Enterprise gates must survive direct requests and edited configuration."""

import pytest
from fastapi.testclient import TestClient

from aigp.shared.identity import PrincipalIdentity, PrincipalType
from aigp_console_api.adoption import apply_adoption_bundle
from aigp_console_api.auth import ConsolePrincipal, resolve_principal
from aigp_console_api.contracts import (
    DeploymentReviewProjection,
    EvidenceProjection,
    ReleaseCandidate,
    utc_now,
)
from aigp_console_api.main import create_app
from aigp_console_api.state import ConsoleState
from apps.console.api.tests.support.adoption import sample_adoption as adoption_factory


@pytest.fixture
def enterprise_wire(monkeypatch):
    monkeypatch.setenv("AIGP_CONSOLE_AUTH_MODE", "development")
    state = ConsoleState()
    apply_adoption_bundle(state, adoption_factory())
    system = state.systems["system:reference"]
    candidate = ReleaseCandidate(
        candidate_ref="candidate:enterprise",
        release_id="release:enterprise",
        system_ref=system.system_ref,
        system_digest=system.digest,
        control_profile_ref=system.control_profile_ref,
        control_profile_digest=system.control_profile_digest,
        source_revision="commit:enterprise",
        signature_ref="issuer:enterprise-signed",
        ci_profile_ref="ci:reference@1",
        state="certified",
        evidence_refs=(),
        created_at=utc_now(),
    )
    state.candidates[candidate.candidate_ref] = candidate
    state.deployment_reviews["review:enterprise"] = DeploymentReviewProjection(
        review_ref="review:enterprise",
        candidate_ref=candidate.candidate_ref,
        target_ref="target:reference",
        environment=system.environment,
        application_ref=system.application_ref,
        requested_by_ref="actor:enterprise",
        job_ref="job:enterprise-review",
        journey_ref="journey:enterprise-review",
        state="ready",
        created_at=utc_now(),
        updated_at=utc_now(),
        plan_digest="a" * 64,
    )
    identity = PrincipalIdentity(
        principal_type=PrincipalType.HUMAN,
        subject_key="actor:enterprise",
        identity_provider="local",
        security_domain_id="security-domain:reference",
    )
    holder = [ConsolePrincipal(identity, frozenset({"*"}), frozenset({"*"}))]
    app = create_app(state)
    app.dependency_overrides[resolve_principal] = lambda: holder[0]
    return TestClient(app, raise_server_exceptions=False), state, holder



@pytest.mark.parametrize(
    "field,value",
    [
        ("policy_profile_refs", []),
        ("identity_profile_ref", "identity:untrusted@1"),
        ("ci_profile_ref", None),
        ("deployment_profile_ref", None),
        ("mode", "log_only"),
    ],
)
def test_editing_control_json_cannot_weaken_universal_baseline(
    enterprise_wire, field, value
):
    client, state, _ = enterprise_wire
    profile = next(iter(state.profiles.values())).model_dump(mode="json")
    profile.update(profile_id="control:weakened", version=2)
    profile[field] = value
    before = dict(state.drafts)
    response = client.post("/v1/control/drafts", json=profile)
    assert response.status_code == 422
    assert state.drafts == before


def test_raw_build_manifest_cannot_select_a_weaker_profile(enterprise_wire):
    client, state, _ = enterprise_wire
    current = next(iter(state.profiles.values()))
    weakened = current.model_copy(
        update={"profile_id": "control:weakened", "policy_profile_refs": ()}
    )
    ref = "control:weakened@1"
    state.profiles[ref] = weakened
    system = state.systems["system:reference"]
    edited = system.model_dump(mode="json")
    edited.update(control_profile_ref=ref, control_profile_digest=weakened.digest)
    response = client.post("/v1/build/systems", json=edited)
    assert response.status_code == 422
    assert state.systems[system.system_ref] == system
    assert not state.jobs


def test_failed_reference_evidence_does_not_claim_a_verified_runtime(
    enterprise_wire,
):
    from aigp_console_api.enterprise import fleet

    _, state, _ = enterprise_wire
    review = state.deployment_reviews["review:enterprise"].model_copy(
        update={"state": "verified", "evidence_refs": ("evidence:failed-path",)}
    )
    state.deployment_reviews[review.review_ref] = review
    state.evidence["evidence:failed-path"] = EvidenceProjection(
        evidence_ref="evidence:failed-path",
        journey_ref=review.journey_ref,
        category="Post-deployment data path",
        outcome="failed",
        producer="reference-adoption-worker",
        observed_at=utc_now(),
        attributes={"reason": "Runtime probe failed"},
    )
    deployment = fleet(state)[0]
    assert deployment.runtime_status == "unknown"
    assert deployment.telemetry_status == "unknown"


def approve_release(state, candidate_ref):
    from aigp_console_api.qualification import ReleaseRecord, release_key

    digest = "sha256:" + "a" * 64
    state.release_records[release_key(candidate_ref)] = ReleaseRecord(
        release_ref=release_key(candidate_ref), candidate_ref=candidate_ref, application_ref="application:reference",
        control_scope_ref="application:reference", bundle_version=1, bundle_digest=digest, kit_digest=digest,
        conformance_report_digest=digest, signature_ref="issuer:enterprise-signed", stage="approved",
        evidence="approved", submitted_by_ref="actor:builder", updated_at=utc_now())


