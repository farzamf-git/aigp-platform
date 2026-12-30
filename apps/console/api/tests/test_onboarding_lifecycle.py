"""State, authority and recovery tests; all provider outcomes here are controlled."""

from __future__ import annotations

import asyncio
import hashlib
from concurrent.futures import ThreadPoolExecutor

import pytest
from fastapi import HTTPException
from fastapi.testclient import TestClient
from pydantic import ValidationError

from aigp_console_api.auth import DevelopmentPrincipalResolver
from aigp_console_api.onboarding.service import OnboardingService, header
from aigp_console_api.onboarding_contracts import (
    AllocationPayload,
    AllocationPolicy,
    ArtifactRef,
    MutationEnvelope,
)
from aigp_console_api.onboarding_repository import (
    DynamoOnboardingRepository,
    MemoryOnboardingRepository,
    ScopedCursor,
    Write,
)
from apps.console.api.tests.support.onboarding_seed import seed_allocation

SCOPE = "application-environment:controlled"
DIGEST = "sha256:" + "1" * 64


def principal(actions="*", scopes="*", subject="controlled-operator"):
    """A development principal with the given actions, scopes and subject."""
    return asyncio.run(DevelopmentPrincipalResolver()(actions=actions, scopes=scopes, subject=subject))


def envelope(model, payload, *, revision=0, subject=None):
    """A versioned mutation envelope around the payload."""
    return MutationEnvelope[model](schema_version="aigp.onboarding.v1",
                                  expected_revision=revision, subject_ref=subject, payload=payload)


def policy():
    """The allocation policy for the controlled organisation."""
    return AllocationPolicy(
        policy_ref="policy:controlled", organisation_ref="organisation:controlled",
        environment="environment:controlled", security_domain_ref="security-domain:local",
        permitted_owner_refs=("owner:controlled",), permitted_repository_refs=("repository:controlled",),
        permitted_data_classification_refs=("classification:synthetic",),
        platform_baseline_ref="control:controlled", platform_baseline_version=1,
        platform_baseline_digest=DIGEST, source_policy_ref="source-policy:controlled",
        application_ref="application:controlled", scope_ref=SCOPE,
    )


def allocation():
    """An allocation request for the controlled application."""
    return envelope(AllocationPayload, dict(
        organisation_ref="organisation:controlled", display_name="Controlled application",
        use_case_ref="use-case:controlled", owner_ref="owner:controlled",
        security_domain_ref="security-domain:local", data_classification_ref="classification:synthetic",
        source_repository_ref="repository:controlled", environment_refs=("environment:controlled",),
    ))


def fixture_service():
    """An onboarding service with one allocated application, its repository, user and binding."""
    repo = MemoryOnboardingRepository()
    service = OnboardingService(repo, policies=(policy(),))
    user = principal()
    application = seed_allocation(service, user, "allocate-1", allocation())
    binding = service.resolve_scope(application.application_ref, "environment:controlled", user)
    return service, repo, user, binding


@pytest.mark.parametrize("value", [True, "1", 1.0, -1])
def test_new_revision_does_not_coerce_policy(value):
    with pytest.raises(ValidationError):
        envelope(AllocationPayload, allocation().payload, revision=value)


def test_atomic_conditional_race_commits_one_command():
    service, repo, user, binding = fixture_service()
    original = binding
    from aigp_console_api.onboarding_contracts import changed
    def update(index):
        try:
            updated = changed(original, "actor:controlled", source_policy_ref=f"policy:{index}")
            repo.transaction((Write(SCOPE, "binding", original.ref, updated, original.revision),))
            return True
        except HTTPException:
            return False
    with ThreadPoolExecutor(max_workers=2) as pool:
        assert sum(pool.map(update, (1, 2))) == 1
    assert repo.get(SCOPE, "binding", original.ref, type(original)).revision == 2


def test_scoped_cursor_rejects_foreign_scope_filter_and_tamper():
    cursor = ScopedCursor(b"controlled-signing-key-that-is-long-enough")
    token = cursor.encode(scope=SCOPE, kind="draft", filter_digest=DIGEST, after="draft:2")
    assert cursor.decode(token, scope=SCOPE, kind="draft", filter_digest=DIGEST) == "draft:2"
    for kwargs in [dict(scope="foreign", kind="draft", filter_digest=DIGEST),
                   dict(scope=SCOPE, kind="plan", filter_digest=DIGEST)]:
        with pytest.raises(HTTPException):
            cursor.decode(token, **kwargs)
    with pytest.raises(HTTPException):
        cursor.decode(token[:-2] + "AB", scope=SCOPE, kind="draft", filter_digest=DIGEST)


