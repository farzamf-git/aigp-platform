"""CTL-1: signed hub bundle with one commit point (T3, CB1, CB2, CB5, P1, T8 fence scope)."""

import json
from datetime import UTC, datetime
from pathlib import Path
from types import SimpleNamespace

import pytest
from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.asymmetric import ec
from fastapi import HTTPException

from aigp.core import ControlProfileManifest
from aigp.core.control_bundle_signing import (
    CATALOG_FILENAME,
    CONFIGURATION_FILENAME,
    read_control_bundle,
)
from aigp_console_api.control_bundles import (
    ControlBundlePublisher,
    publisher_from_environment,
)
from aigp_console_api.providers.aws import control_bundle_outbox as outbox
from aigp_console_api.services import ControlService
from aigp_console_api.state import ConsoleState
from apps.console.api.tests.aws_shapes import shaped

ROOT = Path(__file__).resolve().parents[4]
KEY = "arn:aws:kms:us-west-2:111122223333:key/11111111-1111-1111-1111-111111111111"
HUB = "organisation:hub"


class Signer:
    """Test ECDSA P-256 signer standing in for the KMS alias signer."""
    algorithm, key_id = "ECDSA_SHA_256", KEY

    def __init__(self):
        self.private = ec.generate_private_key(ec.SECP256R1())

    def sign(self, payload):
        """Sign the payload with ECDSA and SHA-256."""
        return self.private.sign(payload, ec.ECDSA(hashes.SHA256()))

    def verifier(self):
        """A verifier that checks signatures against this signer's public key."""
        public = self.private.public_key()
        return SimpleNamespace(verify=lambda payload, *, signature, key_id, algorithm:
                               public.verify(signature, payload, ec.ECDSA(hashes.SHA256())))


class CreateOnlyS3:
    """Fake S3 with create-only semantics and an optional hook after each put."""

    def __init__(self):
        self.objects, self.after_put = {}, None

    def put_create_only(self, key, content):
        """Store the object, fail on an overwrite with other content, then run the after-put hook."""
        if key in self.objects and self.objects[key] != content:
            raise AssertionError("create-only object overwritten")
        self.objects[key] = content
        if self.after_put:
            hook, self.after_put = self.after_put, None
            hook(key)
        return f"v-{len(self.objects)}"

    def read(self, key):
        """Return the stored object."""
        return self.objects[key]


def manifest(version, *, scope_ref=HUB, mode="enforce"):
    """A hub control profile manifest at the given version."""
    return ControlProfileManifest(
        profile_id="control:hub", version=version, scope_ref=scope_ref,
        identity_profile_ref="identity:strict@1", policy_profile_refs=("policy:baseline@1",),
        contract_profile_refs=("contracts:strict@1",), observability_profile_ref="observability:e2e@1",
        health_profile_ref="health:production@1", ci_profile_ref="ci:release@1",
        cd_profile_ref="cd:production@1", mode=mode,
    )


@pytest.fixture
def wired():
    state, store, signer = ConsoleState(), CreateOnlyS3(), Signer()
    publisher = ControlBundlePublisher(store=store, signer=signer, environment="environment:demo")
    return state, store, signer, ControlService(state, bundle_publisher=publisher)


def enforce(service, profile):
    """Create a draft for the profile and activate it."""
    draft = service.create_draft(profile)
    return service.activate(draft.draft_ref, expected_digest=draft.effective_digest,
                            activated_by_ref="actor:admin", authorization_decision_ref="auth:test")


def read_head(state, store, signer, scope_ref=HUB):
    """Read and verify the signed bundle files behind the scope's head."""
    head = state.control_bundle_heads[scope_ref]
    files = {CONFIGURATION_FILENAME: store.objects[head.configuration.key]}
    if head.catalog:
        files[CATALOG_FILENAME] = store.objects[head.catalog.key]
    bundle, _catalog = read_control_bundle(store.objects[head.envelope.key], files,
                                           expected=head.expectation, verifiers={KEY: signer.verifier()})
    return head, bundle


def test_enforce_publishes_a_signed_head_readable_by_build_and_execution(wired):
    state, store, signer, service = wired
    activation = enforce(service, manifest(1, mode="log_only"))
    head, bundle = read_head(state, store, signer)
    assert (head.version, bundle.version, bundle.base_version) == (1, 1, None)
    assert bundle.mode == "log_only" and bundle.digest == head.bundle_digest
    assert head.activation_version == activation.version and head.profile_ref == "control:hub@1"


def test_two_concurrent_enforce_calls_give_one_v2_and_one_409(wired):
    state, store, signer, service = wired
    enforce(service, manifest(1))
    late = service.create_draft(manifest(2))
    store.after_put = lambda _key: enforce(service, manifest(3))  # wins the race while `late` is mid-publish
    with pytest.raises(HTTPException) as refused:
        service.activate(late.draft_ref, expected_digest=late.effective_digest,
                         activated_by_ref="actor:admin", authorization_decision_ref="auth:test")
    assert refused.value.status_code == 409
    head, bundle = read_head(state, store, signer)
    assert (head.version, bundle.base_version, head.profile_ref) == (2, 1, "control:hub@3")
    assert state.activations[HUB].profile_ref == "control:hub@3"


