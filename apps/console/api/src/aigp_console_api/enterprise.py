"""Enterprise Console gates, nomination and truthful deployment projections.

Universal controls bind owner capability references. Their policy execution
remains the responsibility of the registered owner/adopter, not this Console.
"""
from __future__ import annotations

from types import SimpleNamespace
from uuid import uuid4

from fastapi import HTTPException

from aigp_console_api.contracts import BuildSetupSnapshot, IdempotencyRecord, JobState, utc_now
from aigp_console_api.enterprise_contracts import (
    CandidateAvailability,
    CandidateNomination,
    EnterpriseControls,
    EnterpriseGovernance,
    FleetDeployment,
    GovernanceFence,
)
from aigp_console_api.services import _digest


def governance(state, application_ref: str) -> EnterpriseGovernance:
    """The application's stored governance, or the default from its activation."""
    stored = state.governance.get(application_ref)
    activation = state.activations.get(application_ref)
    if stored:
        return stored.model_copy(update={
            "active_control_profile_ref": activation.profile_ref if activation else None,
            "active_control_profile_digest": activation.digest if activation else None,
        })
    profile = state.profiles.get(activation.profile_ref) if activation else None
    controls = EnterpriseControls.model_validate({
        key: getattr(profile, key) for key in EnterpriseControls.model_fields
    }) if profile else EnterpriseControls()
    return EnterpriseGovernance(
        application_ref=application_ref, version=0, controls=controls,
        digest=_digest({"application_ref": application_ref, "controls": controls.model_dump(mode="json")}),
        active_control_profile_ref=activation.profile_ref if activation else None,
        active_control_profile_digest=activation.digest if activation else None,
        updated_at=activation.activated_at if activation else utc_now(),
        updated_by_ref=activation.activated_by_ref if activation else "console:unconfigured",
    )


def seed_governance(state):
    """Freeze real adopted baseline once; subsequent activations cannot redefine it."""
    from aigp_console_api.work import put_once
    for scope_ref in state.activations:
        if scope_ref in state.scopes and state.scopes[scope_ref].scope_type == "application":
            put_once(state.governance, scope_ref, governance(state, scope_ref))


def save_governance(state, request, actor):
    """Save the application's governance under its fence."""
    from aigp_console_api.work import commit_records
    current = governance(state, request.application_ref)
    fence = governance_fence_record(state, request.application_ref)
    assert_control_change_available(state, request.application_ref)
    if current.version != request.expected_version:
        raise HTTPException(409, "Enterprise controls changed. Reload before saving.")
    digest_values = {"application_ref": request.application_ref, "controls": request.controls.model_dump(mode="json")}
    if current.configuration_digest:
        digest_values["configuration_digest"] = current.configuration_digest
    updated = EnterpriseGovernance(
        application_ref=request.application_ref, version=current.version + 1,
        controls=request.controls,
        digest=_digest(digest_values), configuration_digest=current.configuration_digest,
        active_control_profile_ref=current.active_control_profile_ref,
        active_control_profile_digest=current.active_control_profile_digest,
        updated_at=utc_now(), updated_by_ref=actor,
    )
    commit_records(state, (
        fence,
        ("governance", request.application_ref, updated,
         current.version if request.application_ref in state.governance else None),
    ))
    return updated


def governance_fence_record(state, application_ref):
    """The next fence record of the application's governance."""
    current = state.governance_fences.get(application_ref)
    updated = GovernanceFence(application_ref=application_ref,
                              version=current.version + 1 if current else 0)
    return ("governance_fences", application_ref, updated, current.version if current else None)


def assert_control_change_available(state, application_ref):
    """Refuse a control change while a deployment review is preparing or executing."""
    active_reviews = [review for review in state.deployment_reviews.values()
                      if review.application_ref == application_ref
                      and review.state in {"preparing", "executing"}]
    active_ci = [
        job for job in state.jobs.values()
        if job.kind == "ci" and job.state in {JobState.QUEUED, JobState.RUNNING}
        and (job.scope_ref == application_ref
             or ((system := state.systems.get(job.scope_ref)) is not None
                 and system.application_ref == application_ref))
    ]
    if active_reviews or active_ci:
        raise HTTPException(409, "Wait for in-flight certification or deployment to finish before changing active controls.")


