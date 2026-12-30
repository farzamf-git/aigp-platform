"""Operational projections, proposal trust boundaries and delivery gate enforcement."""
from datetime import timedelta

import pytest
from fastapi import HTTPException
from fastapi.testclient import TestClient

from aigp.shared.identity import PrincipalIdentity, PrincipalType
from aigp_console_api import assistant, operations
from aigp_console_api.adoption import apply_adoption_bundle
from aigp_console_api.auth import ConsolePrincipal, resolve_principal
from aigp_console_api.contracts import (
    HealthProjection,
    ReviewProjection,
    ScopeRef,
    utc_now,
)
from aigp_console_api.enterprise import nominate
from aigp_console_api.main import create_app
from aigp_console_api.operations_contracts import (
    AssistantRequest,
    BuildSetupUpdate,
    ResourceInstance,
)
from aigp_console_api.services import BuildService
from aigp_console_api.state import ConsoleState
from apps.console.api.tests.support.adoption import sample_adoption as adoption_factory

HEADERS = {"X-AIGP-Subject": "actor:test", "X-AIGP-Actions": "*", "X-AIGP-Scopes": "*"}
APP = "application:reference"
ENV = "environment:reference"


@pytest.fixture
def configured(monkeypatch):
    monkeypatch.setenv("AIGP_CONSOLE_AUTH_MODE", "development")
    monkeypatch.setenv("AIGP_CONSOLE_SOURCE_REVISION", "commit:test")
    monkeypatch.delenv("AIGP_CONSOLE_ADOPTION_FACTORY", raising=False)
    monkeypatch.delenv("AIGP_CONSOLE_ASSISTANT_MODEL_ID", raising=False)
    state = ConsoleState()
    apply_adoption_bundle(state, adoption_factory())
    return state, TestClient(create_app(state))


def setup_payload(**changes):
    return {"expected_version": 0, "use_case": "Deterministic text digest", "owner_ref": "team:platform",
        "runtime_ref": "runtime:python@1", "sdk_ref": "sdk:aigp-python@0.2.1",
        "orchestration_ref": "orchestration:reference-digest@1", "identity_ref": "identity:worker@1",
        "budget_profile_ref": None, "required_gate_refs": ["ci:reference@1", "reference.contract"],
        "evaluation_profile_refs": ["evaluation:reference@1"], **changes}


def seed_review(state, **changes):
    review = ReviewProjection(review_ref="human:test", scope_ref=APP, state="pending", task_type="release-exception",
        created_at=utc_now(), expires_at=utc_now() + timedelta(minutes=5), payload_ref="payload:review", **changes)
    state.reviews[review.review_ref] = review
    return review


def test_dashboard_groups_canonical_owners_and_never_claims_bindings_running(configured):
    state, client = configured
    state.health["component:stale"] = HealthProjection(component_ref="component:stale", scope_ref=ENV, status="healthy",
        facets={}, observed_at=utc_now()-timedelta(minutes=10), expires_at=utc_now()-timedelta(minutes=1))
    result = client.get(f"/v1/operations/dashboard?application_ref={APP}&environment={ENV}", headers=HEADERS)
    assert result.status_code == 200
    payload = result.json()
    assert [group["group_id"] for group in payload["groups"]] == ["core", "shared", "governance", "control_plane", "execution", "delivery"]
    bindings = [instance for group in payload["groups"] for instance in group["instances"]]
    assert bindings and all(item["instance_kind"] == "configured-binding" and item["status"] == "configured" for item in bindings)
    assert payload["fleet"] == [] and payload["cost_status"] == "unavailable" and payload["model_status"] == "configured"
    assert payload["health"][0]["status"] == "unknown"
    assert payload["health"][0]["reason_codes"] == ["observation-expired"]
    assert all(item["cost"] is None and item["owner_ref"] is None for item in bindings)
    resource = client.get("/v1/operations/resources/" + bindings[0]["resource_ref"], headers=HEADERS).json()
    assert resource["trace_status"] == resource["log_status"] == "unavailable"