def test_stuck_use_case_review_does_not_block_a_hub_enforce(wired):
    state, _store, _signer, service = wired
    state.deployment_reviews["review:stuck"] = SimpleNamespace(application_ref="application:uc", state="executing")
    enforce(service, manifest(1))
    assert state.control_bundle_heads[HUB].version == 1
    with pytest.raises(HTTPException) as blocked:
        enforce(service, manifest(1, scope_ref="application:uc"))
    assert blocked.value.status_code == 409 and "application:uc" not in state.control_bundle_heads


def test_catalog_is_paired_with_the_bundle_under_the_same_head(wired):
    from aigp.core.control_catalog import (
        CatalogLevel,
        CiCdBaseline,
        CiGate,
        ControlCatalog,
    )

    state, store, signer, _service = wired
    catalog = ControlCatalog(
        bundle_ref="placeholder@1", bundle_digest="sha256:" + "0" * 64, level=CatalogLevel.HUB,
        allowed_regions=("us-west-2",), ci_cd=CiCdBaseline(
            ci_required_gates=(CiGate.TESTS,), cd_stages=("dev", "prod"), flow_steps=("preflight", "apply"),
            promotion_approval_required=True, rollback_rule_ref="rollback:v1", retirement_rule_ref="retire:v1"))
    from aigp.core.control_bundle import ControlBundle, KeysStorageRules

    publisher = ControlBundlePublisher(store=store, signer=signer, environment="environment:demo",
                                       lookups=SimpleNamespace(describe=lambda arn: None))
    rules = ControlBundle(bundle_id="ignored", version=9, scope_ref="ignored",
                          keys_storage=KeysStorageRules(customer_managed_keys_required=False))
    _field, _key, head, _expected = publisher.head_record(state, manifest=manifest(1), activation_version=0,
                                                          catalog=catalog, rules=rules)
    state.control_bundle_heads[HUB] = head
    files = {CONFIGURATION_FILENAME: store.objects[head.configuration.key],
             CATALOG_FILENAME: store.objects[head.catalog.key]}
    bundle, paired = read_control_bundle(store.objects[head.envelope.key], files,
                                         expected=head.expectation, verifiers={KEY: signer.verifier()})
    assert (paired.bundle_ref, paired.bundle_digest) == (bundle.ref, head.bundle_digest)
    assert (bundle.bundle_id, bundle.version, bundle.scope_ref) == (HUB, 1, HUB)
    assert bundle.keys_storage.customer_managed_keys_required is False


def test_a_carried_catalog_is_rechecked_on_every_publish(wired):
    """T10.6: a rules-only publish re-runs assert_enforceable on the catalog it carries forward."""
    from aigp.core.control_bundle import ControlBundle, KeysStorageRules
    from aigp.core.control_catalog import (
        CatalogLevel,
        CiCdBaseline,
        CiGate,
        ControlCatalog,
    )
    from aigp_console_api.catalog_validation import CatalogRefused

    state, store, signer, _service = wired
    catalog = ControlCatalog(
        bundle_ref="placeholder@1", bundle_digest="sha256:" + "0" * 64, level=CatalogLevel.HUB,
        allowed_regions=("us-west-2",), ci_cd=CiCdBaseline(
            ci_required_gates=(CiGate.TESTS,), cd_stages=("dev", "prod"), flow_steps=("preflight", "apply"),
            promotion_approval_required=True, rollback_rule_ref="rollback:v1", retirement_rule_ref="retire:v1"))
    publisher = ControlBundlePublisher(store=store, signer=signer, environment="environment:demo",
                                       lookups=SimpleNamespace(describe=lambda arn: None))
    loose = KeysStorageRules(customer_managed_keys_required=False)
    rules = ControlBundle(bundle_id="ignored", version=1, scope_ref="ignored", keys_storage=loose)
    state.control_bundle_heads[HUB] = publisher.head_record(
        state, manifest=manifest(1), activation_version=0, catalog=catalog, rules=rules)[2]
    unknown = "arn:aws:kms:us-west-2:123456789012:key/1234abcd-12ab-34cd-56ef-1234567890ab"
    named = ControlBundle(bundle_id="ignored", version=1, scope_ref="ignored", keys_storage=KeysStorageRules(
        customer_managed_keys_required=False, kms_key_arns=(unknown,)))
    with pytest.raises(CatalogRefused) as refused:
        publisher.head_record(state, manifest=manifest(2), activation_version=0, rules=named)
    assert any(f.path == "bundle.keys_storage.kms_key_arns[0]" for f in refused.value.findings)
    blind = ControlBundlePublisher(store=store, signer=signer, environment="environment:demo")
    with pytest.raises(RuntimeError, match="lookups"):
        blind.head_record(state, manifest=manifest(2), activation_version=0, rules=rules)


