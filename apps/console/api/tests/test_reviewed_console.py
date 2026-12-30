"""Reviewed Console flow: CI certification commands, the reference adoption and Cognito pre-token claims.

The deployment review lifecycle (prepare, approve, execute) was removed in 5.6: the Console never deploys.
"""

from pathlib import Path

import pytest
from fastapi import HTTPException

from aigp_console_api.adoption import apply_adoption_bundle
from aigp_console_api.contracts import (
    JobState,
    ReleaseCandidate,
    utc_now,
)
from aigp_console_api.providers.aws.cognito import (
    CONSOLE_TENANT_ID,
    pre_token_attributes,
    require_pre_token_attributes,
)
from aigp_console_api.providers.aws.cognito import handler as claims_handler
from aigp_console_api.providers.aws.reference import (
    adoption_factory,
    evaluate_reference,
)
from aigp_console_api.services import BuildService
from aigp_console_api.state import ConsoleState
from aigp_console_api.work import ConsoleWorker


class Dispatcher:
    """Fake command dispatcher that records each dispatched command."""
    def __init__(self, state):
        self.state, self.commands = state, []

    def dispatch(self, *, operation, detail):
        """Check the job is stored before dispatch, record the command and return a request ref."""
        # A consumer can observe durable command state as soon as dispatch occurs.
        assert detail['job_ref'] in self.state.jobs
        self.commands.append((operation, detail))
        return 'request:provider'


def fixture_state():
    """Console state with the reference adoption bundle and one release candidate."""
    state = ConsoleState()
    apply_adoption_bundle(state, adoption_factory())
    system = state.systems['system:reference']
    candidate = ReleaseCandidate(candidate_ref='candidate:test', release_id='release:test', system_ref=system.system_ref,
        system_digest=system.digest, control_profile_ref=system.control_profile_ref, control_profile_digest=system.control_profile_digest,
        source_revision='sha:source', signature_ref='issuer:signed', ci_profile_ref='ci:reference@1', state='certified',
        evidence_refs=(), created_at=utc_now())
    state.candidates[candidate.candidate_ref] = candidate
    return state, Dispatcher(state), None


def save_reference_setup(state):
    """Save the reference Build setup so CI can be submitted."""
    from aigp_console_api.operations import save_build_setup
    from aigp_console_api.operations_contracts import BuildSetupUpdate
    save_build_setup(state, state.systems["system:reference"], BuildSetupUpdate.model_validate({
        "expected_version":0,"use_case":"Fixture digest","owner_ref":"owner:fixture","runtime_ref":"runtime:python@1",
        "sdk_ref":"sdk:aigp-python@0.2.1","orchestration_ref":"orchestration:reference-digest@1","identity_ref":"identity:worker@1",
        "required_gate_refs":["ci:reference@1"],"evaluation_profile_refs":["evaluation:reference@1"]}), "actor:operator")


def test_ci_dispatch_failure_keeps_one_durable_command_and_retries_delivery():
    state, _, _ = fixture_state()
    class RecoveringDispatcher:
        calls = 0
        def dispatch(self, *, operation, detail):
            self.calls += 1
            job = state.jobs[detail["job_ref"]]
            assert state.job_events[job.job_ref]
            assert state.idempotency["ci-retry"].result_ref == job.job_ref
            if self.calls == 1:
                raise RuntimeError("Provider acknowledgement unavailable")
            return "request:confirmed"
    dispatcher = RecoveringDispatcher()
    service = BuildService(state, dispatcher=dispatcher)
    save_reference_setup(state)
    kwargs = dict(requested_by_ref="actor:operator", source_revision="commit:fixed", idempotency_key="ci-retry")
    with pytest.raises(HTTPException) as raised:
        service.submit_ci("system:reference", **kwargs)
    assert raised.value.status_code == 503
    first_job = next(iter(state.jobs.values()))
    job, candidate = service.submit_ci("system:reference", **kwargs)
    assert len(state.jobs) == 1
    assert job.job_ref == first_job.job_ref and job.provider_request_ref == "request:confirmed"
    assert candidate is None
    assert dispatcher.calls == 2