def test_operations_explicit_scope_and_resource_detail_do_not_leak_foreign_inventory(configured):
    state, client = configured
    state.scopes["application:foreign"] = ScopeRef(scope_type="application", safe_ref="application:foreign", display_name="Foreign",
        security_domain_ref="security-domain:local", environment=ENV)
    state.configured_resources["resource:foreign"] = ResourceInstance(resource_ref="resource:foreign", capability="gateway",
        group_id="control_plane", label="Private gateway", application_ref="application:foreign", environment=ENV,
        instance_kind="registered-resource", status="unknown", status_source="adopter-inventory")
    headers = {**HEADERS, "X-AIGP-Actions": "fleet:read", "X-AIGP-Scopes": f"{APP},{ENV}"}
    response = client.get(f"/v1/operations/dashboard?application_ref={APP}", headers=headers)
    assert "Private gateway" not in response.text
    assert client.get("/v1/operations/resources/resource:foreign", headers=headers).status_code == 404
    assert client.get("/v1/operations/dashboard?application_ref=application:foreign", headers=headers).status_code == 403
    assert client.get(f"/v1/operations/dashboard?application_ref={APP}", headers={**HEADERS, "X-AIGP-Actions": "build:edit"}).status_code == 403


def test_scope_pairs_cannot_be_union_escalated_in_resource_control_events(configured):
    state, client = configured
    from aigp_console_api.contracts import ControlEvent
    profile = next(iter(state.profiles.values()))
    state.control_events["event:secret"] = ControlEvent(event_ref="event:secret", scope_ref=APP, profile_ref=profile.ref,
        action="activate", actor_ref="actor:secret", authorization_decision_ref="auth:secret", observed_at=utc_now())
    principal = ConsolePrincipal(identity=PrincipalIdentity(principal_type=PrincipalType.HUMAN, subject_key="actor:split",
        identity_provider="local", security_domain_id="security-domain:local"),
        actions=frozenset({"fleet:read", "control:read"}), scope_refs=frozenset({APP, ENV, "application:foreign"}),
        action_scope_refs={"fleet:read": frozenset({APP, ENV}), "control:read": frozenset({"application:foreign"})})
    client.app.dependency_overrides[resolve_principal] = lambda: principal
    payload = client.get(f"/v1/operations/dashboard?application_ref={APP}").json()
    ref = next(row["resource_ref"] for group in payload["groups"] for row in group["instances"] if row["label"].startswith("identity:"))
    result = client.get("/v1/operations/resources/"+ref).json()
    assert result["control_events"] == []


class Dispatcher:
    def __init__(self):
        self.commands = []
    def dispatch(self, *, operation, detail):
        self.commands.append((operation, detail))
        return "provider:queued"


def test_hitl_requires_authority_and_decisions_are_not_offered(configured):
    state, client = configured
    review = seed_review(state)
    inventory = client.get(f"/v1/operations/hitl?application_ref={APP}", headers=HEADERS).json()
    assert inventory[0]["resolution_status"] == "unavailable" and not inventory[0]["can_decide"]
    request = {"expected_digest": inventory[0]["digest"], "decision":"approve", "reason":"Reviewed the request"}
    route = "/v1/operations/hitl/human:test/decisions"
    headers = {**HEADERS,"Idempotency-Key":"human:1"}
    assert client.post(route, json=request, headers={**headers,"X-AIGP-Actions":"fleet:read"}).status_code == 403
    refused = client.post(route, json=request, headers=headers)
    assert refused.status_code == 409 and refused.json()["detail"]["code"] == "HITL_DECISION_NOT_OFFERED"
    assert state.reviews[review.review_ref].state == "pending" and not state.worker_documents