def test_rollback_publishes_the_next_head_version(wired):
    state, store, signer, service = wired
    enforce(service, manifest(1))
    enforce(service, manifest(2))
    service.rollback("control:hub@1", scope_ref=HUB, activated_by_ref="actor:admin",
                     authorization_decision_ref="auth:test")
    head, bundle = read_head(state, store, signer)
    assert (head.version, head.profile_ref, bundle.version) == (3, "control:hub@1", 3)


def _botocore_valid(service, operation, request):
    from botocore.session import get_session
    from botocore.validate import validate_parameters

    validate_parameters(request, get_session().get_service_model(service).operation_model(operation).input_shape)


@shaped("appconfig")
class FakeAppConfig:
    """Hosted versions per profile and deployments per environment, each request checked against the AWS model."""

    def __init__(self, fail=0):
        self.fail, self.deployed, self.hosted, self.deployments = fail, [], {}, {}

    def create_hosted_configuration_version(self, **request):
        """Validate the request and append a hosted version, honouring LatestVersionNumber."""
        _botocore_valid("appconfig", "CreateHostedConfigurationVersion", request)
        versions = self.hosted.setdefault(request["ConfigurationProfileId"], [])
        if "LatestVersionNumber" in request and request["LatestVersionNumber"] != len(versions):
            from botocore.exceptions import ClientError

            raise ClientError({"Error": {"Code": "ConflictException", "Message": "latest version moved"}},
                              "CreateHostedConfigurationVersion")
        versions.append(request["Content"])
        return {"VersionNumber": len(versions)}

    def get_hosted_configuration_version(self, **request):
        """Validate the request and return the hosted version content."""
        from io import BytesIO

        _botocore_valid("appconfig", "GetHostedConfigurationVersion", request)
        return {"Content": BytesIO(self.hosted[request["ConfigurationProfileId"]][request["VersionNumber"] - 1])}

    def list_hosted_configuration_versions(self, **request):
        """Validate the request and list the version numbers."""
        _botocore_valid("appconfig", "ListHostedConfigurationVersions", request)
        return {"Items": [{"VersionNumber": number + 1}
                          for number in range(len(self.hosted.get(request["ConfigurationProfileId"], [])))]}

    def list_deployments(self, **request):
        """Validate the request and list deployments, newest first."""
        _botocore_valid("appconfig", "ListDeployments", request)
        items = self.deployments.get(request["EnvironmentId"], [])
        return {"Items": list(reversed(items))[:request["MaxResults"]]}  # descending deployment number

    def start_deployment(self, **request):
        """Validate the request and record a deployment, or raise the configured failure."""
        from botocore.exceptions import ClientError

        _botocore_valid("appconfig", "StartDeployment", request)
        if self.fail:
            self.fail -= 1
            raise ClientError({"Error": {"Code": "ConflictException", "Message": "deployment in progress"}},
                              "StartDeployment")
        self.deployed.append(request)
        items = self.deployments.setdefault(request["EnvironmentId"], [])
        items.append({"DeploymentNumber": len(items) + 1, "ConfigurationProfileId": request["ConfigurationProfileId"],
                      "ConfigurationVersion": request["ConfigurationVersion"], "State": "COMPLETE"})

    def seed(self, *, application, environment, profile, content: bytes):
        """A head the outbox deployed earlier (not counted in ``deployed``)."""
        version = self.create_hosted_configuration_version(ApplicationId=application, ConfigurationProfileId=profile,
                                                           Content=content, ContentType="application/json")
        items = self.deployments.setdefault(environment, [])
        items.append({"DeploymentNumber": len(items) + 1, "ConfigurationProfileId": profile,
                      "ConfigurationVersion": str(version["VersionNumber"]), "State": "COMPLETE"})


@shaped("events")
class FakeEvents:
    """Fake EventBridge client that reports a set number of failed entries."""
    def __init__(self, failed=0):
        self.failed, self.sent = failed, []

    def put_events(self, Entries):
        """Record the entries and report the failed count."""
        self.sent.extend(Entries)
        return {"FailedEntryCount": self.failed}


CONFIG = outbox.OutboxConfig(hub_scope_ref=HUB, application_id="app", environment_id="env",
                             profile_id="profile", strategy_id="zero", event_bus="bus")


def stream_event(head):
    """A DynamoDB stream MODIFY event for the bundle head."""
    return {"Records": [{"eventName": "MODIFY", "dynamodb": {"NewImage": {
        "pk": {"S": "control-bundle-head"}, "sk": {"S": head.scope_ref},
        "document": {"S": head.model_dump_json()}}}}]}