def test_seeding_does_not_reset_activated_controls_or_saved_systems():
    state, _, _ = fixture_state()
    activation = state.activations['application:reference'].model_copy(update={'profile_ref': 'control:changed@2'})
    state.activations['application:reference'] = activation
    system = state.systems['system:reference'].model_copy(update={'version': 9})
    state.systems[system.system_ref] = system
    apply_adoption_bundle(state, adoption_factory())
    assert state.activations['application:reference'] == activation
    assert state.systems[system.system_ref] == system


def test_reference_evaluation_executes_required_cases():
    result = evaluate_reference()
    assert result.passed
    assert result.summary.total_evaluations == 2
    assert result.runs[0].dataset.case_ids == ('empty', 'abc')


def test_cognito_adds_access_claims_from_admin_attributes_only(monkeypatch):
    monkeypatch.setenv('AIGP_CONSOLE_TENANT_ID', 'tenant:test')
    event = {'version': '2', 'request': {'userAttributes': {'custom:provider_tenant_id': 'tenant:test',
                                                          'custom:scope_refs': '["application:test"]'}}}
    claims = claims_handler(event, None)['response']['claimsAndScopeOverrideDetails']['accessTokenGeneration']['claimsToAddOrOverride']
    assert claims == {'tenant_id': 'tenant:test', 'aigp:scope_refs': ['application:test']}
    with pytest.raises(ValueError):
        claims_handler({'version': '2', 'request': {'userAttributes': {}}}, None)


def test_created_users_carry_the_attributes_the_trigger_requires(monkeypatch):
    """One contract: what creators set is what the trigger accepts; anything less is refused first."""
    monkeypatch.setenv('AIGP_CONSOLE_TENANT_ID', CONSOLE_TENANT_ID)
    for scopes in ((), ('application:test',)):
        attributes = pre_token_attributes(scopes)
        require_pre_token_attributes(attributes)
        event = {'version': '2', 'request': {'userAttributes': {row['Name']: row['Value'] for row in attributes}}}
        claims_handler(event, None)
    for attributes in ([], [{'Name': 'custom:provider_tenant_id', 'Value': CONSOLE_TENANT_ID}],
                       [{'Name': 'custom:scope_refs', 'Value': '[]'}],
                       pre_token_attributes(tenant='other'),
                       [{'Name': 'custom:provider_tenant_id', 'Value': CONSOLE_TENANT_ID},
                        {'Name': 'custom:scope_refs', 'Value': '{"a": 1}'}]):
        with pytest.raises(ValueError, match='refused'):
            require_pre_token_attributes(attributes)
    template = (Path(__file__).resolve().parents[4] / 'apps/console/infra/templates/console.yaml').read_text()
    assert f'  TenantId:\n    Type: String\n    Default: "{CONSOLE_TENANT_ID}"' in template


def test_worker_completes_once_and_does_not_replay_an_unknown_running_job():
    state, dispatcher, _ = fixture_state()
    save_reference_setup(state)
    job, _ = BuildService(state, dispatcher=dispatcher).submit_ci(
        "system:reference", requested_by_ref="actor:operator", source_revision="commit:fixed", idempotency_key="ci-1")
    class Adapter:
        calls = 0
        def certify(self, state, current, detail):
            self.calls += 1
            raise ValueError("fixture adopter refuses")
    adapter = Adapter()
    worker = ConsoleWorker(state, adapter)
    command = dispatcher.commands[0]
    with pytest.raises(ValueError):
        worker.handle(*command)
    worker.handle(*command)
    assert adapter.calls == 1
    assert state.jobs[job.job_ref].state is JobState.FAILED
    state.jobs[job.job_ref] = state.jobs[job.job_ref].model_copy(update={'state': JobState.RUNNING})
    with pytest.raises(RuntimeError, match='reconciliation'):
        worker.handle(*command)
    assert adapter.calls == 1