def test_assistant_role_scope_output_and_fallback_are_enforced(configured, monkeypatch):
    state, client = configured
    base = {"section":"control","application_ref":APP,"message":"Set this up safely"}
    assert client.post("/v1/assistant/proposals",json=base,headers={**HEADERS,"X-AIGP-Actions":"fleet:read"}).status_code == 403
    assert client.post("/v1/assistant/proposals",json={**base,"application_ref":"application:foreign"},headers=HEADERS).status_code == 403
    assert client.post("/v1/assistant/proposals",json={**base,"context":{"grant":"*"}},headers=HEADERS).status_code == 422
    guided = client.post("/v1/assistant/proposals",json=base,headers=HEADERS).json()
    assert guided["source"] == "guided" and guided["applies_automatically"] is False
    monkeypatch.setenv("AIGP_CONSOLE_ASSISTANT_REGION","us-west-2")
    captured = []
    class Provider:
        def __init__(self,*_args,observation=None,state=None): pass
        def propose(self,**kwargs):
            captured.append(kwargs)
            return assistant.AssistantResponse(summary="MODEL CLAIM MUST NOT SURVIVE", recommendations=("x",),
                                                proposed_configuration={"scope_ref":"application:foreign"})
    monkeypatch.setattr(assistant,"BedrockAssistantProvider",Provider)
    result = client.post("/v1/assistant/proposals",json=base,headers=HEADERS).json()
    assert result["source"] == "guided" and result["summary"] != "MODEL CLAIM MUST NOT SURVIVE"
    assert result["proposed_configuration"] == {} and "invalid proposal" in result["limitation"]
    assert captured[0]["context"]["application_ref"] == APP
    read = client.post("/v1/assistant/proposals",json={**base,"section":"health"},headers=HEADERS).json()
    assert read["can_apply"] is False
    assert captured[-1]["context"]["observations"]["cost_status"] == "unavailable"


def test_assistant_does_not_allow_invented_choices_or_weakened_required_evaluations(configured):
    state, _ = configured
    context = assistant.assistant_context(state, AssistantRequest(section="build",application_ref=APP,message="configure"))
    for patch in ({"runtime_ref":"runtime:invented"},{"required_gate_refs":[]},{"evaluation_profile_refs":[]}):
        with pytest.raises(ValueError):
            assistant.safe_patch(assistant.AssistantResponse(summary="Proposal",recommendations=(),proposed_configuration=patch),context)


def test_registered_build_choices_cannot_bypass_setup_by_posting_ci_directly(configured):
    state, client = configured
    response = client.post("/v1/build/systems/system:reference/ci-runs", json={"source_provider_ref": "repository", "uat_passed": True},
                           headers={**HEADERS,"Idempotency-Key":"ci:bypass"})
    assert response.status_code == 409 and "Apply registered Build setup" in response.text
    assert not state.jobs and not state.candidates and not state.worker_documents


@pytest.mark.parametrize("field,replacement", [("runtime_refs",()),("gate_refs",())])
def test_ci_revalidates_choices_changed_after_setup(configured, field, replacement):
    state, _ = configured
    system = state.systems["system:reference"]
    operations.save_build_setup(state, system, BuildSetupUpdate.model_validate(setup_payload()), "actor:builder")
    state.configured_build_choices[APP] = state.configured_build_choices[APP].model_copy(update={field:replacement})
    with pytest.raises(HTTPException) as rejected:
        BuildService(state,dispatcher=Dispatcher()).submit_ci(system.system_ref, requested_by_ref="actor:builder",
            source_revision="commit:test",idempotency_key="ci:changed-choice")
    assert rejected.value.status_code == 422 and not state.jobs


def test_nomination_revalidates_retired_build_choices_and_inherited_budget(configured):
    from aigp_console_api.contracts import ReleaseCandidate
    from aigp_console_api.enterprise import assert_candidate_governance
    state, _ = configured
    system = state.systems["system:reference"]
    setup = operations.save_build_setup(state, system, BuildSetupUpdate.model_validate(setup_payload()), "actor:builder").setup
    candidate = ReleaseCandidate(candidate_ref="candidate:choices", release_id="release:choices", system_ref=system.system_ref,
        system_digest=system.digest, control_profile_ref=system.control_profile_ref, control_profile_digest=system.control_profile_digest,
        source_revision="commit:test", signature_ref="signature:fixture", ci_profile_ref="ci:reference@1", state="certified",
        evidence_refs=(), created_at=utc_now(), build_setup_digest=setup.digest)
    state.candidates[candidate.candidate_ref] = candidate
    assert_candidate_governance(state, candidate.candidate_ref)
    state.configured_build_choices[APP] = state.configured_build_choices[APP].model_copy(update={"runtime_refs": ()})
    with pytest.raises(HTTPException) as rejected:
        nominate(state, candidate.candidate_ref, "target:reference", "actor:builder", "nomination:retired-choice")
    assert rejected.value.status_code == 422 and not state.nominations