def test_appconfig_failure_leaves_head_committed_and_is_retried_from_the_stream_record(wired):
    state, _store, _signer, service = wired
    enforce(service, manifest(1))
    head = state.control_bundle_heads[HUB]
    from botocore.exceptions import ClientError

    appconfig, events = FakeAppConfig(fail=1), FakeEvents()
    record = stream_event(head)
    with pytest.raises(ClientError):
        for item in outbox.heads(record):
            outbox.publish(item, config=CONFIG, appconfig=appconfig, events=events)
    assert state.control_bundle_heads[HUB] == head and not events.sent
    for item in outbox.heads(record):  # Lambda retries the same record
        outbox.publish(item, config=CONFIG, appconfig=appconfig, events=events)
    pointer = json.loads(events.sent[0]["Detail"])
    assert len(appconfig.deployed) == 1 and appconfig.deployed[0]["ConfigurationProfileId"] == "profile" and pointer["bundle_digest"] == head.bundle_digest
    assert pointer["version"] == head.version


def test_gateway_head_over_the_client_cap_fails_closed_and_deploys_nothing():
    """R13: one Gateway head holds 64 clients; client 65 is a typed refusal, never a truncated or invalid head."""
    from aigp_console_api.providers.aws.override_reader import (
        ClientControl,
        EnforcedBundle,
        GatewayHead,
    )

    assert outbox.GATEWAY_HEAD_CLIENTS_MAX == 64
    config = outbox.OutboxConfig(**{**CONFIG.__dict__, "gateway_head": ("gwapp", "gwenv", "gwhead")})
    appconfig = FakeAppConfig()
    head = GatewayHead(enforced=EnforcedBundle(bundle_digest=V1), clients={
        "clientA": ClientControl(binding="quarantined", versions=(V1,))})
    appconfig.seed(application="gwapp", environment="gwenv", profile="gwhead", content=head.model_dump_json().encode())
    versions = {f"client{index:02d}": V2 for index in range(65)}
    with pytest.raises(outbox.GatewayHeadClientCapExceeded, match="65 approved clients"):
        outbox.rebuild_gateway_head(config=config, appconfig=appconfig, verified=frozenset(),
                                    client_versions=lambda _enforced: versions,
                                    client_subjects=dict, approved_pin=lambda: PIN)
    assert appconfig.deployed == [] and len(appconfig.hosted["gwhead"]) == 1
    assert len(outbox.advance_gateway_head(None, dict(list(versions.items())[:64]), head.enforced).clients) == 64


@pytest.mark.filterwarnings("ignore:Pydantic serializer warnings")  # the bad document is the point
def test_gateway_documents_are_schema_and_size_checked_before_any_appconfig_write(monkeypatch):
    from aigp_console_api.providers.aws.override_publisher import AppConfigOverridesPublisher
    from aigp_console_api.providers.aws.override_reader import (
        EnforcedBundle,
        GatewayHead,
        GatewayOverrides,
    )

    appconfig = FakeAppConfig()
    publisher = AppConfigOverridesPublisher(appconfig, application="gwapp", environment="gwenv",
                                            profile="overrides", strategy="zero")
    bad = GatewayHead.model_construct(enforced=EnforcedBundle(bundle_digest=V1), clients={"clientA": "not a control"})
    with pytest.raises(outbox.GatewayDocumentRejected, match="fails its schema"):
        outbox.gateway_document(bad)
    document = GatewayOverrides()
    appconfig.seed(application="gwapp", environment="gwenv", profile="overrides", content=document.model_dump_json().encode())
    publisher.publish(lambda: document, description="ok")
    monkeypatch.setattr(outbox, "APPCONFIG_HOSTED_MAX_BYTES", len(document.model_dump_json()) - 1)
    with pytest.raises(outbox.GatewayDocumentRejected, match="AppConfig hosts at most"):
        publisher.publish(lambda: document, description="too large")
    assert len(appconfig.deployed) == 1 and len(appconfig.hosted["overrides"]) == 2  # the seed and "ok"


V1, V2 = "sha256:" + "1" * 64, "sha256:" + "2" * 64


def _pin(char):
    from aigp_console_api.providers.aws.override_reader import HeadPin

    return HeadPin(key=f"approved-platform/onboarding/{char * 64}.json", version="v1", sha256=char * 64)


PIN = _pin("a")


def test_gateway_head_keeps_n_and_n_minus_1_and_binds_only_read_back_verified_clients():
    from aigp_console_api.providers.aws.override_reader import (
        ClientControl,
        EnforcedBundle,
        GatewayHead,
    )

    off = {"hub_scope_ref": HUB, "heads": (SimpleNamespace(scope_ref=HUB, budgets=(),
                                                           gateway_budget=None, model_request=None),)}
    enforced = EnforcedBundle(bundle_digest=V1)
    first = outbox.advance_gateway_head(None, {"clientA": V1}, enforced, **off)
    assert first.clients["clientA"] == ClientControl(binding="quarantined", versions=(V1,))
    # A verified head entry with no VERIFIED binding document is quarantined again: the read-back is the one owner.
    stale = GatewayHead(enforced=enforced, clients={"clientA": ClientControl(binding="verified", versions=(V1,))})
    assert outbox.advance_gateway_head(stale, {"clientA": V1}, enforced, **off).clients["clientA"].binding == \
        "quarantined"
    second = outbox.advance_gateway_head(first, {"clientA": V2, "clientB": V1}, enforced, verified=frozenset({"clientA"}),
                                         **off)
    assert second.clients == {"clientA": ClientControl(binding="verified", versions=(V2, V1)),
                              "clientB": ClientControl(binding="quarantined", versions=(V1,))}
    assert outbox.advance_gateway_head(second, {"clientA": V2}, enforced, verified=frozenset({"clientA"}),
                                       **off).clients == {
        "clientA": ClientControl(binding="verified", versions=(V2, V1))}  # same N keeps N-1; removed client drops