def profile_governance_findings(state, profile, *, application_ref=None):
    # A not-yet-configured application can establish its first real profile.
    """Governance findings of a control profile for its application."""
    application_ref = application_ref or profile.scope_ref
    if application_ref not in state.governance and application_ref not in state.activations:
        return ()
    baseline = governance(state, application_ref)
    findings = []
    for field, expected in baseline.controls.model_dump(mode="python").items():
        actual = getattr(profile, field)
        if isinstance(expected, tuple):
            compliant = set(expected).issubset(actual)
        else:
            compliant = expected is None or actual == expected
        if not compliant:
            findings.append(field)
    return tuple(findings)


def assert_profile_governance(state, profile, *, application_ref=None):
    """Refuse the profile (422) when it has governance findings."""
    findings = profile_governance_findings(state, profile, application_ref=application_ref)
    if findings:
        raise HTTPException(422, {
            "code": "universal_controls_required",
            "message": "Application controls cannot weaken the enterprise baseline.",
            "fields": findings,
        })


def assert_candidate_governance(state, candidate_ref):
    """Refuse a candidate that is missing, archived or unavailable."""
    candidate = state.candidates.get(candidate_ref)
    availability = state.candidate_availability.get(candidate_ref)
    if candidate is None or candidate_ref in state.archives or (availability and availability.archived):
        raise HTTPException(422, "Candidate is unavailable or archived.")
    system = state.candidate_systems.get(candidate_ref) or state.systems.get(candidate.system_ref)
    if system is None or system.digest != candidate.system_digest:
        raise HTTPException(409, "Candidate composition snapshot is unavailable or changed. Recertify.")
    activation = state.activations.get(system.application_ref)
    if not activation or (activation.profile_ref, activation.digest) != (
        candidate.control_profile_ref, candidate.control_profile_digest,
    ):
        raise HTTPException(409, "Candidate Control binding is stale. Recertify against current controls.")
    profile = state.profiles.get(candidate.control_profile_ref)
    if profile is None:
        raise HTTPException(409, "Candidate Control profile is unavailable.")
    assert_profile_governance(state, profile, application_ref=system.application_ref)
    baseline = governance(state, system.application_ref)
    if baseline.configuration_digest and candidate.owner_configuration_digest != baseline.configuration_digest:
        raise HTTPException(409, "Owner configuration changed or was not certified. Recertify the reviewed configuration before nomination or execution.")
    setup = state.build_setups.get(candidate.system_ref)
    if (setup is not None and candidate.build_setup_digest != setup.digest) or (candidate.build_setup_digest is not None and setup is None):
        raise HTTPException(409, "Build setup changed since certification. Recertify before nomination or execution.")
    if setup is not None:
        from aigp_console_api.operations import ci_setup_detail
        ci_setup_detail(state, system)
    if candidate.governance_digest is not None and candidate.governance_digest != baseline.digest:
        raise HTTPException(409, "Enterprise controls changed since certification. Recertify.")
    if candidate.marketplace_lineage_snapshot:  # generated-template lineage can no longer be verified
        raise HTTPException(409, "Certified template/project lineage is unavailable. Recertify.")
    return candidate, system, baseline


_UNSET = object()


def candidate_use_record(state, candidate_ref, *, archive=False, current=_UNSET):
    """The candidate's next availability record."""
    if current is _UNSET:
        current = state.candidate_availability.get(candidate_ref)
    if current and current.archived:
        raise HTTPException(409, "Candidate was archived; it cannot enter a new deployment.")
    updated = CandidateAvailability(
        candidate_ref=candidate_ref, version=current.version + 1 if current else 0,
        archived=archive,
    )
    return ("candidate_availability", candidate_ref, updated, current.version if current else None)


