"""CTL-2: spokes end to end (S1, S2, I6, L3, L5) on fakes; no network."""

from __future__ import annotations

import pytest
import yaml
from fastapi import HTTPException

from aigp.core import ControlProfileManifest
from aigp.core.control_bundle import (
    BudgetLevel,
    BudgetRule,
    ControlBundle,
    KeysStorageRules,
    SinkRules,
)
from aigp.core.control_catalog import (
    CiCdBaseline,
    CiGate,
    ControlCatalog,
    McpServerEntry,
    ModelRoute,
)
from aigp_console_api.catalog_validation import MODEL_LIMITS_FILE, CatalogRefused, ResourceFacts
from aigp_console_api.contracts import ScopeRef, ScopeType
from aigp_console_api.control_bundles import ControlBundlePublisher
from aigp_console_api.services import ControlService
from aigp_console_api.spokes import (
    GroupExists,
    SpokeGroupDirectory,
    SpokeRequest,
    SpokeService,
    contradiction_findings,
    saga_ref,
)
from aigp_console_api.state import ConsoleState

HUB_SCOPE = "organisation:hub"
ACCOUNT = "111122223333"
PROFILE = f"arn:aws:bedrock:us-west-2:{ACCOUNT}:application-inference-profile/haiku"
SYSTEM = f"arn:aws:bedrock:us-west-2:{ACCOUNT}:inference-profile/us.anthropic.claude-haiku-5-5"
TOOL = f"arn:aws:lambda:us-west-2:{ACCOUNT}:function:probe-search-docs"
HUB_RECORD = f"arn:aws:bedrock-agentcore:us-west-2:{ACCOUNT}:registry/r/record/shared"
SPOKE_RECORD = f"arn:aws:bedrock-agentcore:us-west-2:{ACCOUNT}:registry/r/record/own"
KEY = f"arn:aws:kms:us-west-2:{ACCOUNT}:key/1234abcd-12ab-34cd-56ef-1234567890ab"
HUB_KEYS = KeysStorageRules(kms_key_arns=(KEY,), key_policy_pattern_ref="key-policy:v1",
                            encryption_required_resource_types=("AWS::S3::Bucket",), retention_days=7)
EVALUATIONS = ("evaluation:mandatory@1",)
# A route of a family model-limits.yaml lists (DR32 refuses an unlisted one); the hub file owns the real model IDs.
MODEL = "test.provider." + next(iter(yaml.safe_load(MODEL_LIMITS_FILE.read_text(encoding="utf-8"))["models"]))


class FakeLookups:
    """CTL-3's read-only lookup port: every test ARN exists in us-west-2; no network."""

    def describe(self, arn):
        """Return resource facts: tags and destinations for the profile, approval for registry records."""
        tags = {"aigp:use-case": "probe", "aigp:lob": "lob-a"} if arn == PROFILE else {}
        return ResourceFacts(arn=arn, region=arn.split(":")[3], tags=tags,
                             destination_arns=(SYSTEM,) if arn == PROFILE else (),
                             registry_status="APPROVED" if "/record/" in arn else None)


class Signer:
    """Fake signer; the read-back path checks content pins, not signatures."""
    algorithm, key_id = "ECDSA_SHA_256", f"arn:aws:kms:us-west-2:{ACCOUNT}:key/11111111-1111-1111-1111-111111111111"

    def sign(self, payload):
        """Return a fixed signature."""
        return b"signature"  # the read-back path checks content pins, not signatures


class Store:
    """Fake create-only object store."""
    def __init__(self):
        self.objects = {}

    def put_create_only(self, key, content):
        """Store the object, failing on different content for the same key."""
        assert self.objects.setdefault(key, content) == content
        return f"v-{len(self.objects)}"

    def read(self, key):
        """Return the stored object."""
        return self.objects[key]