class FakeBindingTable:
    """The hook-up table's Query, answering the live demo shape (2026-11-12) in pages of one."""

    def __init__(self, documents):
        self.documents, self.calls = documents, []

    def query(self, **request):
        """Validate the Query request with botocore and return the matching bindings."""
        from botocore.session import get_session
        from botocore.validate import validate_parameters

        validate_parameters(request, get_session().get_service_model("dynamodb").operation_model("Query").input_shape)
        self.calls.append(request)
        index = int(request.get("ExclusiveStartKey", {}).get("sk", {}).get("S", "-1")) + 1
        page = {"Items": [{"pk": {"S": "worker-documents"}, "sk": {"S": self.documents[index]["document_ref"]},
                           "document": {"S": json.dumps(self.documents[index])}}] if index < len(self.documents) else []}
        if index + 1 < len(self.documents):
            page["LastEvaluatedKey"] = {"pk": {"S": "worker-documents"}, "sk": {"S": str(index)}}
        return page


def binding(use_case, stage, state, client_ref=None):
    """A gateway binding document for a use case and stage."""
    return {"document_ref": f"gateway-binding:{use_case}:{stage}", "version": 2,
            "attributes": {"client_ref": client_ref or use_case, "state": state}}


def test_a_verified_binding_names_its_client_by_client_id_or_allocation_use_case():
    table = FakeBindingTable([binding("use-case:probe", "dev", "verified"), binding("use-case:other", "dev", "quarantined"),
                              binding("use-case:third", "dev", "verified", client_ref="clientC")])
    refs = outbox.binding_refs(table, "hookup")
    assert refs == {"verified": {"use-case:probe", "clientC"}, "quarantined": {"use-case:other"}}
    assert len(table.calls) == 3
    names = {"43e9client": frozenset({"43e9client", "use-case:probe"}), "clientB": frozenset({"clientB", "use-case:other"}),
             "clientC": frozenset({"clientC", "use-case:c"})}
    assert outbox.verified_clients(refs, names) == {"43e9client", "clientC"}
    with pytest.raises(RuntimeError, match="more than"):
        outbox.binding_refs(FakeBindingTable([binding(f"use-case:{n}", "dev", "verified")
                                                       for n in range(outbox.BINDING_PAGES_MAX + 1)]), "hookup")


def test_one_stages_failed_read_back_quarantines_the_client_another_stage_verified():
    """The bindings are per stage and name the use case when the stage stack has no GatewayClientRef (demo 2026-11-13):
    a verified dev document must not outvote a test document that a failed read-back left quarantined."""
    table = FakeBindingTable([binding("use-case:probe", "dev", "verified"), binding("use-case:probe", "test", "quarantined")])
    names = {"43e9client": frozenset({"43e9client", "use-case:probe"})}
    assert outbox.verified_clients(outbox.binding_refs(table, "hookup"), names) == frozenset()


GATEWAY = ("gwapp", "gwenv", "gwhead")


def _gateway_rebuild(appconfig, versions):
    config = outbox.OutboxConfig(**{**CONFIG.__dict__, "gateway_head": GATEWAY,
                                    "head_schema": "v2"})
    return outbox.rebuild_gateway_head(config=config, appconfig=appconfig, verified=frozenset({"clientA"}),
                                       client_versions=lambda _enforced: versions,
                                       client_subjects=dict, approved_pin=lambda: PIN)


def _seeded(versions=None):
    from aigp_console_api.providers.aws.override_reader import (
        ClientControl,
        EnforcedBundle,
        GatewayHead,
    )

    appconfig = FakeAppConfig()
    head = GatewayHead(schema_version="aigp.gateway-head.v2", approved_configuration=PIN,
                       enforced=EnforcedBundle(bundle_digest=V1), clients={
                           "clientA": ClientControl(binding="verified", versions=versions or (V1,))})
    appconfig.seed(application="gwapp", environment="gwenv", profile="gwhead", content=head.model_dump_json().encode())
    return appconfig


