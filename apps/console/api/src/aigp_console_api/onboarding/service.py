"""Scoped lifecycle commands and durable acceptance; provider writes live in adapters."""

from __future__ import annotations

import hashlib
import json
import os
import secrets
from datetime import UTC, datetime
from uuid import uuid4

from fastapi import HTTPException

from aigp_console_api.onboarding_contracts import (
    AllocationPolicy,
    ApplicationAdmission,
    ApplicationRegistration,
    ArtifactInventory,
    ArtifactRef,
    CommandResult,
    EnvironmentBinding,
    LifecycleCondition,
    ScopeBindingIndex,
    ServiceProjection,
    VerificationRecord,
    canonical_bytes,
    changed,
    content_digest,
)
from aigp_console_api.onboarding_repository import ScopedCursor, Write, repository_from_environment

INDEX_SCOPE = "onboarding-index:application-environment"


def actor(principal):
    """Return the actor reference for a principal: provider and subject key."""
    return f"principal:{principal.identity.identity_provider}:{principal.identity.subject_key}"


def header(ref, scope, by, *, now=None):
    """Return the ModelHeader fields for a new record created now by the given actor."""
    now = now or datetime.now(UTC)
    return dict(ref=ref, scope_ref=scope, created_at=now, updated_at=now,
                created_by_ref=by, updated_by_ref=by)


def new_ref(kind):
    """Return a new random reference of the given kind."""
    return f"{kind}:{uuid4()}"


def binding_key(application_ref, environment):
    """Return the index key for an application environment's binding."""
    return "binding-index:" + hashlib.sha256(canonical_bytes([application_ref, environment])).hexdigest()


def invalid(message, code="onboarding_invalid", status=422):
    """Return a non-retriable HTTPException with the onboarding error body."""
    return HTTPException(status, {"code": code, "message": message, "retriable": False,
                                  "owning_capability": "onboarding"})


