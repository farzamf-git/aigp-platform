"""Inventory-backed transport coverage, independent of live provider effects."""

from __future__ import annotations

import copy
import json
import os
from datetime import timedelta
from pathlib import Path
from urllib.parse import urlsplit

import pytest
from fastapi.routing import APIRoute
from fastapi.testclient import TestClient

from aigp_console_api import aigp_agents
from aigp_console_api.adoption import apply_adoption_bundle
from aigp_console_api.contracts import EvidenceProjection, WorkerDocument, utc_now
from aigp_console_api.enterprise_contracts import EnterpriseControls
from aigp_console_api.main import create_app
from aigp_console_api.openapi import render_openapi
from aigp_console_api.state import ConsoleState
from aigp_console_api.wire_contract import (
    INVENTORY,
    TYPES,
    inventory,
    render_inventory,
    render_types,
)
from aigp_console_api.work import ConsoleWorker
from apps.console.api.tests.support.adoption import sample_adoption as adoption_factory

HEADERS = {"X-AIGP-Actions": "*", "X-AIGP-Scopes": "*", "X-AIGP-Subject": "actor:audit"}


RECORDS = {"fixture.RuntimeTarget": {"record_id": "record000001", "name": "fixture.RuntimeTarget", "record_version": "1"}}
TEST_RECORDS = {"fixture.RuntimeTarget": {**RECORDS["fixture.RuntimeTarget"], "record_id": "record000002"}}


class NativeRegistry:
    """Fake Agent Registry that checks the journey's record IDs."""
    def approve(self, record, stage, records, *, approver):
        """Check the records for the stage."""
        assert {name: ref.model_dump() for name, ref in records.items()} == {"dev": RECORDS, "test": TEST_RECORDS}[stage]

    def deprecate(self, records, *, reason):
        """Fail: the journey never deprecates."""
        raise AssertionError("not reached in the journey")

    def decide(self, stage, kit_digest, records, *, status, reason):
        """Check the dev records."""
        assert (stage, {name: ref.model_dump() for name, ref in records.items()}) == ("dev", RECORDS)


def test_generated_contracts_and_field_inventory_are_current():
    document = json.loads(render_openapi())
    assert TYPES.read_text() == render_types(document)
    assert INVENTORY.read_text() == render_inventory(document)
    assert json.loads(INVENTORY.read_text()) == inventory(document)
    for path, operations in document["paths"].items():
        for operation in operations.values():
            for code, response in operation["responses"].items():
                if code.startswith("2"):
                    content = response["content"]
                    for media_type, representation in content.items():
                        schema = representation.get("schema", {})
                        if media_type == "application/octet-stream" or schema.get("format") == "binary":
                            assert schema.get("type") == "string" and schema.get("format") == "binary", (path, code)
                        elif media_type == "text/event-stream":
                            assert schema.get("type") == "string", (path, code, media_type)
                        else:
                            assert media_type == "application/json" and schema, (path, code, media_type)