def test_real_dynamo_adapter_uses_exact_scoped_keys_and_atomic_conditions():
    class Client:
        def transact_write_items(self, **kwargs):
            self.transaction = kwargs
        def get_item(self, **kwargs):
            self.get = kwargs
            return {}
        def query(self, **kwargs):
            self.query_request = kwargs
            return {"Items": []}
    client = Client()
    repo = DynamoOnboardingRepository("controlled-table", client=client)
    _, _, _, binding = fixture_service()
    repo.transaction((Write(SCOPE, "binding", binding.ref, binding, 1),))
    put = client.transaction["TransactItems"][0]["Put"]
    assert put["ConditionExpression"] == "#revision = :expected"
    assert put["ExpressionAttributeValues"][":expected"] == {"N": "1"}
    assert put["Item"]["pk"]["S"].startswith("ONBOARDING#")
    repo.get(SCOPE, "binding", binding.ref, type(binding))
    repo.page(SCOPE, "binding", type(binding), limit=25)
    assert client.get["ConsistentRead"] is True
    assert "FilterExpression" not in client.query_request


def test_generation_changes_only_when_trusted_desired_binding_changes():
    service, repo, user, binding = fixture_service()
    unchanged = service.replace_binding_intent(
        binding, actor_ref="owner:controlled", changes={"source_policy_ref": binding.source_policy_ref})
    assert unchanged == binding
    with pytest.raises(HTTPException):
        service.replace_binding_intent(binding, actor_ref="owner:controlled",
                                       changes={"desired_generation": 99})
    with pytest.raises(HTTPException):
        service.replace_binding_intent(binding, actor_ref="owner:controlled",
                                       changes={"application_ref": "application:foreign"})


def test_dynamo_large_metadata_is_artifact_backed_and_verified_on_read():
    from aigp_console_api.onboarding_contracts import CommandResult

    class Artifacts:
        def __init__(self):
            self.contents = {}
        def put(self, scope, artifact, content):
            self.contents[(scope, artifact.artifact_ref)] = content
        def get(self, scope, artifact):
            return self.contents[(scope, artifact.artifact_ref)]

    class Client:
        def transact_write_items(self, **kwargs):
            self.item = kwargs["TransactItems"][0]["Put"]["Item"]
        def get_item(self, **kwargs):
            return {"Item": self.item}
        def query(self, **kwargs):
            return {"Items": [self.item]}

    store, client = Artifacts(), Client()
    repo = DynamoOnboardingRepository("controlled-table", client=client, artifact_store=store)
    result = CommandResult(
        **header("command:large", SCOPE, "controlled"), action="controlled:read",
        actor_ref="controlled", request_digest=DIGEST, result_kind="large",
        result_ref="controlled:result", result_json='{"value":"' + "x" * (32 * 1024 - 20) + '"}')
    repo.insert(SCOPE, "command", result.ref, result)
    assert "record_artifact" in client.item and "document" not in client.item
    assert repo.get(SCOPE, "command", result.ref, CommandResult) == result
    assert repo.page(SCOPE, "command", CommandResult)[0] == [result]
    artifact = ArtifactRef.model_validate_json(client.item["record_artifact"]["S"])
    store.contents[(SCOPE, artifact.artifact_ref)] = b"tampered"
    with pytest.raises(HTTPException) as error:
        repo.get(SCOPE, "command", result.ref, CommandResult)
    assert error.value.status_code == 409


def test_dynamo_throttling_is_unavailable_and_conditional_failure_is_conflict():
    class NativeFailure(Exception):
        def __init__(self, reasons):
            self.response = {"Error": {"Code": "TransactionCanceledException"},
                             "CancellationReasons": reasons}

    class Client:
        def __init__(self, reasons):
            self.reasons = reasons
        def transact_write_items(self, **kwargs):
            raise NativeFailure(self.reasons)

    _, _, _, binding = fixture_service()
    for reason, expected in (("ProvisionedThroughputExceeded", 503), ("ConditionalCheckFailed", 409)):
        repo = DynamoOnboardingRepository("controlled-table", client=Client([{"Code": reason}]))
        with pytest.raises(HTTPException) as error:
            repo.replace(SCOPE, "binding", binding.ref, binding, binding.revision)
        assert error.value.status_code == expected