class OnboardingService:
    """Scoped onboarding commands and reads: allocation, bindings, admission and artifacts."""
    def __init__(self, repository, *, console_state=None, policies=(), cursor_key=None):
        self.repository, self.console_state = repository, console_state
        self.policies = tuple(policies)
        self.cursors = ScopedCursor(cursor_key or secrets.token_bytes(32))

    def resolve_scope(self, application_ref, environment, principal, *, action="onboarding:read"):
        # The private exact-key resolver is not a user list or an authority source.
        """Return the application environment's binding after checking the principal may act on it."""
        ref = binding_key(application_ref, environment)
        index = self.repository.get(INDEX_SCOPE, "binding-index", ref, ScopeBindingIndex)
        if index is None:
            raise invalid("Application environment is unavailable.", "resource_unavailable", 404)
        principal.require(action, index.binding_scope_ref)
        binding = self.repository.get(index.binding_scope_ref, "binding",
                                      index.environment_binding_ref, EnvironmentBinding)
        if (binding is None or binding.application_ref != application_ref
                or binding.environment != environment):
            raise invalid("Application environment is unavailable.", "resource_unavailable", 404)
        if (binding.security_domain_ref is not None
                and binding.security_domain_ref != principal.identity.security_domain_id):
            raise invalid("Application security domain is not permitted.", "action_denied", 403)
        return binding

    def record(self, binding, kind, ref, model):
        """Read a record from the binding's scope; refuse when it is absent."""
        record = self.repository.get(binding.scope_ref, kind, ref, model)
        if record is None:
            raise invalid("Record is unavailable in this application environment.",
                          "resource_unavailable", 404)
        return record

    def _command_identity(self, scope, action, principal, key, envelope):
        if (not isinstance(key, str) or not 1 <= len(key) <= 128
                or any(ord(c) < 32 or ord(c) > 126 for c in key)):
            raise invalid("Idempotency-Key must be 1 to 128 printable ASCII characters.")
        by = actor(principal)
        ref = "command:" + hashlib.sha256(canonical_bytes([scope, action, by, key])).hexdigest()
        digest = content_digest(dict(scope=scope, action=action, actor=by,
                                     command=envelope.model_dump(mode="json")))
        return ref, digest

    def _existing(self, scope, action, principal, key, envelope):
        ref, digest = self._command_identity(scope, action, principal, key, envelope)
        old = self.repository.get(scope, "command", ref, CommandResult)
        if old is not None and old.request_digest != digest:
            raise invalid("Idempotency key belongs to different command content.", "idempotency_conflict", 409)
        return old, ref, digest

    def _commit(self, scope, action, principal, key, envelope, writes, result_kind, result,
                *, result_ref=None):
        old, ref, digest = self._existing(scope, action, principal, key, envelope)
        if old is not None:
            raise invalid("Concurrent command completed; retry the identical command.", "command_race", 409)
        response_bytes = canonical_bytes(result)
        result_json, result_artifact = response_bytes.decode(), None
        if len(response_bytes) > 32 * 1024:
            result_artifact = ArtifactRef(
                artifact_ref=new_ref("command-response"), digest=content_digest(result),
                media_type="application/json", size_bytes=len(response_bytes),
                schema_ref="schema:onboarding-command-response", publisher_ref="service:aigp-onboarding",
            )
            self.repository.put_artifact(scope, result_artifact, response_bytes)
            result_json = None
        command = CommandResult(**header(ref, scope, actor(principal)), action=action,
                                actor_ref=actor(principal), request_digest=digest,
                                result_kind=result_kind, result_ref=result_ref or result.ref,
                                result_json=result_json, result_artifact=result_artifact)
        self.repository.transaction((*writes, Write(scope, "command", ref, command)))
        return result

    def replay_result(self, command, model):
        """Return a stored command result, from inline JSON or its artifact."""
        content = (command.result_json.encode() if command.result_json is not None
                   else self.repository.get_artifact(command.scope_ref, command.result_artifact))
        if model is dict:
            from pydantic import TypeAdapter

            return TypeAdapter(dict).validate_json(content)
        return model.model_validate_json(content)

    @staticmethod
    def _create(envelope):
        if envelope.expected_revision != 0 or envelope.subject_ref is not None:
            raise invalid("Create commands require expected_revision 0 and no subject_ref.")

    @staticmethod
    def _expected(envelope, record):
        if envelope.subject_ref != record.ref or envelope.expected_revision != record.revision:
            raise invalid("The subject or revision changed. Reload before continuing.", "revision_conflict", 409)

    def applications(self, principal, scope, *, limit=25, cursor=None):
        """Return one page of applications in a scope."""
        principal.require("onboarding:read", scope)
        if type(limit) is not int or not 1 <= limit <= 100:
            raise invalid("Page size must be between 1 and 100.")
        domain = principal.identity.security_domain_id
        query_digest = content_digest({"kind": "application", "limit": limit, "security_domain": domain})
        after = None if cursor is None else self.cursors.decode(
            cursor, scope=scope, kind="application", filter_digest=query_digest)
        # An organisation grant authorizes only the caller's domain directory.
        # Look ahead for an actual visible row before emitting a continuation;
        # hidden records cannot create observable counts or empty cursor pages.
        visible, examined = [], 0
        while True:
            rows, next_ref = self.repository.page(scope, "application", ApplicationRegistration,
                                                  limit=100, after=after)
            examined += len(rows)
            for row in rows:
                if row.security_domain_ref == domain:
                    visible.append(row)
                    if len(visible) > limit:
                        return {"items": visible[:limit], "next_cursor": self.cursors.encode(
                            scope=scope, kind="application", filter_digest=query_digest,
                            after=visible[limit - 1].ref)}
            if next_ref is None:
                return {"items": visible, "next_cursor": None}
            if examined >= 10_000:
                raise invalid("The authorized directory projection is temporarily unavailable.",
                              "directory_projection_unavailable", 503)
            after = next_ref

    def page(self, principal, scope, kind, model, *, limit=25, cursor=None):
        """Return one page of records of a kind in a scope."""
        principal.require("onboarding:read", scope)
        query_digest = content_digest({"kind": kind, "limit": limit})
        after = None if cursor is None else self.cursors.decode(
            cursor, scope=scope, kind=kind, filter_digest=query_digest)
        records, next_ref = self.repository.page(scope, kind, model, limit=limit, after=after)
        return dict(items=records, next_cursor=None if next_ref is None else self.cursors.encode(
            scope=scope, kind=kind, filter_digest=query_digest, after=next_ref))

    def summary(self, binding):
        """Return the binding summary: admission, conditions and evidence class."""
        admission = self.record(binding, "admission", binding.admission_ref, ApplicationAdmission)
        now = datetime.now(UTC)
        proofs = tuple(self.repository.get(binding.scope_ref, "verification", ref, VerificationRecord)
                       for ref in admission.verification_refs)
        observed, valid_until = None, None
        status, reason, transition = "False", "admission_" + admission.state, admission.updated_at
        if admission.state == "active":
            status, reason = "Unknown", "activation_evidence_unavailable"
            if admission.observed_generation != binding.desired_generation:
                reason, transition = "desired_generation_unobserved", binding.updated_at
            elif proofs and all(proof is not None for proof in proofs):
                observed = min(proof.observed_at for proof in proofs)
                valid_until = min(proof.expires_at for proof in proofs)
                if any(proof.outcome != "passed" for proof in proofs):
                    reason = "activation_evidence_not_passed"
                elif observed > now:
                    reason = "activation_evidence_not_current"
                elif valid_until <= now:
                    reason, transition = "activation_evidence_stale", valid_until
                else:
                    status, reason = "True", "current_activation_verified"
        condition = LifecycleCondition(
            type="OrdinaryTrafficVerified", status=status,
            observed_generation=admission.observed_generation,
            last_transition_time=transition, reason_code=reason,
            observed_at=observed, valid_until=valid_until,
        )
        return dict(binding=binding, admission=admission,
                    conditions=(condition,), evidence_class="configured",
                    ordinary_traffic_verified=status == "True")

    def replace_binding_intent(self, binding, *, actor_ref, changes):
        """Trusted owner port: revision fences writes, generation tracks intent.

        Public descriptors do not set revisions, generations or observed status.
        Allocation/baseline owners call this after their own current authorization.
        """
        desired_fields = {
            "environment_policy_ref", "platform_baseline_ref", "platform_baseline_version",
            "platform_baseline_digest", "application_baseline_ref", "application_baseline_version",
            "application_baseline_digest", "service_allocations", "source_policy_ref",
        }
        if not changes or set(changes) - desired_fields:
            raise invalid("Binding intent accepts only registered owner configuration fields.")
        candidate = EnvironmentBinding.model_validate({
            **binding.model_dump(mode="json"), **changes,
        })
        if all(getattr(candidate, field) == getattr(binding, field) for field in desired_fields):
            return binding
        updated = changed(candidate, actor_ref, desired_generation=binding.desired_generation + 1)
        self.repository.replace(binding.scope_ref, "binding", binding.ref, updated, binding.revision)
        return updated

    def services(self, principal, scope, *, limit=25, cursor=None):
        """Return one page of service projections in a scope."""
        return self.page(principal, scope, "service", ServiceProjection, limit=limit, cursor=cursor)

    def artifact(self, binding, ref, principal):
        """Return an artifact inventory entry after checking read access."""
        principal.require("onboarding:read", binding.scope_ref)
        inventory = self.record(binding, "artifact", ref, ArtifactInventory)
        for action in inventory.required_read_actions:
            principal.require(action, binding.scope_ref)
        return inventory.artifact, self.repository.get_artifact(binding.scope_ref, inventory.artifact)