def test_a_gateway_head_whose_deployment_failed_is_deployed_on_the_retry():
    """CreateHostedConfigurationVersion succeeded, StartDeployment failed (ConflictException: AppConfig runs one
    deployment per environment). The retry must compare with the DEPLOYED head, not the newest hosted version, or it
    finds no change and the new versions never reach the interceptors."""
    from botocore.exceptions import ClientError

    from aigp_console_api.providers.aws.override_reader import GatewayHead

    appconfig = _seeded()
    appconfig.fail = 1
    with pytest.raises(ClientError):
        _gateway_rebuild(appconfig, {"clientA": V2})
    assert len(appconfig.hosted["gwhead"]) == 2 and appconfig.deployed == []  # hosted, not deployed
    assert _gateway_rebuild(appconfig, {"clientA": V2})  # the retry deploys
    served = GatewayHead.model_validate_json(appconfig.hosted["gwhead"][int(appconfig.deployed[-1]["ConfigurationVersion"]) - 1])
    assert served.clients["clientA"].versions == (V2, V1)
    assert not _gateway_rebuild(appconfig, {"clientA": V2})  # and only once


def test_a_deployment_in_progress_makes_the_rebuild_retry_and_a_rolled_back_one_is_not_current():
    appconfig = _seeded()
    appconfig.deployments["gwenv"].append({"DeploymentNumber": 2, "ConfigurationProfileId": "gwhead",
                                           "ConfigurationVersion": "1", "State": "DEPLOYING"})
    with pytest.raises(outbox.DeploymentInProgress):
        _gateway_rebuild(appconfig, {"clientA": V1})
    assert len(appconfig.hosted["gwhead"]) == 1  # nothing written while the environment is busy
    appconfig.deployments["gwenv"][-1]["State"] = "ROLLED_BACK"
    assert not _gateway_rebuild(appconfig, {"clientA": V1})  # deployment 1 is served and already equal


def test_a_hub_head_resolves_its_budgets_onto_each_client_and_a_spoke_head_keeps_them():
    """Control owns the budgets: each client gets the hub's Gateway caps and only the rules naming its own subjects."""
    from aigp.core.control_bundle import BudgetRule, GatewayBudget
    from aigp_console_api.providers.aws.override_reader import EnforcedBundle

    caps = GatewayBudget.model_validate({"single_request_limit_usd": "1", "limits": [
        {"level": "use_case", "window": "day", "amount_usd": "5"}, {"level": "agent", "window": "day", "amount_usd": "5"}]})
    rules = (BudgetRule(level="use_case", scope_ref="use-case:a", limit_usd="0.000001"),
             BudgetRule(level="use_case", scope_ref="use-case:b", limit_usd="2"),
             BudgetRule(level="session", scope_ref="agent:a", limit_usd="1"))
    subjects = {client: {"account": "1", "lob": "spoke:x", "use_case": f"use-case:{client[-1].lower()}",
                         "agent": f"agent:{client[-1].lower()}"} for client in ("clientA", "clientB")}
    hub = SimpleNamespace(scope_ref=HUB, budgets=rules, gateway_budget=caps,
                          model_request=None)
    enforced, versions = EnforcedBundle(bundle_digest=V1), {"clientA": V1, "clientB": V1}
    first = outbox.advance_gateway_head(None, versions, enforced, head=hub, hub_scope_ref=HUB, subjects=subjects)
    assert first.clients["clientA"].budgets == (rules[0], rules[2]) and first.clients["clientB"].budgets == (rules[1],)
    assert {control.gateway_budget for control in first.clients.values()} == {caps}
    spoke = SimpleNamespace(scope_ref="spoke:x", budgets=(), gateway_budget=None, model_request=None)
    kept = outbox.advance_gateway_head(first, versions, enforced, head=spoke, hub_scope_ref=HUB, subjects=subjects)
    assert kept.clients == first.clients  # a spoke head never drops the hub's budgets
    assert outbox.advance_gateway_head(None, versions, enforced).clients[
        "clientA"].gateway_budget is None  # no hub head yet: no caps, so the interceptor admits nothing


