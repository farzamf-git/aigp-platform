"""Durable Console commands and adopter-owned worker ports, independent of providers."""
from __future__ import annotations

import importlib
import os
from collections.abc import Mapping, MutableMapping
from copy import deepcopy
from typing import Any, Protocol
from uuid import uuid4

from fastapi import HTTPException

from aigp_console_api.contracts import (
    ConsoleEvent,
    ConsoleJob,
    EvidenceProjection,
    JobState,
    ReleaseCandidate,
    utc_now,
)
from aigp_console_api.state import ConsoleState


def put_once(mapping: MutableMapping, key: str, value: Any) -> bool:
    """Write the value only if the key is absent; return whether it was written."""
    conditional = getattr(mapping, 'put_if_absent', None)
    if conditional:
        return conditional(key, value)
    if key in mapping:
        return False
    mapping[key] = value
    return True


def replace_version(mapping: MutableMapping, key: str, value: Any, expected: int) -> None:
    """Replace the value only at the expected version (409 otherwise)."""
    conditional = getattr(mapping, 'put_if_version', None)
    if conditional:
        if not conditional(key, value, expected_version=expected):
            raise HTTPException(409, 'This operation changed. Reload before continuing.')
    else:
        if mapping[key].version != expected:
            raise HTTPException(409, 'This operation changed. Reload before continuing.')
        mapping[key] = value


def commit_records(state: ConsoleState, records: tuple) -> None:
    """Commit the command, its first event, and idempotency result together."""
    with state.lock:
        if state.persist_transaction:
            state.persist_transaction(records)
            return
        for field_name, key, _value, expected in records:
            current = getattr(state, field_name).get(key)
            if (expected is None and current is not None) or (
                expected is not None and (current is None or document_version(current) != expected)
            ):
                raise HTTPException(409, "Concurrent command changed. Retry with the same idempotency key.")
        for field_name, key, value, _expected in records:
            getattr(state, field_name)[key] = value


def document_version(value):
    """The value's revision or version, 0 if it has none."""
    return getattr(value, "revision", getattr(value, "version", 0))


def initial_events(job: ConsoleJob, message: str) -> list[ConsoleEvent]:
    """The first event of a new job."""
    return [ConsoleEvent(sequence=1, job_ref=job.job_ref, event_type="job.queued",
                         observed_at=job.created_at, message=message)]


def command_record(job: ConsoleJob, operation: str, detail: Mapping):
    """The command document a worker claims."""
    from aigp_console_api.contracts import WorkerDocument

    ref = "command:" + job.job_ref
    return ("worker_documents", ref, WorkerDocument(
        document_ref=ref, attributes={"operation": operation, "detail": dict(detail)}), None)


def load_extension(name: str):
    """Load the function a module:function environment reference names."""
    reference = os.getenv(name, '')
    module, separator, function = reference.partition(':')
    if not separator or not module or not function:
        raise RuntimeError(f'{name} requires an adopter module:function factory')
    factory = getattr(importlib.import_module(module), function)
    return factory()


class WorkerAdapter(Protocol):
    """The adopter worker that certifies a CI build (the Console never deploys)."""
    def certify(self, state: ConsoleState, job: ConsoleJob, detail: Mapping) -> ReleaseCandidate:
        """Certify the job's build as a release candidate."""


def record_event(state: ConsoleState, job: ConsoleJob, message: str, evidence_ref: str | None = None) -> None:
    """Append the next event to the job."""
    events = state.job_events.get(job.job_ref, [])
    state.job_events[job.job_ref] = [*events, ConsoleEvent(
        sequence=len(events) + 1, job_ref=job.job_ref, event_type=f'job.{job.state.value}',
        observed_at=utc_now(), message=message, evidence_ref=evidence_ref,
    )]


