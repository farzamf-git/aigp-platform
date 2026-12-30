"""Scope authorization helpers shared by the Console route modules."""

from __future__ import annotations

import os
from types import SimpleNamespace
from typing import Annotated

from fastapi import Depends, HTTPException

from aigp_console_api.auth import (
    ConsolePrincipal,
    _json_mapping,
    development_auth,
    resolve_principal,
)
from aigp_console_api.use_case_registry import (
    pending_build_permitted,
    pending_record,
    pending_spoke_scope,
)

Principal = Annotated[ConsolePrincipal, Depends(resolve_principal)]


def scope_access(state, onboarding) -> SimpleNamespace:
    # The helpers close over one state and onboarding service, exactly as in create_app.
    """The scope authorization helpers over one state and onboarding service."""
    def authorize_scope(principal, action, scope_ref, scope_cache=None, decision_cache=None,
                        binding_cache=None):  # binding_cache: unused, kept for callers
        """One permission per use case: only a registered scope in the caller's security domain is authorized."""
        # Native routes name a use case by use_case_ref; its one grant is the record's application scope. They name
        # the hub "hub" (the hub's settings and audit chain); its grant is the Control hub scope (ControlHubScopeRef,
        # AIGP_GUARDRAILS, as control_set_routes reads it). Unconfigured: "hub" stays unregistered (refused).
        if scope_ref == "hub":
            scope_ref = os.environ.get("AIGP_GUARDRAILS", "").strip() or scope_ref
        record = state.use_cases.get(scope_ref.removeprefix("use-case:")) if scope_ref.startswith("use-case:") else None
        # A pending record (no approved head yet) grants its drafter the build actions only, through its own groups
        # (use_case_registry.pending_build_permitted); every other action on it stays refused below (no scope).
        # Item 23: a helper agent names the pending use case by its application ref (registry_search); same rule.
        if record is None and scope_ref.startswith(("use-case:", "application:")) and pending_build_permitted(
                state, principal, action, "use-case:" + scope_ref.split(":", 1)[1],
                _json_mapping("AIGP_CONSOLE_ROLE_ACTIONS"),
                check_domain=not development_auth()):
            return principal.require(action)
        # Candidate reviews read a pending record (its live settings, the evidence_review agent) on the record's
        # spoke scope, as the combined approval checks it (native_routes.allow_review): control:read only. Any other
        # action, an approved record, or a spoke outside the caller's domain falls through and stays refused.
        if action == "control:read" and record is None and scope_ref.startswith(("use-case:", "application:")):
            pending = pending_record(state, "use-case:" + scope_ref.split(":", 1)[1])
            spoke = pending_spoke_scope(state, pending, principal, check_domain=not development_auth()) \
                if pending is not None and scope_ref in (pending.use_case.use_case_ref,
                                                         pending.use_case.application_ref) else None
            if spoke is not None:
                return authorize_scope(principal, action, spoke, scope_cache, decision_cache)
        if record is not None and record.use_case.use_case_ref == scope_ref:
            scope_ref = record.use_case.application_ref
        key = (action, scope_ref)
        if decision_cache is not None and key in decision_cache:
            cached = decision_cache[key]
            if isinstance(cached, HTTPException):
                raise cached
            return cached
        try:
            scope = (scope_cache if scope_cache is not None else state.scopes).get(scope_ref)
            try:
                try:
                    decision = principal.require(action, scope_ref)
                except HTTPException as stale:
                    # Another instance may have approved the record since this one's cached read: re-read once.
                    # The fresh principal decides here and in the hub/parent rules below (a refusal falls through).
                    if stale.status_code != 403 or principal.regrant is None:
                        raise
                    principal = principal.regrant()
                    decision = principal.require(action, scope_ref)
            except HTTPException as denied:
                # CTL-2: a spoke is governed from its hub (create and delete check the hub scope), so a grant of the
                # recorded hub scope covers the spoke scope. A use case's environment scope is covered by the one
                # use-case grant (its registered parent application scope). Nothing else inherits.
                hub = next((spoke.hub_scope_ref for spoke in state.spokes.values() if spoke.scope_ref == scope_ref),
                           None)
                scopes = scope_cache if scope_cache is not None else state.scopes
                parent = scope.parent_ref if scope is not None and scope.environment is not None else None
                if parent is not None and getattr(scopes.get(parent), "scope_type", None) != "application":
                    parent = None
                if denied.status_code != 403 or (hub or parent) is None:
                    raise
                decision = principal.require(action, hub or parent)
            # Unregistered scopes (formerly onboarding allocations) are never authority; fail closed.
            if not development_auth() and (scope is None
                                           or scope.security_domain_ref != principal.identity.security_domain_id):
                raise HTTPException(403, "Resource security domain is not permitted.")
        except HTTPException as error:
            if decision_cache is not None and error.status_code == 403:
                decision_cache[key] = error
            raise
        if decision_cache is not None:
            decision_cache[key] = decision
        return decision

    def authorize_selected_scope_pair(principal, action, application_ref, environment, binding_cache=None):
        """Both selected scopes must be registered and authorized."""
        for scope_ref in (application_ref, environment):
            if scope_ref is not None:
                authorize_scope(principal, action, scope_ref)

    def permitted_scope(principal, action, scope_ref, *, binding_cache=None):
        try:
            authorize_scope(principal, action, scope_ref, binding_cache=binding_cache)
        except HTTPException as error:
            if error.status_code != 403:
                raise
            return False
        return True

    def authorize_job(principal, job, action=None, snapshot=None, decision_cache=None):
        records = snapshot or state
        scopes = snapshot.scopes if snapshot is not None else None
        def allowed(action, ref):
            return authorize_scope(principal, action, ref, scopes, decision_cache)
        if job.kind.startswith("deployment-"):
            matching = [review for review in records.deployment_reviews.values()
                        if review.journey_ref == job.journey_ref]
            if not matching:
                raise HTTPException(403, "Deployment job has no authorized review binding.")
            read = action or ("execute:read" if "execute:read" in principal.actions or "*" in principal.actions
                              else "fleet:read")
            for review in matching:
                allowed(read, review.environment)
                allowed(read, review.application_ref)
            return
        if ("build:read" not in principal.actions and "*" not in principal.actions
                and "fleet:read" in principal.actions and job.kind == "ci"):
            candidates = [record.secondary_ref for record in records.idempotency.values()
                          if record.operation == "build.submit_ci" and record.result_ref == job.job_ref]
            lineage = [review for review in records.deployment_reviews.values()
                       if review.state == "verified" and review.candidate_ref in candidates]
            if not lineage and "execute:read" in principal.actions:
                lineage = [nomination for nomination in records.nominations.values()
                           if nomination.candidate_ref in candidates]
            if lineage:
                for review in lineage:
                    allowed(action or "fleet:read", review.application_ref)
                    allowed(action or "fleet:read", review.environment)
                return
        system = records.systems.get(job.scope_ref)
        scope_ref = system.application_ref if system else job.scope_ref
        allowed(action or "build:read", scope_ref)

    def read_action(principal, *choices):
        for action in choices:
            if action in principal.actions or "*" in principal.actions:
                return action
        principal.require(choices[0])

    def authorized_applications(principal, action):
        return {scope.safe_ref for scope in state.scopes.values()
                if scope.scope_type == "application"
                and permitted_scope(principal, action, scope.safe_ref)}

    def registered_workspace(principal, application_ref, environment, actions):
        """Resolve a selected registered use-case environment scope and its one workspace record.

        Authority is the registered scope (authorize_scope: the use-case grant, its security domain); the
        onboarding record under that scope is metadata only. Not an environment scope: None (ordinary path).
        """
        from aigp_console_api.onboarding_contracts import EnvironmentBinding
        scope = state.scopes.get(application_ref) if application_ref and environment else None
        parent = state.scopes.get(scope.parent_ref) if scope is not None and scope.parent_ref else None
        if scope is None or scope.environment is None or getattr(parent, "scope_type", None) != "application":
            return None  # not a use-case environment scope: the ordinary path
        if not any(permitted_scope(principal, action, application_ref) for action in actions):
            raise HTTPException(403, "The selected workspace requires an authorized use-case scope.")
        if scope.environment != environment:
            raise HTTPException(404, "The selected application environment is unavailable.")
        bindings = onboarding.repository.list(application_ref, "binding", EnvironmentBinding, limit=2)
        if not bindings:
            return None  # no workspace record: the ordinary registered-scope path
        matches = [binding for binding in bindings if binding.scope_ref == application_ref
                   and binding.environment == environment and binding.application_ref == scope.parent_ref]
        if len(matches) != 1:
            raise HTTPException(404, "The selected application environment is unavailable.")
        binding = matches[0]
        if binding.security_domain_ref and binding.security_domain_ref != principal.identity.security_domain_id:
            raise HTTPException(403, "The selected workspace requires an authorized security domain.")
        return binding

    def workspace_permission(binding):
        """Per-action authority on a resolved workspace: the registered scope's own check, nothing wider."""
        return lambda principal, action, scope: permitted_scope(principal, action, scope)

    return SimpleNamespace(
        authorize_scope=authorize_scope,
        authorize_selected_scope_pair=authorize_selected_scope_pair, permitted_scope=permitted_scope,
        authorize_job=authorize_job, read_action=read_action,
        authorized_applications=authorized_applications, registered_workspace=registered_workspace,
        workspace_permission=workspace_permission)