def test_hub_enforce_advances_the_gateway_head_that_exe2_reads(wired):
    from io import BytesIO

    from aigp.core.clock import FixedClock
    from aigp_console_api.providers.aws.override_reader import AppConfigDocumentReader, GatewayHead

    state, _store, _signer, service = wired
    enforce(service, manifest(1))
    appconfig = FakeAppConfig()
    config = outbox.OutboxConfig(**{**CONFIG.__dict__, "gateway_head": ("gwapp", "gwenv", "gwhead")})
    outbox.publish(state.control_bundle_heads[HUB], config=config, appconfig=appconfig, events=FakeEvents(),
                   client_versions=lambda _enforced: {"clientA": V1}, client_subjects=dict, approved_pin=lambda: PIN)
    deployed = [item["ConfigurationProfileId"] for item in appconfig.deployed]
    assert deployed == ["profile", "gwhead"]

    class AppConfigData:  # the interceptor reads the same document through appconfigdata
        def start_configuration_session(self, **kwargs):
            return {"InitialConfigurationToken": "t0"}

        def get_latest_configuration(self, ConfigurationToken):
            return {"NextPollConfigurationToken": "t1", "Configuration": BytesIO(appconfig.hosted["gwhead"][-1])}

    reader = AppConfigDocumentReader(AppConfigData(), GatewayHead, application="gwapp", environment="gwenv",
                                     profile="gwhead", clock=FixedClock(datetime(2026, 11, 4, tzinfo=UTC)))
    assert reader.current().clients["clientA"].versions == (V1,)
    with pytest.raises(RuntimeError, match="application, environment and profile"):
        outbox.OutboxConfig.from_environment({
            "AIGP_CONTROL_HUB_SCOPE_REF": HUB, "AIGP_CONTROL_POINTER_APPLICATION": "a",
            "AIGP_CONTROL_POINTER_ENVIRONMENT": "e", "AIGP_CONTROL_POINTER_PROFILE": "p",
            "AIGP_CONTROL_POINTER_STRATEGY": "s", "AIGP_CONSOLE_EVENT_BUS": "b",
            "AIGP_GATEWAY_HEAD_PROFILE": "gwhead"})


def test_a_spoke_head_keeps_the_enforced_hub_bundle_and_refuses_before_any_hub_head(wired):
    from aigp_console_api.providers.aws.override_reader import GatewayHead

    state, _store, _signer, service = wired
    enforce(service, manifest(1))
    hub = state.control_bundle_heads[HUB]
    spoke = hub.model_copy(update={"scope_ref": "application:spoke"})
    config = outbox.OutboxConfig(**{**CONFIG.__dict__, "gateway_head": ("gwapp", "gwenv", "gwhead")})
    kwargs = {"config": config, "events": FakeEvents(), "client_versions": lambda _enforced: {"clientA": V1},
              "client_subjects": dict, "approved_pin": lambda: PIN}
    with pytest.raises(RuntimeError, match="before any hub head"):
        outbox.publish(spoke, appconfig=FakeAppConfig(), **kwargs)
    appconfig = FakeAppConfig()
    outbox.publish(hub, appconfig=appconfig, **kwargs)
    outbox.publish(spoke, appconfig=appconfig, **kwargs)  # the spoke head changes nothing: no second deploy
    (only,) = (GatewayHead.model_validate_json(item) for item in appconfig.hosted["gwhead"])
    assert only.enforced == outbox.enforced_bundle(hub)


def test_hosted_console_fails_closed_without_bundle_configuration():
    assert publisher_from_environment({}) is None
    with pytest.raises(RuntimeError, match="AIGP_CONTROL_BUNDLE_BUCKET"):
        publisher_from_environment({"AIGP_CONSOLE_STATE_TABLE": "table"})
    with pytest.raises(RuntimeError, match="API stage"):
        publisher_from_environment({"AIGP_CONTROL_BUNDLE_BUCKET": "bucket", "AWS_REGION": "us-west-2"})
    publisher = publisher_from_environment({"AIGP_CONTROL_BUNDLE_BUCKET": "bucket", "AWS_REGION": "us-west-2",
                                            "AIGP_CONSOLE_API_BASE_PATH": "/demo"})
    assert publisher._environment == "environment:demo"  # built without any AWS call


def test_head_route_returns_the_authoritative_head(monkeypatch, wired):
    from fastapi.testclient import TestClient

    from aigp_console_api.main import create_app

    monkeypatch.setenv("AIGP_CONSOLE_AUTH_MODE", "development")
    state, _store, _signer, service = wired
    client = TestClient(create_app(state))
    headers = {"X-AIGP-Subject": "operator:test", "X-AIGP-Actions": "*", "X-AIGP-Scopes": "*"}
    assert client.get("/v1/control/bundles/head", params={"scope_ref": HUB}, headers=headers).status_code == 404
    enforce(service, manifest(1))
    response = client.get("/v1/control/bundles/head", params={"scope_ref": HUB}, headers=headers)
    assert response.status_code == 200 and response.json()["version"] == 1


def _hub_catalog():
    from aigp.core.control_catalog import (
        CatalogLevel,
        CiCdBaseline,
        CiGate,
        ControlCatalog,
    )

    return ControlCatalog(
        bundle_ref="placeholder@1", bundle_digest="sha256:" + "0" * 64, level=CatalogLevel.HUB,
        allowed_regions=("us-west-2",), ci_cd=CiCdBaseline(
            ci_required_gates=(CiGate.TESTS,), cd_stages=("dev", "prod"), flow_steps=("preflight", "apply"),
            promotion_approval_required=True, rollback_rule_ref="rollback:v1", retirement_rule_ref="retire:v1"))