class ConsoleWorker:
    """Claim once; unknown running outcomes require reconciliation instead of replay."""
    def __init__(self, state: ConsoleState, adapter: WorkerAdapter):
        self.state, self.adapter = state, adapter

    def handle(self, operation: str, detail: Mapping):
        """Handle one worker operation for its job."""
        job = self.state.jobs.get(str(detail['job_ref']))
        if job is None:
            raise RuntimeError('Command projection is not yet available; retry delivery')
        if job.state in {JobState.SUCCEEDED, JobState.FAILED, JobState.CANCELLED}:
            return
        command = self.state.worker_documents.get("command:" + job.job_ref)
        if command is None or command.attributes != {"operation": operation, "detail": dict(detail)}:
            raise ValueError("Worker payload does not match the durable command")
        if job.state is JobState.RUNNING:
            raise RuntimeError('Previously started job requires reconciliation; do not replay provider mutation')
        running = job.model_copy(update={'state': JobState.RUNNING, 'version': job.version + 1, 'updated_at': utc_now(), 'progress': 10})
        replace_version(self.state.jobs, job.job_ref, running, job.version)
        record_event(self.state, running, 'Worker started and claimed the command.')
        try:
            if operation == 'aigp.console.ci.requested':
                from aigp_console_api.enterprise import assert_profile_governance, governance
                manifest = self.state.systems.get(detail["system_ref"])
                if manifest is None:
                    raise ValueError("CI composition is unavailable")
                profile = self.state.profiles[detail["control_profile_ref"]]
                assert_profile_governance(self.state, profile, application_ref=manifest.application_ref)
                baseline = governance(self.state, manifest.application_ref)
                if detail.get("governance_digest") is not None and detail["governance_digest"] != baseline.digest:
                    raise ValueError("Enterprise controls changed after CI submission")
                if detail.get("build_setup_digest") is not None:
                    current_setup = self.state.build_setups.get(manifest.system_ref)
                    if current_setup is None or current_setup.digest != detail["build_setup_digest"]:
                        raise ValueError("Build setup changed after CI submission")
                candidate = self.adapter.certify(self.state, running, detail)
                candidate = finalize_certification(self.state, running, detail, candidate)
                refs, outcome = candidate.evidence_refs, 'certified'
            else:
                raise ValueError('No worker owns this operation')
            completed = running.model_copy(update={'state': JobState.SUCCEEDED, 'version': running.version + 1,
                'progress': 100, 'terminal_outcome': outcome, 'evidence_refs': refs, 'updated_at': utc_now()})
            replace_version(self.state.jobs, job.job_ref, completed, running.version)
            record_event(self.state, completed, f'Worker completed: {outcome}.', refs[-1] if refs else None)
        except Exception as error:
            failure_ref = f"evidence:worker-failure:{uuid4()}"
            self.state.evidence[failure_ref] = EvidenceProjection(
                evidence_ref=failure_ref, journey_ref=job.journey_ref, category="Required worker checks",
                outcome="failed", producer="console-worker", observed_at=utc_now(),
                attributes={"operation": operation, "reason_code": "ADOPTER_CHECK_FAILED",
                            "error_type": type(error).__name__,
                            "guidance": "Check the adoption's supported composition and bindings. Reconcile provider state before retrying an execution."},
            )
            failed_job = running.model_copy(update={'state': JobState.FAILED, 'version': running.version + 1,
                'progress': 100, 'terminal_outcome': 'failed', 'updated_at': utc_now(),
                'evidence_refs': (*running.evidence_refs, failure_ref)})
            replace_version(self.state.jobs, job.job_ref, failed_job, running.version)
            record_event(self.state, failed_job, 'Required checks failed. No successful outcome was certified.', failure_ref)
            raise