def nominate(state, candidate_ref, target_ref, actor, key):
    """Nominate a candidate for a target, idempotently."""
    from aigp_console_api.work import commit_records
    digest = _digest({"candidate_ref": candidate_ref, "target_ref": target_ref, "actor": actor})
    existing = state.idempotency.get(key)
    if existing:
        if existing.operation != "build.nominate" or existing.request_digest != digest:
            raise HTTPException(409, "Idempotency key belongs to another request.")
        return state.nominations[existing.result_ref]
    candidate, system, baseline = assert_candidate_governance(state, candidate_ref)
    target = state.targets.get(target_ref)
    if not target or target.application_ref != system.application_ref:
        raise HTTPException(422, "Select a configured deployment target for this application.")
    if candidate.state != "certified" or candidate.signature_ref == "signature:local-development:unsigned":
        raise HTTPException(422, "Nomination requires an adopter-signed certified candidate.")
    from aigp_console_api.qualification import release_key
    release = state.release_records.get(release_key(candidate_ref))
    if release is None or release.stage not in {"approved", "deployed"}:  # Control approves before Execute
        raise HTTPException(409, "Control must approve this release before it is nominated.")
    stamp = utc_now()
    nomination = CandidateNomination(
        nomination_ref=f"nomination:{uuid4()}", candidate_ref=candidate_ref, target_ref=target_ref,
        application_ref=system.application_ref, environment=target.environment,
        nominated_by_ref=actor, nominated_at=stamp, governance_digest=baseline.digest,
    )
    commit_records(state, (
        candidate_use_record(state, candidate_ref),
        ("nominations", nomination.nomination_ref, nomination, None),
        ("idempotency", key, IdempotencyRecord(
            idempotency_key=key, operation="build.nominate", request_digest=digest,
            result_ref=nomination.nomination_ref, secondary_ref=candidate_ref, created_at=stamp,
        ), None),
    ))
    return nomination


def certified_setup_snapshot(state, candidate):
    """Project the certified setup, never the system's mutable current editor."""
    snapshot = candidate.build_setup_snapshot
    if snapshot is None and candidate.build_setup_digest is not None:
        for record in state.idempotency.values():
            if record.operation != "build.submit_ci" or record.secondary_ref != candidate.candidate_ref:
                continue
            command = state.worker_documents.get("command:" + record.result_ref)
            if command is None or command.attributes.get("operation") != "aigp.console.ci.requested":
                continue
            detail = command.attributes.get("detail", {})
            if detail.get("system_ref") != candidate.system_ref or detail.get("build_setup_digest") != candidate.build_setup_digest:
                continue
            try:
                snapshot = BuildSetupSnapshot.model_validate(detail["build_setup"])
            except (KeyError, ValueError):
                continue
            break
    if snapshot is None or snapshot.digest != candidate.build_setup_digest or snapshot.system_ref != candidate.system_ref:
        return None
    values = snapshot.model_dump(mode="json", exclude={"version", "digest", "updated_at", "updated_by_ref"})
    return snapshot if _digest(values) == snapshot.digest else None