def test_every_declared_endpoint_through_its_transport_and_state_journey(monkeypatch):
    """A real HTTP boundary with fixture worker/issuer ports; no cloud side effects."""
    import aigp_console_api.main as module

    monkeypatch.setenv("AIGP_CONSOLE_AUTH_MODE", "development")
    monkeypatch.setenv("AIGP_CONSOLE_APPROVAL_ISSUER", "fixture:issuer")
    state = ConsoleState()
    apply_adoption_bundle(state, adoption_factory())
    commands = []

    class Dispatcher:
        def dispatch(self, *, operation, detail):
            commands.append((operation, detail))
            return "provider:ack"

    class Issuer:
        def issue(self, document):
            return "issuer:fixture", "proof:fixture"

    class Adapter:
        def certify(self, state, job, detail):
            from aigp_console_api.contracts import ReleaseCandidate

            selected_evidence = []
            for field, refs in (("gate_ref", detail.get("build_setup", {}).get("required_gate_refs", [])),
                                ("evaluation_profile_ref", detail.get("build_setup", {}).get("evaluation_profile_refs", []))):
                for ref in refs:
                    evidence_ref = "evidence:fixture-selected:" + str(len(selected_evidence))
                    state.evidence[evidence_ref] = EvidenceProjection(evidence_ref=evidence_ref, journey_ref=job.journey_ref,
                        category="Fixture selected-check evidence", outcome="passed", producer="fixture-worker",
                        observed_at=utc_now(), attributes={field:ref,"build_setup_digest":detail["build_setup_digest"]})
                    selected_evidence.append(evidence_ref)
            return ReleaseCandidate(
                candidate_ref="candidate:fixture",
                release_id="release:fixture",
                system_ref=detail["system_ref"],
                system_digest=detail["system_digest"],
                control_profile_ref=detail["control_profile_ref"],
                control_profile_digest=detail["control_profile_digest"],
                source_revision=detail["source_revision"],
                ci_profile_ref=detail["ci_profile_ref"],
                signature_ref="issuer:fixture",
                state="certified",
                created_at=utc_now(),
                evidence_refs=tuple(selected_evidence),
                build_setup_digest=detail.get("build_setup_digest"),
                artifact_ref="fixture:artifact",
                artifact_digest="d" * 64,
            )

    monkeypatch.setattr(module, "dispatcher_from_environment", lambda: Dispatcher())
    monkeypatch.setattr("aigp_console_api.observability_routes.dispatcher_from_environment", lambda: Dispatcher())
    monkeypatch.setenv("AWS_REGION", "us-west-2")
    monkeypatch.delenv("AIGP_OBSERVER_DASHBOARDS", raising=False)
    monkeypatch.setattr(module, "load_extension", lambda _: Issuer())
    monkeypatch.setattr("aigp_console_api.qualification.registry_from_environment", lambda: NativeRegistry())
    app = create_app(state)
    client = TestClient(app)
    worker = ConsoleWorker(state, Adapter())
    requests = []
    touched = set()

    def call(method, path, body=None, status=200, key=None, subject=None):
        headers = {**HEADERS, **({"Idempotency-Key": key} if key else {}), **({"X-AIGP-Subject": subject} if subject else {})}
        response = client.request(method, path, json=body, headers=headers)
        assert response.status_code == status, (path, response.text)
        pathname = urlsplit(path).path
        # FastAPI keeps included routers (`*_routes.py` modules) as one entry each.
        routes = [route for item in app.routes
                  for route in getattr(getattr(item, "original_router", None), "routes", [item])]
        route = next(
            route
            for route in routes
            if isinstance(route, APIRoute)
            and method in route.methods
            and route.path_regex.fullmatch(pathname)
        )
        touched.add((method, route.path_format))
        media_type = response.headers.get("content-type", "").split(";", 1)[0]
        payload = (response.content.hex() if media_type == "application/octet-stream"
                   else response.text if media_type == "text/event-stream" else response.json())
        requests.append(
            {
                "method": method,
                "route": route.path_format,
                "path": path,
                "request": body,
                "status": status,
                "response": payload,
            }
        )
        return payload

    call("GET", "/healthz")
    call("GET", "/v1/session")
    call("GET", "/v1/scopes")
    governance = call("GET", "/v1/enterprise/governance?application_ref=application:reference")
    call("PUT", "/v1/enterprise/governance", {
        "application_ref": governance["application_ref"],
        "expected_version": governance["version"], "controls": governance["controls"],
    })
    state.worker_documents["published-release"] = WorkerDocument(
        document_ref="published-release",
        attributes={
            "version": "0.2.1",
            "distributions": ["aigp-runtime"],
            "source_revision": "commit:fixture",
            "registry": "fixture:registry",
            "signature_ref": "issuer:fixture",
            "evidence_refs": ["evidence:release"],
        },
    )
    call("GET", "/v1/releases")
    profile = state.profiles["control:reference@1"].model_dump(mode="json")
    profile["version"] = 2
    draft = call("POST", "/v1/control/drafts", profile, 201)
    ref = draft["draft_ref"]
    draft = call(
        "PATCH", f"/v1/control/drafts/{ref}", {"manifest": profile, "expected_revision": 1}
    )
    call("PATCH", f"/v1/control/drafts/{ref}", {"manifest": profile, "expected_revision": 1}, 409)
    call(
        "POST", f"/v1/control/drafts/{ref}/activate", {"expected_digest": "sha256:" + "0" * 64}, 409
    )
    active = call(
        "POST", f"/v1/control/drafts/{ref}/activate", {"expected_digest": draft["effective_digest"]}
    )
    call("GET", "/v1/control/profiles")
    call("GET", f"/v1/control/profiles/{active['profile_ref']}")
    call("GET", "/v1/control/events?scope_ref=application:reference")
    # Local development state publishes no signed bundle (CTL-1); hosted state always does.
    call("GET", "/v1/control/bundles/head?scope_ref=application:reference", None, 404)
    # CTL-4: without a publisher a catalog is never activated or published.
    call("POST", f"/v1/control/drafts/{ref}/catalog", {"expected_digest": draft["effective_digest"], "catalog": {
        "bundle_ref": "placeholder@1", "bundle_digest": "sha256:" + "0" * 64, "level": "hub",
        "allowed_regions": ["us-west-2"], "ci_cd": {
            "ci_required_gates": ["tests"], "cd_stages": ["dev", "prod"], "flow_steps": ["preflight", "apply"],
            "promotion_approval_required": True, "rollback_rule_ref": "rollback:v1",
            "retirement_rule_ref": "retire:v1"}}}, 409)
    # Local development state has no Gateway policy engine (CTL-5): reads 404.
    call("GET", "/v1/control/policies/owners", None, 200)  # the recorded sets only: none yet
    # Local development state has no spoke group directory (CTL-2): a spoke needs none (owner 2026-12-09).
    call("POST", "/v1/spokes", {"spoke_id": "demo", "display_name": "Demo",
                                "hub_scope_ref": "application:reference", "owner_ref": "user:owner"}, 201)
    call("GET", "/v1/spokes/demo", None, 200)
    call("GET", "/v1/spokes", None, 200)
    call(
        "POST",
        "/v1/control/profiles/control:reference@1/rollback",
        {"scope_ref": "application:reference"},
    )
    call(
        "POST", f"/v1/control/drafts/{ref}/activate", {"expected_digest": draft["effective_digest"]}
    )
    system = state.systems["system:reference"].model_copy(update={
        "control_profile_ref": active["profile_ref"], "control_profile_digest": active["digest"]}).model_dump(mode="json")
    system["version"] += 1
    system["agents"][0]["memory_profile_ref"] = "memory:fixture"
    system["agents"][0]["capability_refs"] = ["capability:fixture"]
    system["edges"][0]["context_fields"] = ["context:fixture"]
    call("POST", "/v1/build/systems", system, 201)
    assert state.systems["system:reference"].model_dump(mode="json") == system
    call("GET", "/v1/build/systems")
    from aigp_console_api import operations
    from aigp_console_api.operations_contracts import BuildSetupUpdate
    operations.save_build_setup(state, state.systems["system:reference"], BuildSetupUpdate.model_validate({
        "expected_version": 0, "use_case": "Fixture deterministic digest",
        "owner_ref": "owner:fixture", "runtime_ref": "runtime:python@1", "sdk_ref": "sdk:aigp-python@0.2.1",
        "orchestration_ref": "orchestration:reference-digest@1", "identity_ref": "identity:worker@1", "budget_profile_ref": None,
        "required_gate_refs": ["ci:reference@1", "reference.contract"], "evaluation_profile_refs": ["evaluation:reference@1"]}),
        "actor:audit")
    ci = call(
        "POST",
        "/v1/build/systems/system:reference/ci-runs",
        {"source_provider_ref": "repository", "uat_passed": True},
        key="ci:wire",
    )
    worker.handle(*commands[-1])
    call(
        "POST",
        "/v1/build/systems/system:reference/ci-runs",
        {"source_provider_ref": "repository", "uat_passed": True},
        key="ci:wire",
    )
    call("GET", "/v1/build/candidates")
    call("GET", "/v1/build/candidates/candidate:fixture")
    # BLD-4: local state has no bundle catalog, so the deterministic review is unknown and never passes.
    review = call("POST", "/v1/build/reviews", {"candidate_ref": "candidate:fixture", "hub_scope_ref": "application:reference"})
    assert review["passed"] is False and review["proposal"] is None
    # DR40: a registry error reaches the caller as 503 (no model or registry locally, so the run is stubbed).
    def unavailable(*_, **__):
        raise aigp_agents.RegistrySearchUnavailable("AccessDeniedException")
    monkeypatch.setattr(aigp_agents, "run", unavailable)
    call("POST", "/v1/registry/search", {"persona": "build", "scope_ref": "application:reference",
                                     "question": "which tools read invoices?"}, 503)
    call("GET", "/v1/value-owners")  # T9.10 (#739) added the route without its wire journey
    call("GET", "/v1/execute/cost-estimate?scope_ref=hub")  # the daily cost view: the AIGP platform line
    call("GET", "/v1/execute/activity-daily?scope_ref=use-case:fixture")  # no rollup record locally: every day Unknown
    assert call("GET", "/v1/execute/delivery-daily?scope_ref=use-case:fixture")["days"][0]["submitted"] == 0
    # T7.10: the five other helper agents answer through their plane's route (the run is stubbed locally).
    monkeypatch.setattr(aigp_agents, "run", lambda agent_id, *, persona, **_: aigp_agents.Proposal(
        agent_id=agent_id, persona=persona, status="proposed", summary="advice"))
    for path, persona in (("/v1/control/drafts/contradiction-check", "control"), ("/v1/control/policy-drafting", "control"),
                          ("/v1/control/releases/evidence-review", "control"),
                          ("/v1/control/releases/deployment-plan", "execute"), ("/v1/observer/triage", "health")):
        assert call("POST", path, {"persona": persona, "scope_ref": "application:reference", "question": "q"})[
            "summary"] == "advice"
    # 2.G live reads: no AWS here, so each read returns its typed unavailable form (CI/CD has no hub head: 503).
    # no cost row in the state: Unknown, never 0
    assert call("GET", "/v1/execute/cost?use_case_ref=application:reference")["items"][0]["status"] == "unavailable"
    assert call("GET", "/v1/execute/gateway-targets")["status"] == "unavailable"
    assert call("GET", "/v1/execute/rollbacks") == []
    assert call("GET", "/v1/execute/rate-usage?use_case_ref=application:reference")["status"] == "unavailable"
    from aigp_console_api.control_bundles import ControlBundleHead
    state.control_bundle_heads["application:reference"] = ControlBundleHead.model_construct(
        scope_ref="application:reference", version=1, bundle_digest="sha256:" + "b" * 64, published_at=utc_now())
    release = call("POST", "/v1/control/releases", {
        "candidate_ref": "candidate:fixture", "kit_digest": "sha256:" + "c" * 64,
        "conformance_report_digest": "sha256:" + "d" * 64, "control_scope_ref": "application:reference",
        "stage": "dev", "registry_record_ids": RECORDS}, 201)
    release_ref = release["release_ref"]
    call("GET", "/v1/control/releases?scope_ref=application:reference")
    call("POST", f"/v1/control/releases/{release_ref}/evidence/approve", {"expected_version": 0}, 403)
    monkeypatch.setitem(HEADERS, "X-AIGP-Subject", "actor:controller")
    call("POST", f"/v1/control/releases/{release_ref}/approve", {"expected_version": 0}, 409)
    call("POST", f"/v1/control/releases/{release_ref}/evidence/approve", {"expected_version": 0})
    approved = call("POST", f"/v1/control/releases/{release_ref}/approve", {"expected_version": 1})
    assert approved["stage"] == "approved" and approved["registry_records"] == {"dev": RECORDS}
    promoted = call("POST", f"/v1/control/releases/{release_ref}/stages/test/approve",
                    {"expected_version": 2, "registry_record_ids": TEST_RECORDS})
    assert promoted["registry_records"] == {"dev": RECORDS, "test": TEST_RECORDS}
    call("POST", f"/v1/control/releases/{release_ref}/reject", {"expected_version": 3, "reason": "Late"}, 409)
    decision = {"control_scope_ref": "application:reference", "stage": "dev", "kit_digest": "sha256:" + "c" * 64,
                "registry_record_ids": RECORDS, "reason": "demo registry flow"}
    assert call("POST", "/v1/control/registry/records/approve", decision)["status"] == "APPROVED"
    monkeypatch.setitem(HEADERS, "X-AIGP-Subject", "actor:audit")
    job = state.jobs[ci["job"]["job_ref"]]
    call("GET", "/v1/execute/fleet")
    call("GET", "/v1/releases/agents")
    state.evidence["evidence:wire"] = EvidenceProjection(
        evidence_ref="evidence:wire",
        journey_ref=job.journey_ref,
        category="Transport fixture",
        outcome="passed",
        producer="fixture",
        observed_at=utc_now(),
        attributes={
            "unicode": "中文 🧪",
            "literal": "<script>unsafe()</script>",
            "nullable": None,
            "nested": {"flag": False, "zero": 0, "empty": [], "message": "line1\nline2"},
        },
    )
    call("GET", "/v1/jobs")
    call("GET", f"/v1/jobs/{job.job_ref}")
    call("GET", f"/v1/jobs/{job.job_ref}/events?after_sequence=1")
    call("GET", f"/v1/jobs/{job.job_ref}/stream")
    call("GET", f"/v1/execute/evidence?journey_ref={job.journey_ref}")
    call("GET", "/v1/value-owners")  # T9.10 owner badges (#739)
    call("POST", "/v1/execute/pause", {"routing_scope": "application:reference", "kind": "pause",
                                       "expires_at": (utc_now() + timedelta(minutes=5)).isoformat()}, key="pause:wire")
    call("GET", "/v1/execute/pause?routing_scope=application:reference")
    call("POST", "/v1/execute/restore", {"routing_scope": "application:reference", "target_ref": "*",
                                         "expected_version": 1}, key="restore:wire")
    dashboard = call("GET", "/v1/operations/dashboard?application_ref=application:reference&environment=environment:reference")
    insights = call("GET", "/v1/operations/insights?application_ref=application:reference&environment=environment:reference")
    assert insights["schema_version"] == "aigp.enterprise-insights.v1"
    assert sum(insights["assets"]["type_counts"].values()) == len(insights["assets"]["items"])
    assert insights["finops"]["aggregation"] == "separate-accounting-categories"
    assert all(item["amount"] is None for item in insights["finops"]["categories"])
    resource_ref = next(row["resource_ref"] for group in dashboard["groups"] for row in group["instances"])
    call("GET", f"/v1/operations/resources/{resource_ref}")
    from aigp_console_api.contracts import ReviewProjection
    state.reviews["human:wire"] = ReviewProjection(review_ref="human:wire", scope_ref="application:reference",
        state="pending", task_type="fixture-review", created_at=utc_now(), expires_at=utc_now() + timedelta(minutes=5))
    human = call("GET", "/v1/operations/hitl?application_ref=application:reference")[0]
    call("POST", "/v1/operations/hitl/human:wire/decisions", {
        "expected_digest": human["digest"], "decision": "approve", "reason": "Transport fixture"}, 409, "hitl:wire")
    assert call("GET", "/v1/observer/platform?lob=retail")["rows"] == []
    call("GET", "/v1/observer/trace-link?trace=1-5759e988-bd862e3fe1be46a994272793")
    call("GET", "/v1/observer/session-link?runtime=probe_runtime-GzX75cGpQH&session_id=wire-1")
    call("GET", "/v1/observe/platform/logs", status=503)  # local state configures no Logs Insights reader
    finding = call("POST", "/v1/observer/findings", {"application_ref": "application:reference", "severity": "info",
        "summary": "Transport fixture"}, 201, "finding:wire")
    assert call("GET", "/v1/observer/findings") == [finding]
    call("GET", "/v1/observe/conversations/session-1", None, 503)  # no AIGP_OBSERVER_CONVERSATION_LOG_PREFIXES
    views = call("GET", "/v1/execute/telemetry-views")
    call("POST", "/v1/execute/telemetry-views", {"expected_digest": views["digest"]}, 503)
    call("POST", "/v1/assistant/proposals", {"section":"build", "application_ref":"application:reference", "message":"Review this setup"})
    call("POST", f"/v1/control/releases/{release_ref}/stage",
         {"expected_version": 3, "stage": "deployed", "reason": "Verified in environment:reference"})
    # CON-3: local state has no Cognito or Parameter Store (503); the G6a guard refuses groups outside console-*/spoke-* first.
    call("GET", "/v1/admin/users", None, 503)
    call("POST", "/v1/admin/users", {"email": "new@example.com", "group": "admins"}, 403)
    call("POST", "/v1/admin/users", {"email": "new@example.com", "group": "console-builder"}, 503)
    call("PUT", "/v1/admin/users/new@example.com/groups", {"add": ["admins"]}, 403)
    call("PUT", "/v1/admin/users/new@example.com/groups", {"add": ["spoke-payments"]}, 503)
    call("PUT", "/v1/admin/users/new@example.com/enabled", {"enabled": False, "reason": "left"}, 503)
    call("GET", "/v1/admin/identity-providers")
    call("GET", "/v1/admin/settings", None, 503)
    call("PUT", "/v1/admin/settings", {"expected_version": 0, "settings": {
        "retention": {"archive_unused_after_days": 30, "keep_evidence_days": 365},
        "branding": {"console_title": "AIGP", "accent_colour": "#0972d3"}}}, 503)
    # T8.5 use-case registry: prepare a draft; a version that was never prepared cannot be approved.
    call("POST", "/v1/admin/use-cases", {"use_case": {
        "id": "sample2", "use_case_ref": "use-case:sample2", "application_ref": "application:sample2",
        "display_name": "Sample 2", "try_agent_target": "kit:dev/RuntimeTarget.Name", "generator": "aigp-sample2-kit-v1",
        "spoke_ref": "spoke:demo",  # the spoke created above
        "kit": {"repository": "https://github.com/example-org/sample2-agent.git", "commit": "1" * 40, "path": "kit"}},
        "environments": ["demo"], "grants": {"application": ["console-builder"], "environment": ["console-operator"]},
        "reason": "onboard sample2"}, 201)
    assert [item["use_case"]["id"] for item in call("GET", "/v1/admin/use-cases")] == ["sample2"]
    call("POST", "/v1/admin/use-cases/sample2/versions/9/approve", None, 404)
    call("POST", "/v1/admin/use-cases/missing/delete", {"reason": "wire"}, 503)  # no demo use case configured
    # Owner decision 12 Dec: without AIGP_CONSOLE_DEMO_USE_CASE deletion is off (fail closed).
    call("POST", "/v1/admin/use-cases/missing/delete", {"reason": "dropped"}, 503)
    # Roadmap 2.E: without the hub scope and the signing key nothing is saved or read (fail closed).
    call("POST", "/v1/control/control-sets", {"level": "hub", "scope_ref": "hub", "expected_version": 0,
                                              "controls": {"rpm": 1}, "reason": "wire"}, 503)
    call("GET", "/v1/control/control-sets?scope_ref=hub", None, 503)
    call("GET", "/v1/control/layers?scope_ref=use-case:missing", None, 404)
    # Roadmap 3.L: the approved release is Allowed to deploy; a use case without one is not checked; a roll back from
    # a version that is not the newest is refused before anything is paused.
    assert all(item["state"] == "allowed-to-deploy" for item in call("GET", "/v1/execute/onboarding"))
    call("POST", "/v1/execute/onboarding/use-case:missing/check-live", None, 404)
    call("POST", "/v1/execute/rollback", {"use_case_ref": "application:reference", "from_version": 9,
                                          "to_version": 8, "reason": "wire"}, 409, key="rollback-wire")
    # Roadmap 3.I: nothing is paused automatically here, and a use case that does not exist has nothing to resume.
    assert call("GET", "/v1/execute/automatic-pauses") == []
    call("POST", "/v1/execute/automatic-pauses/use-case:missing/resume", None, 404)
    # Lane C1 declared the native routes; P5 built Control and Build (unknown use case: 404; unconfigured Gateway: an
    # unavailable read).
    digest = "sha256:" + "a" * 64
    check = {"use_case_ref": "use-case:x", "settings_artifact_digest": digest}
    needs = {"tools": ["t___a"], "max_tokens": 10, "rpm": 1, "tpm": 1, "target_ref": "target:t"}
    for method, path, body, status in (
        ("GET", "/v1/control/native/settings?use_case_ref=use-case:x", None, 200),
        ("POST", "/v1/control/native/settings-changes",
         {"use_case_ref": "use-case:x", "digest": digest, "gateway_target": {"name": "t", "target_ref": "target:t"}},
         422),
        ("GET", "/v1/control/native/settings-changes?use_case_ref=use-case:x", None, 200),
        ("POST", "/v1/build/native/preview", {"use_case_ref": "use-case:x", "needs": needs}, 404),
        ("POST", "/v1/build/native/review-notes", {"use_case_ref": "use-case:x", "needs": needs}, 404),
        ("GET", f"/v1/control/native/evidence/use-case:x?digest={digest}", None, 404),
        ("POST", "/v1/build/native/candidates", {"settings_artifact": {
            "use_case_ref": "hub", "digest": digest}}, 422),
        ("GET", "/v1/control/native/candidates?use_case_ref=use-case:x", None, 200),
        ("GET", "/v1/control/model-routes", None, 200),
        ("POST", "/v1/control/native/checks", check, 404),
        ("POST", "/v1/control/native/approvals", {**check, "reason": "wire"}, 404),
        ("POST", "/v1/execute/native/settings-runs", check, 404),
        ("POST", "/v1/execute/native/settings-publish/use-case:x", None, 409),  # no settings route configured
        ("GET", "/v1/control/native/audit?scope_ref=hub", None, 200),
        ("GET", "/v1/control/native/audit/verify?scope_ref=hub", None, 200),
        ("GET", "/v1/control/native/universal-policies", None, 503),  # no AIGP_GATEWAY_ARN: nothing is rendered
    ):
        call(method, path, body, status)
    # Lane P6: native Execute and Check it's live answer 503 without a Gateway and policy engine (fail closed).
    forbid = {"use_case_ref": "use-case:x", "action": "pause", "reason": "wire"}
    for method, path, body in (
        ("GET", "/v1/execute/native/pause?use_case_ref=use-case:x", None),
        ("POST", "/v1/execute/native/forbids", forbid),
        ("POST", "/v1/execute/native/forbids/resume", forbid),
        ("GET", "/v1/execute/native/onboarding", None),
        ("GET", "/v1/execute/native/onboarding/use-case:x", None),
        ("POST", "/v1/build/native/gateway-client", {"use_case_id": "x", "environment": "demo"}),  # no Gateway or issuer
        ("GET", "/v1/control/native/registry-record/use-case:x", None),
        ("GET", "/v1/control/native/policies/use-case:x", None),
        ("GET", "/v1/control/native/catalogue", None),
        ("GET", "/v1/control/identity-summary", None),
        ("GET", "/v1/control/hub-records", None),
        ("POST", "/v1/control/hub-records", {"stage": "dev", "name": "aigp.x", "record_type": "CUSTOM",
                                             "description": "x"}),
        ("GET", "/v1/execute/native/deploys/use-case:x", None),
        ("POST", "/v1/execute/native/deploys/use-case:x/change-set", None),
        ("POST", "/v1/execute/native/deploys/use-case:x/execute", None),
        ("POST", "/v1/execute/native/deploys/use-case:x/retire", None),
        ("POST", "/v1/execute/native/ask/use-case:x", {"question": "When does the office open?"}),
        ("POST", "/v1/build/native/bundle-uploads", {"use_case_ref": "use-case:x", "code_name": "c.zip",
                                                      "document_names": ["d.md"]}),
        ("POST", "/v1/build/native/kit-import", {"use_case_ref": "use-case:x", "uri": "s3://b-1/kits/x/1/"}),
        ("POST", "/v1/execute/native/rollback",
         {"use_case_ref": "use-case:x", "from_version": 2, "to_version": 1, "reason": "wire"}),
        ("POST", "/v1/execute/native/check-live/use-case:x", None),
        ("GET", "/v1/execute/native/metrics?use_case_ref=use-case:x", None),
    ):
        call(method, path, body, 503)
    # An Execute agent hook names the agents of its step only.
    call("POST", "/v1/execute/native/agents/pause/registry_search",
         {"persona": "execute", "scope_ref": "use-case:x", "question": "why?"}, 404)
    expected = {
        (method, path)
        for path, operations in app.openapi()["paths"].items()
        for method in (name.upper() for name in operations)
        if method in {"GET", "POST", "PATCH", "PUT"}
        # The additive onboarding/Temporal HTTP suite checks its complete
        # inventory separately: denied access for every route plus controlled
        # persisted positive journeys. It does not claim native proof.
        and not (
            path.startswith(("/v1/onboarding/", "/v1/operations/temporal/"))
        )
    }
    assert touched == expected, expected - touched
    report = os.getenv("AIGP_CONSOLE_PAYLOAD_REPORT")
    if report:
        Path(report).write_text(
            json.dumps(
                {
                    "scope": "Local HTTP with fixture worker/issuer ports",
                    "operations": len(touched),
                    "exchanges": requests,
                    "worker_commands": commands,
                },
                indent=2,
                ensure_ascii=False,
            )
            + "\n"
        )