def finalize_certification(state: ConsoleState, job: ConsoleJob, detail: Mapping, candidate: ReleaseCandidate) -> ReleaseCandidate:
    """Commit only a source-bound certified result owned by the durable command.

    Trusted asynchronous bridges use this same finalizer after validating their
    external-operation callback. This does not resume or replay provider work.
    """
    durable = state.worker_documents.get("command:" + job.job_ref)
    current_job = state.jobs.get(job.job_ref)
    if (durable is None or durable.attributes != {"operation": "aigp.console.ci.requested", "detail": dict(detail)}
            or current_job is None or current_job.state is not JobState.RUNNING
            or current_job.version != job.version):
        raise ValueError("Certification continuation does not own its current durable command")
    from aigp_console_api.enterprise import assert_profile_governance, governance
    manifest = state.systems.get(detail["system_ref"])
    if manifest is None:
        raise ValueError("CI composition is unavailable")
    profile = state.profiles[detail["control_profile_ref"]]
    assert_profile_governance(state, profile, application_ref=manifest.application_ref)
    baseline = governance(state, manifest.application_ref)
    if detail.get("governance_digest") is not None and detail["governance_digest"] != baseline.digest:
        raise ValueError("Enterprise controls changed before certification completion")
    candidate = ReleaseCandidate.model_validate(candidate.model_dump(mode="json"))
    if (candidate.state != "certified" or candidate.system_ref != detail["system_ref"]
        or candidate.system_digest != detail["system_digest"]
        or candidate.control_profile_ref != detail["control_profile_ref"]
        or candidate.control_profile_digest != detail["control_profile_digest"]
        or candidate.source_revision != detail["source_revision"]
        or candidate.ci_profile_ref != detail["ci_profile_ref"]):
        raise ValueError("Worker candidate differs from the submitted composition")
    if detail.get("build_setup_digest") is not None:
        from aigp_console_api.operations_contracts import BuildSetup
        setup = BuildSetup.model_validate(detail["build_setup"])
        current_setup = state.build_setups.get(manifest.system_ref)
        if (setup.digest != detail["build_setup_digest"] or candidate.build_setup_digest != setup.digest
            or current_setup is None or current_setup.digest != setup.digest):
            raise ValueError("Worker candidate differs from the reviewed Build setup")
        if candidate.build_setup_snapshot is not None and candidate.build_setup_snapshot.model_dump(mode="json") != setup.model_dump(mode="json"):
            raise ValueError("Worker candidate differs from the reviewed Build setup snapshot")
        selected = {("gate_ref", ref) for ref in setup.required_gate_refs} | {("evaluation_profile_ref", ref) for ref in setup.evaluation_profile_refs}
        proven = {(field, evidence.attributes[field]) for ref in candidate.evidence_refs
                  if (evidence := state.evidence.get(ref)) is not None and evidence.outcome == "passed"
                  and evidence.journey_ref == job.journey_ref and evidence.attributes.get("build_setup_digest") == setup.digest
                  for field in ("gate_ref", "evaluation_profile_ref") if field in evidence.attributes}
        if not selected.issubset(proven):
            raise ValueError("Selected required CI gates or evaluations lack matching passed evidence")
        from aigp_console_api.contracts import CIGateOutcome
        outcomes = []
        for field, ref in sorted(selected):
            matching = [state.evidence[key] for key in candidate.evidence_refs
                        if key in state.evidence and state.evidence[key].outcome == "passed"
                        and state.evidence[key].journey_ref == job.journey_ref
                        and state.evidence[key].attributes.get("build_setup_digest") == setup.digest
                        and state.evidence[key].attributes.get(field) == ref]
            outcomes.append(CIGateOutcome(check_ref=ref, kind="ci" if field == "gate_ref" else "evaluation",
                state="passed", evidence_refs=tuple(item.evidence_ref for item in matching),
                observed_at=max(item.observed_at for item in matching)))
        candidate = candidate.model_copy(update={"gate_outcomes": tuple(outcomes)})
        from aigp_console_api.contracts import BuildSetupSnapshot
        candidate = candidate.model_copy(update={
            "build_setup_snapshot": BuildSetupSnapshot.model_validate(setup.model_dump(mode="json")),
        })
    elif candidate.build_setup_digest is not None:
        raise ValueError("Worker returned an unsubmitted Build setup")
    elif candidate.build_setup_snapshot is not None:
        raise ValueError("Worker returned an unsubmitted Build setup snapshot")
    if detail.get("owner_configuration_digest"):
        from aigp_console_api.control_configuration import certification_configuration
        owner_inputs = certification_configuration(state, manifest.application_ref)
        if (owner_inputs.get("owner_configuration_digest") != detail["owner_configuration_digest"]
            or owner_inputs.get("owner_configurations") != detail.get("owner_configurations")):
            raise ValueError("Owner configuration changed or differs from the reviewed certification input")
        proven = any(
            (evidence := state.evidence.get(ref)) is not None
            and evidence.outcome == "passed" and evidence.journey_ref == job.journey_ref
            and evidence.attributes.get("owner_configuration_digest") == detail["owner_configuration_digest"]
            for ref in candidate.evidence_refs
        )
        if not proven:
            raise ValueError("Adopter CI has not evidenced validation of the reviewed owner configuration")
        candidate = candidate.model_copy(update={
            "owner_configuration_digest": detail["owner_configuration_digest"],
            "owner_configuration_snapshot": deepcopy(detail["owner_configurations"]),
        })
    elif candidate.owner_configuration_digest or candidate.owner_configuration_snapshot:
        raise ValueError("Worker returned unsubmitted owner configuration")
    candidate = candidate.model_copy(update={"governance_digest": baseline.digest})
    from aigp_console_api.contracts import AgenticSystemManifest
    snapshot = AgenticSystemManifest.model_validate(detail.get("system_manifest", manifest.model_dump(mode="json")))
    if snapshot.digest != candidate.system_digest:
        raise ValueError("Certified composition snapshot differs from candidate")
    if candidate.marketplace_lineage_snapshot:  # no generated-template lineage is submitted, so none is certified
        raise ValueError("Worker returned an unsubmitted template/project lineage")
    commit_records(state, (
        ("candidates", candidate.candidate_ref, candidate, None),
        ("candidate_systems", candidate.candidate_ref, snapshot, None),
    ))
    for key, record in state.idempotency.items():
        if record.operation == 'build.submit_ci' and record.result_ref == job.job_ref:
            state.idempotency[key] = record.model_copy(update={'secondary_ref': candidate.candidate_ref})
    return candidate