def _authoring_client(state, store, signer, authorize_scope=lambda *args: "auth:test", principal=None):
    from fastapi import FastAPI
    from fastapi.testclient import TestClient

    from aigp_console_api.auth import resolve_principal
    from aigp_console_api.control_bundle_routes import control_bundle_router

    publisher = ControlBundlePublisher(store=store, signer=signer, environment="environment:demo",
                                       lookups=SimpleNamespace(describe=lambda arn: None))
    control = ControlService(state, bundle_publisher=publisher)
    app = FastAPI()
    app.include_router(control_bundle_router(state, authorize_scope, control))
    # One principal both authors and activates: the demo's one approver (decision Q7).
    app.dependency_overrides[resolve_principal] = lambda: principal or SimpleNamespace(
        require=lambda *args: "auth:test", identity=SimpleNamespace(subject_key="actor:controller"))
    client = TestClient(app)

    def author(version, **body):
        draft = control.create_draft(manifest(version))
        return client.post(f"/v1/control/drafts/{draft.draft_ref}/catalog",
                           json={"expected_digest": draft.effective_digest, **body})
    return author


def test_a_console_rules_edit_activated_by_one_approver_publishes_a_signed_head_on_the_carried_catalog(wired):
    """T10.8: a hub rules edit posted with no catalog (no repo file) is signed and pinned on the head's catalog."""
    from aigp.core.control_bundle import ControlBundle, KeysStorageRules

    state, store, signer, _service = wired
    author = _authoring_client(state, store, signer)
    loose = ControlBundle(bundle_id="x", version=1, scope_ref="x",
                          keys_storage=KeysStorageRules(customer_managed_keys_required=False))
    assert author(1, catalog=_hub_catalog().model_dump(mode="json"),
                  rules=loose.model_dump(mode="json")).status_code == 200
    first = state.control_bundle_heads[HUB]
    strict = loose.model_copy(update={"denied_iam_actions": ("iam:CreateLoginProfile",)})
    response = author(2, rules=strict.model_dump(mode="json"), reason="Deny console passwords")
    assert response.status_code == 200, response.text
    head, bundle = read_head(state, store, signer)
    assert head.version == 2 and bundle.denied_iam_actions == ("iam:CreateLoginProfile",)
    assert head.catalog.sha256 != first.catalog.sha256  # the carried catalog is re-bound to the new bundle
    assert response.json()["activated_by_ref"] == "actor:controller"


def test_every_publish_writes_its_evidence_receipt_next_to_the_head(wired):
    """T10.8: the receipt (who, why, before and after digest, catalog check) is in S3 and indexed in the DB."""
    from aigp.core.control_bundle import ControlBundle, KeysStorageRules

    state, store, signer, _service = wired
    author = _authoring_client(state, store, signer)
    rules = ControlBundle(bundle_id="x", version=1, scope_ref="x",
                          keys_storage=KeysStorageRules(customer_managed_keys_required=False)).model_dump(mode="json")
    assert author(1, catalog=_hub_catalog().model_dump(mode="json"), rules=rules, reason="Seed").status_code == 200
    first = state.control_bundle_heads[HUB]
    assert author(2, reason="Tighten the hub").status_code == 200
    head = state.control_bundle_heads[HUB]
    receipt = state.evidence[f"control-bundle-receipt:{HUB}:v2"]
    stored = json.loads(store.objects[receipt.attributes["receipt"]["key"]])
    assert stored == {key: value for key, value in receipt.attributes.items() if key != "receipt"}
    assert stored["approver"] == "actor:controller" and stored["reason"] == "Tighten the hub"
    assert (stored["before_digest"], stored["after_digest"]) == (first.bundle_digest, head.bundle_digest)
    assert stored["catalog_checked"] is True and stored["catalog_sha256"] == head.catalog.sha256
    assert state.evidence[f"control-bundle-receipt:{HUB}:v1"].attributes["before_digest"] is None


def test_the_catalog_route_takes_its_decision_from_the_shared_scope_check(wired):
    """Live r3-a 2026-12-10: a hub-scope Controller got 403 scope_denied on a spoke draft because the route re-checked
    the draft scope with principal.require; the decision now comes from authorize_scope (CTL-2 hub covers spoke)."""
    def require(action, scope_ref=None):
        if scope_ref is not None:  # the principal holds only the hub grant, never the draft's own scope
            raise HTTPException(403, {"code": "scope_denied", "message": "resource scope is not permitted"})
        return "auth:action"

    state, store, signer, _service = wired
    principal = SimpleNamespace(require=require, identity=SimpleNamespace(subject_key="actor:controller"))
    author = _authoring_client(state, store, signer, authorize_scope=lambda *args: "auth:hub-grant",
                               principal=principal)
    from aigp.core.control_bundle import ControlBundle, KeysStorageRules

    rules = ControlBundle(bundle_id="x", version=1, scope_ref="x",
                          keys_storage=KeysStorageRules(customer_managed_keys_required=False))
    response = author(1, catalog=_hub_catalog().model_dump(mode="json"), rules=rules.model_dump(mode="json"))
    assert response.status_code == 200, response.text
    assert response.json()["authorization_decision_ref"] == "auth:hub-grant"