def fleet(state, *, include_history=False):
    """Historical verified deployments, never an invented runtime heartbeat."""
    state = _read_snapshot(state, (
        "configured_runtime_observations", "runtime_observations", "deployment_reviews",
        "candidates", "candidate_systems", "systems", "targets", "jobs", "evidence", "health", "idempotency", "worker_documents",
    ))
    result = []
    inventory = {**state.configured_runtime_observations, **state.runtime_observations}
    for review in state.deployment_reviews.values():
        if review.state != "verified":
            continue
        candidate = state.candidates.get(review.candidate_ref)
        target = state.targets.get(review.target_ref)
        if not candidate or not target:
            continue
        snapshot = state.candidate_systems.get(candidate.candidate_ref)
        if snapshot is None:
            current = state.systems.get(candidate.system_ref)
            snapshot = current if current and current.digest == candidate.system_digest else None
        job = state.jobs.get(review.job_ref)
        reference = any(
            (evidence := state.evidence.get(ref)) is not None
            and evidence.category == "Post-deployment data path"
            and evidence.producer == "reference-adoption-worker"
            and evidence.outcome == "passed"
            for ref in review.evidence_refs
        )
        result.append(FleetDeployment(
            deployment_ref=review.review_ref, review_ref=review.review_ref,
            candidate_ref=candidate.candidate_ref, release_id=candidate.release_id,
            system_ref=candidate.system_ref, application_ref=review.application_ref,
            environment=review.environment, target_ref=review.target_ref, provider=target.provider,
            agent_refs=tuple(agent.agent_ref for agent in snapshot.agents) if snapshot else (),
            source_revision=candidate.source_revision, system_digest=candidate.system_digest,
            control_profile_ref=candidate.control_profile_ref,
            control_profile_digest=candidate.control_profile_digest,
            deployed_by_ref=job.requested_by_ref if job else review.requested_by_ref,
            verified_at=review.updated_at, evidence_refs=review.evidence_refs,
            runtime_status="reference-deployed" if reference else "unknown",
            lineage_refs=(candidate.candidate_ref, review.review_ref, review.job_ref, review.journey_ref),
            setup_snapshot=snapshot,
            delivery_setup_snapshot=certified_setup_snapshot(state, candidate),
            marketplace_lineage_snapshot=candidate.marketplace_lineage_snapshot,
        ))
    result.sort(key=lambda item: item.verified_at, reverse=True)
    current_targets = set()
    projected = []
    for item in result:
        key = (item.application_ref, item.environment, item.target_ref)
        status = "superseded" if key in current_targets else "current"
        current_targets.add(key)
        if status == "superseded" and not include_history:
            continue
        execution_job = state.jobs.get(item.lineage_refs[2])
        observation_start = execution_job.created_at if execution_job else item.verified_at
        matching_health = sorted(
            (health for health in state.health.values()
             if (health.scope_ref, health.application_ref, health.candidate_ref, health.target_ref, health.deployment_ref)
             == (item.environment, item.application_ref, item.candidate_ref, item.target_ref, item.deployment_ref)
             and health.observed_at >= observation_start),
            key=lambda health: health.observed_at, reverse=True,
        )
        health = matching_health[0] if matching_health and status == "current" else None
        observations = sorted(
            (observation for observation in inventory.values()
             if observation.candidate_ref == item.candidate_ref
             and (observation.deployment_ref is None or observation.deployment_ref == item.deployment_ref)
             and observation.target_ref == item.target_ref
             and observation.application_ref == item.application_ref
             and observation.environment == item.environment
             and (item.setup_snapshot is None
                  or set(observation.agent_refs).issubset(item.agent_refs))),
            key=lambda observation: observation.observed_at, reverse=True,
        )
        observation = observations[0] if observations and status == "current" else None
        stamp = utc_now()
        fresh = (observation is not None
                 and item.verified_at <= observation.observed_at <= stamp < observation.expires_at)
        updated = {
            "deployment_status": status,
            "runtime_status": item.runtime_status if status == "current" else "unknown",
            "health_status": ("unknown" if health.observed_at > stamp else "stale" if health.expires_at <= stamp else health.status) if health else "unknown",
            "health_observed_at": health.observed_at if health else None,
            "freshness_seconds": max(0, int((utc_now() - health.observed_at).total_seconds())) if health else None,
        }
        if observation:
            updated.update(
                runtime_status=observation.runtime_status if fresh else "unknown",
                telemetry_status="fresh" if fresh else "stale",
                runtime_owner_ref=observation.owner_ref, runtime_location_ref=observation.location_ref,
                runtime_observed_at=observation.observed_at, runtime_expires_at=observation.expires_at,
                runtime_observation_ref=observation.observation_ref, runtime_source=observation.source,
                runtime_agent_refs=observation.agent_refs, runtime_evidence_refs=observation.evidence_refs,
            )
        projected.append(item.model_copy(update=updated))
    return projected


def _read_snapshot(state, names):
    """Read each remote collection once; classification performs no I/O."""
    return SimpleNamespace(**{
        name: dict(getattr(state, name).items()) for name in names
    })


def session_visibility(actions):
    """Persona roles and visible sections for the session's actions."""
    all_actions = "*" in actions
    admin = all_actions or "governance:manage" in actions or "control:activate" in actions
    builder = all_actions or "build:edit" in actions
    operator = all_actions or any(action in actions for action in (
        "execute:prepare", "execute:approve", "execute:promote",
    ))
    # The Owner (platform) persona (CON-3): users, personas, spokes and Console settings.
    identity_admin = all_actions or "identity:manage" in actions or "settings:manage" in actions
    # The super user (console-superuser): the Owner's actions plus every plane's reads.
    superuser = all_actions or (identity_admin and all(action in actions for action in (
        "control:read", "build:read", "execute:read", "fleet:read")))
    roles = tuple(name for name, enabled in (
        ("identity-admin", identity_admin), ("admin", admin), ("builder", builder), ("operator", operator),
        ("superuser", superuser),
    ) if enabled)
    sections = ["overview"] if actions else []
    if all_actions or "releases:read" in actions or "build:read" in actions:
        sections.append("releases")
    if admin:
        sections.append("control")
    if builder:
        sections.append("build")
    if operator:
        sections.append("execute")
    if all_actions or "fleet:read" in actions or "execute:read" in actions:
        sections.append("fleet")
    return roles, tuple(sections)