def test_hitl_future_projection_cannot_grant_a_decision(configured):
    state, client = configured
    review = seed_review(state)
    state.reviews[review.review_ref] = review.model_copy(update={"created_at":utc_now()+timedelta(minutes=1)})
    item = client.get(f"/v1/operations/hitl?application_ref={APP}", headers=HEADERS).json()[0]
    assert not item["can_decide"]
    result = client.post("/v1/operations/hitl/human:test/decisions",
        json={"expected_digest":item["digest"],"decision":"approve","reason":"Reviewed"},
        headers={**HEADERS,"Idempotency-Key":"human:future"})
    assert result.status_code == 409 and not state.worker_documents


def test_build_assistant_binds_selected_system_and_reports_edit_fences(configured):
    state, client = configured
    system = state.systems["system:reference"]
    second = system.model_copy(update={"system_ref": "system:second"})
    assert second.system_ref != system.system_ref
    state.systems[second.system_ref] = second
    request = {"section": "build", "application_ref": APP, "message": "Configure this system"}
    assert client.post("/v1/assistant/proposals", json=request, headers=HEADERS).status_code == 422
    assert client.post("/v1/assistant/proposals", json={**request, "system_ref": "system:foreign"}, headers=HEADERS).status_code == 404
    setup = operations.save_build_setup(state, system, BuildSetupUpdate.model_validate(setup_payload()), "actor:builder").setup
    proposal = client.post("/v1/assistant/proposals", json={**request, "system_ref": system.system_ref}, headers=HEADERS).json()
    assert proposal["system_ref"] == system.system_ref and proposal["system_digest"] == system.digest
    assert proposal["build_setup_digest"] == setup.digest
    assert proposal["governance_digest"] == operations.build_projection(state, system).inherited_controls.digest


@pytest.mark.parametrize("patch", [{"use_case": ""}, {"owner_ref": {}}, {"required_gate_refs": ["ci:reference@1", "ci:reference@1"]},
                                 {"budget_profile_ref": None}])
def test_build_assistant_rejects_invalid_editor_values_and_budget_weakening(configured, patch):
    state, _ = configured
    context = assistant.assistant_context(state, AssistantRequest(section="build", application_ref=APP, message="configure"))
    context["inherited_controls"]["finops_profile_ref"] = "budget:enterprise@1"
    context["choices"]["budget_profile_refs"] = ["budget:enterprise@1"]
    with pytest.raises(ValueError):
        assistant.safe_patch(assistant.AssistantResponse(summary="Proposal", recommendations=(), proposed_configuration=patch), context)


def test_operational_observations_require_aware_timestamps_and_do_not_show_future_data(configured):
    from pydantic import ValidationError

    from aigp_console_api.operations_contracts import CostObservation
    state, client = configured
    stamp = utc_now()
    cost = dict(amount=12, currency="USD", window_start=stamp-timedelta(days=1), window_end=stamp,
                source="billing:fixture", observed_at=stamp, expires_at=stamp+timedelta(minutes=10))
    with pytest.raises(ValidationError):
        CostObservation.model_validate({**cost, "expires_at": stamp.replace(tzinfo=None)})
    resource = ResourceInstance(resource_ref="resource:future", capability="gateway", group_id="control_plane",
        label="Future gateway", application_ref=APP, instance_kind="registered-resource", status="healthy",
        status_source="adopter-inventory", observed_at=stamp+timedelta(minutes=5),
        cost=CostObservation.model_validate({**cost, "observed_at":stamp+timedelta(minutes=5)}))
    state.configured_resources[resource.resource_ref] = resource
    projection = client.get(f"/v1/operations/dashboard?application_ref={APP}", headers=HEADERS).json()
    item = next(row for group in projection["groups"] for row in group["instances"] if row["resource_ref"] == resource.resource_ref)
    assert item["status"] == "unknown" and item["status_source"] == "future-adopter-observation"
    assert item["cost"] is None and projection["cost_status"] == "unavailable"