def mcp(server_id, level, record, **changes):
    """An MCP server entry at the given level with one tool policy."""
    return McpServerEntry(server_id=server_id, level=level, registry_record_arn=record,
                          endpoint=f"https://{server_id}.example.com/mcp", tool_policies=(
                              {"tool_name": "lookup", "engine": "cedar", "policy_ref": f"policy:{server_id}@1"},),
                          **changes)


def hub_pair(**bundle_changes):
    """A hub control bundle and its catalog."""
    bundle_changes.setdefault("keys_storage", HUB_KEYS)
    bundle = ControlBundle(bundle_id="hub", version=1, scope_ref="scope:hub", stages=("dev", "test", "prod"),
                           evaluation_refs=EVALUATIONS, **bundle_changes)
    catalog = ControlCatalog(
        bundle_ref=bundle.ref, bundle_digest=bundle.digest, level="hub", allowed_regions=("us-west-2",),
        models=(ModelRoute(model_id=MODEL, region="us-west-2", inference_profile_arn=PROFILE,
                           source_profile_arn=SYSTEM, destination_model_arns=(SYSTEM,),
                           use_case_ref="probe", lob_ref="lob-a"),),
        tools=({"tool_id": "search_docs", "kind": "retrieval", "target_arn": TOOL,
                "data_classification": "internal"},),
        mcp_servers=(mcp("shared", "hub", HUB_RECORD),), ci_cd=baseline())
    return bundle, catalog


class FakeCognito:
    """Group calls only; the real port has no membership method either (L3)."""

    def __init__(self, existing=None, fail_on=None):
        self.groups, self.calls = dict(existing or {}), []

    def create_group(self, name, *, description):
        """Record the call and create the group, or raise GroupExists."""
        self.calls.append(("create", name))
        if name in self.groups:
            raise GroupExists(name)
        self.groups[name] = description

    def group_description(self, name):
        """Return the group's description, if it exists."""
        return self.groups.get(name)

    def delete_group(self, name):
        """Record the call and remove the group."""
        self.calls.append(("delete", name))
        self.groups.pop(name, None)


def baseline(**changes):
    """A CI/CD baseline with field overrides."""
    values = dict(ci_required_gates=(CiGate.TESTS, CiGate.EVALUATIONS), cd_stages=("dev", "test", "prod"),
                  flow_steps=("preflight", "apply"), promotion_approval_required=True,
                  rollback_rule_ref="rollback:v1", retirement_rule_ref="retire:v1")
    return CiCdBaseline(**{**values, **changes})


def spoke_pair(hub_bundle, *, ci_cd=None, picks=("search_docs",), scope="spoke:a", **bundle_changes):
    """A spoke control bundle under the hub bundle and its catalog."""
    bundle = ControlBundle(bundle_id="spoke-a", version=1, scope_ref=scope,
                           hub_ref=bundle_changes.pop("hub_ref", hub_bundle.ref), **bundle_changes)
    return bundle, ControlCatalog(bundle_ref=bundle.ref, bundle_digest=bundle.digest, level="spoke",
                                  picks=picks, ci_cd=ci_cd,
                                  mcp_servers=(mcp("own", "spoke", SPOKE_RECORD, allowed_spoke_refs=(scope,)),))


def paths(findings):
    """The paths of the contradiction findings."""
    return {item.path for item in findings}


# --- The contradiction check is the gate ----------------------------------------------------