def input_cases():
    """Request bodies for every write route in the journey."""
    seed = adoption_factory()
    manifest = seed["control_profiles"][0].model_dump(mode="json")
    system = seed["systems"][0].model_dump(mode="json")
    controls = {
        key: (
            value if key == "mode"
            else ["profile:fixture"] if isinstance(value, list)
            else "profile:fixture"
        )
        for key, value in EnterpriseControls().model_dump(mode="json").items()
    }
    return [
        (
            "/v1/enterprise/governance",
            {
                "application_ref": "application:reference",
                "expected_version": 0,
                "controls": controls,
            },
        ),
        ("/v1/assistant/proposals", {"section":"build", "application_ref":"application:reference", "environment":"environment:reference",
            "system_ref":"system:reference", "control_mode":"application", "message":"Review setup"}),
        ("/v1/operations/hitl/human:fixture/decisions", {"expected_digest":"sha256:"+"a"*64,"decision":"approve","reason":"Reviewed"}),
        ("/v1/observer/findings", {"application_ref": "application:reference", "severity": "info", "summary": "Fixture"}),
        ("/v1/execute/telemetry-views", {"expected_digest": "sha256:" + "a" * 64}),

        ("/v1/control/drafts", manifest),
        ("/v1/control/drafts/draft:fixture", {"manifest": manifest, "expected_revision": 1}),
        ("/v1/build/systems", system),
        ("/v1/control/drafts/draft:fixture/activate", {"expected_digest": "sha256:" + "a" * 64}),
        (
            "/v1/control/profiles/control:reference@1/rollback",
            {"scope_ref": "application:reference"},
        ),
        ("/v1/build/systems/system:reference/ci-runs", {"source_provider_ref": "repository", "uat_passed": True}),
    ]