@pytest.mark.parametrize("observed_at,expires_at", [("old", None), (None, "future")])
def test_live_resource_status_without_both_freshness_fences_is_unknown(configured, observed_at, expires_at):
    state, client = configured
    stamp = utc_now()
    resource = ResourceInstance(resource_ref="resource:no-fence", capability="gateway", group_id="control_plane",
        label="No freshness fence", application_ref=APP, instance_kind="registered-resource", status="running",
        status_source="adopter-inventory", observed_at=stamp-timedelta(days=1) if observed_at else None,
        expires_at=stamp+timedelta(minutes=5) if expires_at else None)
    state.configured_resources[resource.resource_ref] = resource
    result = client.get("/v1/operations/resources/"+resource.resource_ref, headers=HEADERS).json()
    assert result["instance"]["status"] == "unknown"
    assert result["instance"]["status_source"] == "adopter-observation-missing-freshness"


def test_future_health_is_not_a_live_healthy_dashboard_signal(configured):
    state, client = configured
    stamp = utc_now()
    state.health["component:future"] = HealthProjection(component_ref="component:future", scope_ref=ENV, status="healthy",
        facets={}, observed_at=stamp+timedelta(minutes=5), expires_at=stamp+timedelta(minutes=10))
    result = client.get(f"/v1/operations/dashboard?application_ref={APP}", headers=HEADERS).json()
    assert result["health"][0]["status"] == "unknown"
    assert result["health"][0]["reason_codes"] == ["observation-future"]


def test_control_helper_separates_enterprise_baseline_and_application_edits(configured):
    state, client = configured
    request = {"section": "control", "application_ref": APP, "message": "Change my baseline", "control_mode": "enterprise"}
    denied = client.post("/v1/assistant/proposals", json=request,
        headers={**HEADERS, "X-AIGP-Actions": "control:read,control:draft"})
    assert denied.status_code == 403
    response = client.post("/v1/assistant/proposals", json=request,
        headers={**HEADERS, "X-AIGP-Actions": "governance:read,governance:manage"}).json()
    assert response["control_mode"] == "enterprise" and response["can_apply"]
    assert response["required_action"] == "governance:manage"
    assert response["governance_digest"] == operations.build_projection(state, state.systems["system:reference"]).inherited_controls.digest
    patch = assistant.AssistantResponse(summary="Change identity", recommendations=(), proposed_configuration={"identity_profile_ref": "identity:new@1"})
    enterprise_context = assistant.assistant_context(state, AssistantRequest.model_validate(request))
    assert assistant.safe_patch(patch, enterprise_context) == patch.proposed_configuration
    application_context = assistant.assistant_context(state, AssistantRequest.model_validate({**request, "control_mode": "application"}))
    with pytest.raises(ValueError, match="inherited"):
        assistant.safe_patch(patch, application_context)


def test_operations_selects_authority_per_application_without_union_escalation(configured):
    state, client = configured
    foreign_app, foreign_env = "application:second", "environment:second"
    state.scopes[foreign_app] = ScopeRef(scope_type="application", safe_ref=foreign_app, display_name="Second",
        security_domain_ref="security-domain:local", environment=foreign_env)
    state.scopes[foreign_env] = ScopeRef(scope_type="environment", safe_ref=foreign_env, display_name="Second environment",
        security_domain_ref="security-domain:local", environment=foreign_env)
    state.configured_resources["resource:second"] = ResourceInstance(resource_ref="resource:second", capability="gateway",
        group_id="control_plane", label="Second gateway", application_ref=foreign_app, environment=foreign_env,
        instance_kind="registered-resource", status="configured", status_source="adopter-inventory")
    principal = ConsolePrincipal(identity=PrincipalIdentity(principal_type=PrincipalType.HUMAN, subject_key="actor:mixed",
        identity_provider="local", security_domain_id="security-domain:local"),
        actions=frozenset({"fleet:read", "execute:read"}), scope_refs=frozenset({APP, ENV, foreign_app, foreign_env}),
        action_scope_refs={"fleet:read": frozenset({APP, ENV}), "execute:read": frozenset({foreign_app, foreign_env})})
    client.app.dependency_overrides[resolve_principal] = lambda: principal
    result = client.get("/v1/operations/dashboard", params={"application_ref": foreign_app, "environment":foreign_env})
    assert result.status_code == 200 and "Second gateway" in result.text
    assert client.get("/v1/operations/resources/resource:second").status_code == 200
    assert client.get("/v1/operations/dashboard", params={"application_ref":foreign_app, "environment":ENV}).status_code == 403
    proposal = client.post("/v1/assistant/proposals", json={"section":"dashboard", "application_ref":foreign_app,
        "environment":foreign_env, "message":"Review this fleet"})
    assert proposal.status_code == 200