@pytest.mark.parametrize(("change", "path"), [
    (dict(ci_cd=baseline(ci_required_gates=(CiGate.TESTS,))), "catalog.ci_cd.ci_required_gates"),
    (dict(ci_cd=baseline(cd_stages=("dev", "prod"))), "catalog.ci_cd.cd_stages"),
    (dict(ci_cd=baseline(flow_steps=("apply",))), "catalog.ci_cd.flow_steps"),
    (dict(ci_cd=baseline(rollback_rule_ref="rollback:none")), "catalog.ci_cd.rollback_rule_ref"),
    (dict(keys_storage=KeysStorageRules(retention_days=1)), "bundle.keys_storage.retention_days"),
    (dict(sinks=SinkRules(xray_tracing_required=False)), "bundle.sinks.xray_tracing_required"),
    (dict(keys_storage=KeysStorageRules(customer_managed_keys_required=False)),
     "bundle.keys_storage.customer_managed_keys_required"),
    (dict(mode="log_only"), "bundle.mode"),
    (dict(stages=("dev", "prod")), "bundle.stages"),
    (dict(picks=("not-in-hub",)), "catalog.picks[0]"),
])
def test_a_spoke_that_removes_or_weakens_a_hub_item_is_refused(change, path):
    hub = hub_pair()
    findings = contradiction_findings(hub, spoke_pair(hub[0], **change))
    assert path in paths(findings)


def test_a_spoke_that_adds_a_step_or_raises_a_threshold_is_accepted():
    hub = hub_pair()
    tighter = baseline(ci_required_gates=(CiGate.TESTS, CiGate.EVALUATIONS, CiGate.SECURITY),
                       cd_stages=("dev", "test", "staging", "prod"), flow_steps=("preflight", "scan", "apply"))
    spoke = spoke_pair(hub[0], ci_cd=tighter, keys_storage=KeysStorageRules(retention_days=30),
                       stages=("dev", "test", "staging", "prod"), denied_iam_actions=("iam:PassRole",))
    assert contradiction_findings(hub, spoke) == ()


def test_a_higher_budget_limit_is_refused_and_a_lower_one_accepted():
    rule = dict(level=BudgetLevel.LOB, scope_ref="spoke:a")
    hub = hub_pair(budgets=(BudgetRule(**rule, limit_usd="10"),))
    assert "bundle.budgets[0]" in paths(contradiction_findings(
        hub, spoke_pair(hub[0], budgets=(BudgetRule(**rule, limit_usd="20"),))))
    assert contradiction_findings(hub, spoke_pair(hub[0], budgets=(BudgetRule(**rule, limit_usd="5"),))) == ()


def test_a_spoke_cannot_set_the_hub_owned_account_budget():
    rule = BudgetRule(level=BudgetLevel.ACCOUNT, scope_ref="123456789012", limit_usd="1")
    hub = hub_pair()
    assert "bundle.budgets[0]" in paths(contradiction_findings(hub, spoke_pair(hub[0], budgets=(rule,))))


def test_a_spoke_resolved_on_another_hub_version_is_refused():
    hub = hub_pair()
    findings = contradiction_findings(hub, spoke_pair(hub[0], hub_ref="hub@9"))
    assert "bundle.hub_ref" in paths(findings)


# --- Profiles: one parent level through effective() -----------------------------------------


def profile(profile_id, scope_ref, *, version=1, parents=(), **changes):
    """A control profile manifest for a scope."""
    return ControlProfileManifest(profile_id=profile_id, version=version, scope_ref=scope_ref,
                                  parent_profile_refs=parents, **changes)


HUB_PROFILE = dict(identity_profile_ref="identity:strict@1", policy_profile_refs=("policy:baseline@1",),
                   contract_profile_refs=("contracts:strict@1",), observability_profile_ref="observability:e2e@1",
                   health_profile_ref="health:production@1", ci_profile_ref="ci:release@1",
                   cd_profile_ref="cd:production@1")


@pytest.fixture
def wired():
    state, store, signer = ConsoleState(), Store(), Signer()
    state.scopes[HUB_SCOPE] = ScopeRef(scope_type=ScopeType.ORGANISATION, safe_ref=HUB_SCOPE, display_name="Hub",
                                       security_domain_ref="domain:aigp")
    publisher = ControlBundlePublisher(store=store, signer=signer, environment="environment:demo",
                                       lookups=FakeLookups())
    control = ControlService(state, bundle_publisher=publisher)
    return state, publisher, control