def request_method(endpoint):
    """The HTTP method a journey endpoint takes."""
    if endpoint == "/v1/enterprise/governance":
        return "PUT"
    return "PATCH" if endpoint == "/v1/control/drafts/draft:fixture" else "POST"


def invalid_cases():
    """Probe each endpoint with a wrong shape: its first field, plus its first nested field or array item.

    One probe per body proves the endpoint validates before it mutates; more fields repeat the same rule."""

    def descend(value, path=()):
        if isinstance(value, dict):
            for key, child in value.items():
                yield (*path, key), [] if isinstance(child, dict) else {}
                yield from descend(child, (*path, key))
        elif isinstance(value, list) and value:
            for index, child in enumerate(value[:1]):
                yield (*path, index), [] if isinstance(child, dict) else {}
                yield from descend(child, (*path, index))

    for endpoint, body in input_cases():
        paths = list(descend(body))
        probes = paths[:1] + [next((probe for probe in paths if len(probe[0]) > 1), None)]
        for path, invalid in filter(None, probes):
            # dict[str, Any] extension maps deliberately accept arbitrary shapes;
            # none of these input DTOs has such a map.
            mutated = copy.deepcopy(body)
            cursor = mutated
            for part in path[:-1]:
                cursor = cursor[part]
            cursor[path[-1]] = invalid
            yield pytest.param(endpoint, mutated, id=endpoint + ":" + ".".join(map(str, path)))