@pytest.mark.parametrize("defect", ["foreign-resource","foreign-row","oversize","future-log","unredacted-log",None])
def test_telemetry_port_fences_each_record_and_redacts_credentials(configured, monkeypatch, defect):
    state, client = configured
    dashboard = client.get(f"/v1/operations/dashboard?application_ref={APP}",headers=HEADERS).json()
    ref = next(row["resource_ref"] for group in dashboard["groups"] for row in group["instances"])
    monkeypatch.setenv("AIGP_CONSOLE_TELEMETRY_FACTORY","fixture:telemetry")
    captured = []
    class Provider:
        def query(self,**kwargs):
            captured.append(kwargs)
            span = {"trace_ref":"trace:test","span_ref":"span:test","resource_ref":ref,"application_ref":APP,"environment":None,
                "operation":"test invocation", "started_at":utc_now().isoformat(),"status":"ok","source":"provider:fixture"}
            log = {"log_ref":"log:test","resource_ref":ref,"application_ref":APP,"environment":None,
                "observed_at":utc_now().isoformat(),"severity":"info","message":"authorization=token secret=test Bearer example.token.value",
                "source":"provider:fixture","redacted":True}
            if defect == "future-log":
                log["observed_at"] = (utc_now()+timedelta(minutes=1)).isoformat()
            if defect == "unredacted-log":
                log["redacted"] = False
            return {"resource_ref":"resource:foreign" if defect == "foreign-resource" else ref,"application_ref":APP,"environment":None,
                "source":"provider:fixture","observed_at":utc_now().isoformat(), "reason":"Fixture adapter evidence", "trace_status":"available",
                "log_status":"available", "spans":[{**span,"application_ref":"application:foreign"}] if defect=="foreign-row" else [span],
                "logs":[log]*101 if defect=="oversize" else [log]}
    monkeypatch.setattr(operations,"load_extension",lambda _:Provider())
    result = client.get("/v1/operations/resources/"+ref,headers=HEADERS).json()
    assert captured[0] == {"resource_ref":ref,"application_ref":APP,"environment":None,"limit":100}
    if defect:
        assert result["spans"] == result["logs"] == [] and result["trace_status"] == "unavailable"
        assert "invalid scope" in result["telemetry_reason"]
    else:
        assert result["trace_status"] == result["log_status"] == "available"
        assert len(result["spans"]) == len(result["logs"]) == 1
        assert "secret=test" not in result["logs"][0]["message"] and "example.token.value" not in result["logs"][0]["message"]
    # Fleet visibility alone cannot query native logs or traces.
    before = len(captured)
    response = client.get("/v1/operations/resources/"+ref,headers={**HEADERS,"X-AIGP-Actions":"fleet:read"}).json()
    assert response["spans"] == response["logs"] == [] and len(captured)==before


def test_mandatory_evaluations_come_from_control_not_the_builders_system(configured):
    state, _ = configured
    system = next(item for item in state.systems.values() if item.system_ref == "system:reference")
    assert operations.build_projection(state, system).mandatory_evaluation_profile_refs == ("evaluation:reference@1",)
    # A Builder who widens its own system's set does not widen Control's mandatory set.
    widened = system.model_copy(update={"evaluation_profile_refs": ("evaluation:reference@1", "evaluation:builder@1")})
    assert operations.build_projection(state, widened).mandatory_evaluation_profile_refs == ("evaluation:reference@1",)
    # Control off (empty set, the demo default) leaves nothing mandatory.
    baseline = operations.enterprise.governance(state, APP)
    state.governance[APP] = baseline.model_copy(update={"controls": baseline.controls.model_copy(
        update={"evaluation_profile_refs": ()})})
    assert operations.build_projection(state, system).mandatory_evaluation_profile_refs == ()