def enforce(control, manifest):
    """Create a draft for the profile and activate it."""
    draft = control.create_draft(manifest)
    return control.activate(draft.draft_ref, expected_digest=draft.effective_digest,
                            activated_by_ref="actor:admin", authorization_decision_ref="auth:test")


def test_effective_resolves_one_parent_and_publishes_the_spoke_with_its_hub_ref(wired):
    state, _publisher, control = wired
    enforce(control, profile("control:hub", HUB_SCOPE, **HUB_PROFILE))
    spoke = profile("control:spoke-a", "spoke:a", parents=("control:hub@1",),
                    policy_profile_refs=("policy:retail@1",))
    draft = control.create_draft(spoke)
    effective = control.effective(draft.draft_ref).manifest
    assert effective.policy_profile_refs == ("policy:baseline@1", "policy:retail@1")
    assert effective.ci_profile_ref == "ci:release@1"
    control.activate(draft.draft_ref, expected_digest=draft.effective_digest,
                     activated_by_ref="actor:admin", authorization_decision_ref="auth:test")
    assert state.control_bundle_heads["spoke:a"].bundle_ref.startswith("spoke:a@")


def test_a_spoke_profile_cannot_replace_a_locked_hub_reference(wired):
    _state, _publisher, control = wired
    enforce(control, profile("control:hub", HUB_SCOPE, **HUB_PROFILE))
    with pytest.raises(HTTPException) as refused:
        control.create_draft(profile("control:spoke-a", "spoke:a", parents=("control:hub@1",),
                                     ci_profile_ref="ci:lenient@1", mode="log_only"))
    assert refused.value.status_code == 422
    assert {item["path"] for item in refused.value.detail["findings"]} == {"profile.ci_profile_ref", "profile.mode"}


def test_confirm_with_a_stale_hub_is_409(wired):
    _state, _publisher, control = wired
    enforce(control, profile("control:hub", HUB_SCOPE, **HUB_PROFILE))
    draft = control.create_draft(profile("control:spoke-a", "spoke:a", parents=("control:hub@1",)))
    enforce(control, profile("control:hub", HUB_SCOPE, version=2, **HUB_PROFILE))
    with pytest.raises(HTTPException) as refused:
        control.activate(draft.draft_ref, expected_digest=draft.effective_digest,
                         activated_by_ref="actor:admin", authorization_decision_ref="auth:test")
    assert refused.value.status_code == 409


def test_two_parent_levels_are_refused(wired):
    _state, _publisher, control = wired
    enforce(control, profile("control:hub", HUB_SCOPE, **HUB_PROFILE))
    enforce(control, profile("control:spoke-a", "spoke:a", parents=("control:hub@1",)))
    with pytest.raises(HTTPException) as refused:
        control.create_draft(profile("control:deeper", "spoke:b", parents=("control:spoke-a@1",)))
    assert refused.value.status_code == 422


# --- The spoke saga -------------------------------------------------------------------------


REQUEST = SpokeRequest(spoke_id="demo", display_name="Demo LoB", hub_scope_ref=HUB_SCOPE, owner_ref="user:owner")


def test_saga_creates_group_scope_and_record_and_is_idempotent(wired):
    state, publisher, _control = wired
    cognito = FakeCognito()
    service = SpokeService(state, groups=cognito)
    record = service.create(REQUEST, actor_ref="actor:controller")
    assert cognito.groups == {"spoke-demo": record.saga_ref}
    assert state.scopes["spoke:demo"].parent_ref == HUB_SCOPE
    assert service.create(REQUEST, actor_ref="actor:controller") == record
    service.delete("demo")
    assert "spoke-demo" not in cognito.groups and "spoke:demo" not in state.scopes
    assert service.create(REQUEST, actor_ref="actor:controller").saga_ref == record.saga_ref