@pytest.mark.parametrize("endpoint,body", list(invalid_cases()))
def test_input_field_wrong_shape_is_rejected_before_state_mutation(endpoint, body, monkeypatch):
    monkeypatch.setenv("AIGP_CONSOLE_AUTH_MODE", "development")
    state = ConsoleState()
    apply_adoption_bundle(state, adoption_factory())
    client = TestClient(create_app(state), raise_server_exceptions=False)
    before = repr(state)
    response = client.request(
        request_method(endpoint), endpoint, json=body,
        headers={**HEADERS, "Idempotency-Key": "invalid:field"}
    )
    assert response.status_code == 422, response.text
    assert repr(state) == before


@pytest.mark.parametrize("endpoint,body", input_cases())
def test_each_command_rejects_undeclared_fields_before_state_mutation(endpoint, body, monkeypatch):
    monkeypatch.setenv("AIGP_CONSOLE_AUTH_MODE", "development")
    state = ConsoleState()
    apply_adoption_bundle(state, adoption_factory())
    client = TestClient(create_app(state), raise_server_exceptions=False)
    before = repr(state)
    response = client.request(
        request_method(endpoint), endpoint,
        json={**body, "undeclared_command_field": "must-not-be-ignored"},
        headers={**HEADERS, "Idempotency-Key": "invalid:unknown-field"},
    )
    assert response.status_code == 422, response.text
    assert any(error["type"] == "extra_forbidden" for error in response.json()["detail"])
    assert repr(state) == before
