"""Seed onboarding workspace records for tests.

The allocate route is removed (lane 2.F): a registered use-case scope is the only authority. Tests that
exercise the remaining onboarding records (bindings, admissions, compilations, platform entries) still need
those records, so this writes exactly what the removed route wrote, through the service's own commit path.
"""
from __future__ import annotations

import hashlib

from aigp_console_api.onboarding.service import (
    INDEX_SCOPE,
    actor,
    binding_key,
    header,
    invalid,
    new_ref,
)
from aigp_console_api.onboarding_contracts import (
    ApplicationAdmission,
    ApplicationRegistration,
    ApplicationWorkspaceMetadata,
    EnvironmentBinding,
    ScopeBindingIndex,
)
from aigp_console_api.onboarding_repository import Write


def seed_allocation(self, principal, key, envelope):
    """Seed the onboarding workspace records the removed allocate route wrote (tests only; never authority)."""
    self._create(envelope)
    payload = envelope.payload
    scope = payload.organisation_ref
    principal.require("onboarding:allocate", scope)
    if payload.security_domain_ref != principal.identity.security_domain_id:
        raise invalid("Allocation security domain is not permitted.", "action_denied", 403)
    old, _, _ = self._existing(scope, "onboarding:allocate", principal, key, envelope)
    if old:
        return self.replay_result(old, ApplicationRegistration)
    policies = []
    if len(set(payload.environment_refs)) != len(payload.environment_refs):
        raise invalid("Environment references must be unique.")
    selected = set(payload.allocation_policy_refs)
    if selected and len(selected) != len(payload.environment_refs):
        raise invalid("Select exactly one approved allocation policy for every environment.")
    for environment in payload.environment_refs:
        choices = tuple(value for value in self.policies
                        if value.organisation_ref == scope and value.environment == environment
                        and value.security_domain_ref == principal.identity.security_domain_id)
        if not choices:
            raise invalid("An approved allocation policy is required for every environment.",
                          "allocation_policy_unavailable", 503)
        matching = tuple(policy for policy in choices
                         if payload.owner_ref in policy.permitted_owner_refs
                         and payload.source_repository_ref in policy.permitted_repository_refs
                         and payload.data_classification_ref in policy.permitted_data_classification_refs
                         and payload.security_domain_ref == policy.security_domain_ref
                         and (not selected or policy.policy_ref in selected))
        if not matching:
            raise invalid("Allocation does not match the approved ownership/source/domain policy.",
                          "allocation_policy_denied", 403)
        if len(matching) != 1:
            raise invalid("Select one exact approved allocation policy for this environment.",
                          "allocation_policy_ambiguous", 422)
        policy = matching[0]
        policies.append(policy)
    if selected and selected != {policy.policy_ref for policy in policies}:
        raise invalid("Selected policies do not match the requested environment set.")
    fixed_refs = {p.application_ref for p in policies if p.application_ref}
    if len(fixed_refs) > 1:
        raise invalid("Approved environment policies disagree on application ownership.", status=503)
    application_ref = next(iter(fixed_refs)) if fixed_refs else new_ref("application")
    by = actor(principal)
    registration = ApplicationRegistration(
        **header(application_ref, scope, by), application_ref=application_ref,
        **payload.model_dump(exclude={"allocation_policy_refs"}),
    )
    writes = [Write(scope, "application", application_ref, registration)]
    binding_scopes = set()
    for policy in policies:
        binding_scope = policy.scope_ref or new_ref("onboarding-scope")
        if binding_scope in binding_scopes:
            raise invalid("Allocation policies must assign a distinct application/environment scope.",
                          "allocation_scope_conflict", 409)
        binding_scopes.add(binding_scope)
        existing, _ = self.repository.page(binding_scope, "binding", EnvironmentBinding, limit=1)
        if existing:
            raise invalid("The approved allocation scope is already owned.",
                          "allocation_scope_conflict", 409)
        # One deterministic create-only binding key is the atomic ownership
        # claim for a composite scope. Different org/app aliases cannot race
        # into two independently granted bindings in the same partition.
        ref = "environment-binding:" + hashlib.sha256(binding_scope.encode()).hexdigest()
        admission_ref = new_ref("admission")
        binding = EnvironmentBinding(
            **header(ref, binding_scope, by), application_ref=application_ref,
            environment=policy.environment, environment_policy_ref=policy.policy_ref,
            security_domain_ref=policy.security_domain_ref,
            platform_baseline_ref=policy.platform_baseline_ref,
            platform_baseline_version=policy.platform_baseline_version,
            platform_baseline_digest=policy.platform_baseline_digest,
            application_baseline_ref=policy.platform_baseline_ref,
            application_baseline_version=policy.platform_baseline_version,
            application_baseline_digest=policy.platform_baseline_digest,
            source_policy_ref=policy.source_policy_ref, admission_ref=admission_ref,
            workspace_metadata=ApplicationWorkspaceMetadata(
                application_ref=registration.application_ref,
                environment=policy.environment, scope_ref=binding_scope,
                display_name=registration.display_name, use_case_ref=registration.use_case_ref,
                owner_ref=registration.owner_ref,
            ),
        )
        admission = ApplicationAdmission(
            **header(admission_ref, binding_scope, by), application_ref=application_ref,
            environment=policy.environment, policy_ref=policy.policy_ref,
            last_transition_reason="allocation_quarantined",
        )
        index_ref = binding_key(application_ref, policy.environment)
        index = ScopeBindingIndex(
            **header(index_ref, INDEX_SCOPE, by), application_ref=application_ref,
            environment=policy.environment, environment_binding_ref=ref,
            binding_scope_ref=binding_scope,
        )
        writes.extend((Write(binding_scope, "binding", ref, binding),
                       Write(binding_scope, "admission", admission_ref, admission),
                       Write(INDEX_SCOPE, "binding-index", index_ref, index)))
    return self._commit(scope, "onboarding:allocate", principal, key, envelope,
                        tuple(writes), "application", registration)