def test_saga_retry_after_group_exists_succeeds_only_for_the_same_saga(wired):
    state, publisher, _control = wired
    same = FakeCognito({"spoke-demo": saga_ref("demo", HUB_SCOPE, "user:owner")})
    assert SpokeService(state, groups=same).create(REQUEST, actor_ref="a").group_name == "spoke-demo"
    other_state = ConsoleState(scopes=dict(state.scopes))
    other_state.scopes.pop("spoke:demo")
    other = FakeCognito({"spoke-demo": "another demo's group"})
    with pytest.raises(HTTPException) as refused:
        SpokeService(other_state, groups=other).create(REQUEST, actor_ref="a")
    assert refused.value.status_code == 409 and other.groups == {"spoke-demo": "another demo's group"}


def test_saga_compensates_the_group_it_created(wired):
    state, publisher, _control = wired
    state.scopes["spoke:demo"] = state.scopes[HUB_SCOPE]  # the scope commit will conflict
    cognito = FakeCognito()
    with pytest.raises(HTTPException):
        SpokeService(state, groups=cognito).create(REQUEST, actor_ref="a")
    assert cognito.calls == [("create", "spoke-demo"), ("delete", "spoke-demo")] and not cognito.groups


def test_the_group_port_has_no_membership_call():
    members = {name for name in dir(SpokeGroupDirectory) if not name.startswith("_")}
    assert members == {"create_group", "group_description", "delete_group"}


def test_without_a_group_directory_a_spoke_is_created_and_deleted_with_no_group_call(
        wired, monkeypatch):
    """Owner decision 2026-12-09 (EnableSpokeGroups=false): no Cognito call at all; membership is the records."""
    import boto3

    def no_cognito(*args, **kwargs):
        raise AssertionError(f"a Cognito client was built: {args}")
    monkeypatch.setattr(boto3, "client", no_cognito)
    monkeypatch.setattr(boto3.session.Session, "client", no_cognito)
    from aigp_console_api.providers.aws.spoke_groups import spoke_groups_from_environment
    groups = spoke_groups_from_environment({"AIGP_CONSOLE_SPOKE_GROUPS_ENABLED": "false"})
    state, publisher, _control = wired
    service = SpokeService(state, groups=groups)
    record = service.create(REQUEST, actor_ref="a")
    assert groups is None and record.group_name is None and state.scopes["spoke:demo"].parent_ref == HUB_SCOPE
    assert service.create(REQUEST, actor_ref="a") == record
    service.delete("demo")
    assert "demo" not in state.spokes and "spoke:demo" not in state.scopes


# --- The spoke gate on a spoke profile activation -------------------------------------------


def published_hub(state, control, *, version=1):
    """The hub publishes its catalog through CTL-4's activation-with-catalog path."""
    hub_bundle, hub_catalog = hub_pair()
    draft = control.create_draft(profile("control:hub", HUB_SCOPE, version=version, **HUB_PROFILE))
    control.activate(draft.draft_ref, expected_digest=draft.effective_digest, activated_by_ref="actor:admin",
                     authorization_decision_ref="auth:test", catalog=hub_catalog, rules=hub_bundle)
    return state.control_bundle_heads[HUB_SCOPE]


SPOKE_RULES = ControlBundle(bundle_id="rules", version=1, scope_ref="rules", evaluation_refs=EVALUATIONS)


def demo_catalog(**changes):
    """The demo spoke catalog with field overrides."""
    return spoke_pair(hub_pair()[0], scope="spoke:demo", **changes)[1]


def test_a_spoke_activation_with_a_catalog_goes_through_the_same_gate(wired):
    state, publisher, control = wired
    published_hub(state, control)
    draft = control.create_draft(profile("control:spoke-demo", "spoke:demo", parents=("control:hub@1",)))
    with pytest.raises(CatalogRefused) as refused:
        control.activate(draft.draft_ref, expected_digest=draft.effective_digest, activated_by_ref="actor:admin",
                         authorization_decision_ref="auth:test", rules=SPOKE_RULES,
                         catalog=demo_catalog(ci_cd=baseline(flow_steps=("apply",))))
    assert "catalog.ci_cd.flow_steps" in paths(refused.value.findings)
    assert "spoke:demo" not in state.control_bundle_heads