def service_from_environment(console_state=None):
    """Build the OnboardingService from the Console environment."""
    raw = os.getenv("AIGP_CONSOLE_ONBOARDING_POLICIES_JSON", "[]")
    values = json.loads(raw)
    if not isinstance(values, list):
        raise RuntimeError("Onboarding policies must be a trusted JSON list")
    policies = tuple(AllocationPolicy.model_validate(value) for value in values)
    cursor_secret = os.getenv("AIGP_CONSOLE_ONBOARDING_CURSOR_KEY")
    secret_ref = os.getenv("AIGP_CONSOLE_ONBOARDING_CURSOR_SECRET")
    if secret_ref:
        import boto3

        from aigp.shared.aws import sdk_config
        response = boto3.client("secretsmanager", region_name=os.getenv("AWS_REGION"),
                                config=sdk_config(connect_timeout=3, read_timeout=5)).get_secret_value(
                                    SecretId=secret_ref)
        secret = json.loads(response["SecretString"])
        cursor_secret = secret["cursor_key"]
    service = OnboardingService(repository_from_environment(), console_state=console_state,
                                policies=policies,
                                cursor_key=None if cursor_secret is None else cursor_secret.encode())
    factory = os.getenv("AIGP_CONSOLE_ONBOARDING_FACTORY")
    if factory:
        # Trusted deployment configuration only; never a client field.
        import importlib
        module, separator, attribute = factory.partition(":")
        if not separator:
            raise RuntimeError("Onboarding factory requires a configured module:function")
        getattr(importlib.import_module(module), attribute)(service)
    return service