def test_artifact_creation_preserves_trusted_bucket_encryption_and_immutable_write():
    from aigp_console_api.onboarding_repository import S3OnboardingArtifactStore

    class Client:
        def put_object(self, **kwargs):
            self.request = kwargs

    content = b'{"controlled":true}'
    artifact = ArtifactRef(
        artifact_ref="artifact:encrypted", digest="sha256:" + hashlib.sha256(content).hexdigest(),
        media_type="application/json", size_bytes=len(content), schema_ref="schema:controlled",
        publisher_ref="publisher:controlled",
    )
    client = Client()
    store = S3OnboardingArtifactStore("controlled-cmk-default-bucket", client=client)
    store.put(SCOPE, artifact, content)
    assert client.request["IfNoneMatch"] == "*"
    assert client.request["Bucket"] == "controlled-cmk-default-bucket"
    assert client.request["Key"] == store.key(SCOPE, artifact)
    assert client.request["Metadata"]["sha256"] == artifact.digest.removeprefix("sha256:")
    assert "ServerSideEncryption" not in client.request and "SSEKMSKeyId" not in client.request
    assert store.key("scope:other", artifact) != client.request["Key"]
    with pytest.raises(HTTPException):
        store.put(SCOPE, artifact, b"tampered")
    assert client.request["Body"] == content


def test_generation_and_status_are_server_owned_in_allocation_envelope():
    raw = allocation().model_dump(mode="json")
    raw["payload"]["desired_generation"] = 9
    raw["payload"]["observed_generation"] = 9
    raw["payload"]["state"] = "active"
    with pytest.raises(ValidationError):
        MutationEnvelope[AllocationPayload].model_validate(raw)


def test_wildcard_actions_do_not_override_trusted_security_domain():
    from dataclasses import replace

    service, repo, user, binding = fixture_service()
    foreign = replace(user, identity=user.identity.model_copy(
        update={"security_domain_id": "security-domain:foreign"}))
    with pytest.raises(HTTPException) as error:
        service.resolve_scope(binding.application_ref, binding.environment, foreign)
    assert error.value.status_code == 403
    with pytest.raises(HTTPException):
        seed_allocation(service, foreign, "foreign-allocation", allocation())


def test_fixed_scope_policy_cannot_reuse_a_legacy_binding_key():
    from aigp_console_api.onboarding_contracts import EnvironmentBinding

    service, original, user, binding = fixture_service()
    legacy_repo = MemoryOnboardingRepository()
    legacy_ref = "environment-binding:legacy-random-uuid"
    legacy = binding.model_copy(update={"ref": legacy_ref})
    legacy_repo.insert(SCOPE, "binding", legacy_ref, legacy)
    fresh_service = OnboardingService(legacy_repo, policies=(policy(),))
    with pytest.raises(HTTPException) as rejected:
        seed_allocation(fresh_service, user, "legacy-scope-reuse", allocation())
    assert rejected.value.detail["code"] == "allocation_scope_conflict"
    assert legacy_repo.list(SCOPE, "binding", EnvironmentBinding) == [legacy]


def test_identity_admin_loads_an_empty_scope_list_without_application_read(monkeypatch):
    from dataclasses import replace

    from aigp_console_api.auth import resolve_principal
    from aigp_console_api.main import create_app
    from aigp_console_api.onboarding import service as service_module
    from aigp_console_api.state import ConsoleState

    service, repo, user, binding = fixture_service()
    monkeypatch.setattr(service_module, "service_from_environment", lambda state: service)
    app = create_app(ConsoleState())
    identity_admin = replace(user, actions=frozenset({"identity:read", "identity:manage", "settings:read"}),
                             scope_refs=frozenset({SCOPE}), action_scope_refs={})
    app.dependency_overrides[resolve_principal] = lambda: identity_admin
    client = TestClient(app)
    assert client.get("/v1/scopes").status_code == 200
    assert client.get("/v1/scopes").json() == []
    app.dependency_overrides[resolve_principal] = lambda: replace(identity_admin, actions=frozenset({"retention:manage"}))
    assert client.get("/v1/scopes").status_code == 403