def test_the_catalog_route_refuses_a_hub_below_the_model_floor_with_a_typed_422(wired):
    """DR32 at the API, not only in probe_kit: a hub posted straight to the catalog route with max_tokens under the
    model floor (model-limits.yaml) is refused before any write."""
    from types import SimpleNamespace

    from fastapi import FastAPI
    from fastapi.testclient import TestClient

    from aigp.core.control_bundle import ModelRequestLimits
    from aigp_console_api.auth import resolve_principal
    from aigp_console_api.control_bundle_routes import control_bundle_router

    state, _publisher, control = wired
    app = FastAPI()
    app.include_router(control_bundle_router(state, lambda *args: "auth:test", control))
    app.dependency_overrides[resolve_principal] = lambda: SimpleNamespace(
        require=lambda *args: "auth:test", identity=SimpleNamespace(subject_key="actor:admin"))
    draft = control.create_draft(profile("control:hub", HUB_SCOPE, **HUB_PROFILE))
    hub_bundle, hub_catalog = hub_pair(model_request=ModelRequestLimits(
        system_chars=1024, history_turns=6, history_turn_chars=8000, documents=4, document_chars=20000,
        request_turn_chars=90000, max_tokens=600))
    response = TestClient(app).post(f"/v1/control/drafts/{draft.draft_ref}/catalog", json={
        "expected_digest": draft.effective_digest, "catalog": hub_catalog.model_dump(mode="json"),
        "rules": hub_bundle.model_dump(mode="json")})
    assert response.status_code == 422
    (finding,) = response.json()["detail"]["findings"]
    assert finding["path"] == "bundle.model_request.max_tokens" and "max_tokens 600 is outside" in finding["reason"]
    assert HUB_SCOPE not in state.control_bundle_heads


def test_a_spoke_that_drops_a_hub_evidence_item_is_refused():
    from aigp.core.control_catalog import EvidenceRequirement

    item = EvidenceRequirement(item_ref="eval:safety", kind="evaluation", green="g", yellow="y", red="r")
    bundle, catalog = hub_pair()
    hub = (bundle, catalog.model_copy(update={"ci_cd": baseline(required_evidence=(item,))}))
    assert "catalog.ci_cd.required_evidence" in paths(contradiction_findings(hub, spoke_pair(bundle, ci_cd=baseline())))
    kept = spoke_pair(bundle, ci_cd=baseline(required_evidence=(item,)))
    assert "catalog.ci_cd.required_evidence" not in paths(contradiction_findings(hub, kept))


# --- The outbox: every client gets the hub's rules, under the hub or a spoke -------------------


def test_new_spoke_is_listed_for_a_reader_and_hidden_from_one_without_its_scope(wired):
    """New spoke (Spoke controls): created by the saga, then GET /v1/spokes lists what the caller may read."""
    from types import SimpleNamespace

    from fastapi import FastAPI, HTTPException
    from fastapi.testclient import TestClient

    from aigp_console_api.auth import resolve_principal
    from aigp_console_api.spoke_routes import spoke_router

    state, publisher, _control = wired
    service = SpokeService(state, groups=None)
    service.create(REQUEST, actor_ref="actor:controller")
    allowed: set[str] = {"spoke:demo"}

    def authorize(principal, action, scope):
        if scope not in allowed:
            raise HTTPException(403, "not this scope")
    app = FastAPI()
    app.include_router(spoke_router(service, authorize))
    app.dependency_overrides[resolve_principal] = lambda: SimpleNamespace(
        require=lambda action: None, actions=frozenset({"control:read"}),
        identity=SimpleNamespace(subject_key="actor:controller"))
    client = TestClient(app)
    assert [item["scope_ref"] for item in client.get("/v1/spokes").json()] == ["spoke:demo"]
    allowed.clear()
    assert client.get("/v1/spokes").json() == []


