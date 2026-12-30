"""Small AWS reference adoption. Applications replace this adapter through worker ports.

The workload is deterministic digesting; the certified artifact carries the reference
stack template. It certifies this adoption only, never arbitrary agent systems.
"""
from __future__ import annotations

import base64
import hashlib
import json
import logging
import os
from dataclasses import asdict
from uuid import uuid4

import boto3

from aigp.core import ControlProfileManifest
from aigp.governance.evaluation import (
    DatasetManifest,
    EvaluationCase,
    EvaluationRunner,
    ExactMatchEvaluator,
    InMemoryDataset,
    InMemoryTrajectories,
    RegressionBudget,
    TrajectoryEvidence,
    run_suite,
)
from aigp_console_api.contracts import (
    AgenticSystemManifest,
    ConsoleDeploymentTarget,
    ControlActivation,
    EvidenceProjection,
    ReleaseCandidate,
    ScopeRef,
    utc_now,
)
from aigp_console_api.operations_contracts import AssetOwnership
from aigp_console_api.services import BuildService
from aigp_console_api.state import state_from_environment
from aigp_console_api.work import ConsoleWorker, load_extension, record_event
from aigp_delivery.ci import (
    ArtifactEvidence,
    CheckEvidence,
    CheckStatus,
    CICheck,
    ReleaseGatePolicy,
    evaluation_evidence_from_suite,
    produce_release_candidate,
)
from aigp_delivery.deployment.planning.review import review_digest
from aigp_testing.deployment_contracts import (
    InfrastructureReferenceGraph,
    ReferenceConsumer,
    ReferenceProducer,
    validate_reference_graph,
)

APPLICATION = 'application:reference'
ENVIRONMENT = 'environment:reference'
TARGET_REF = 'target:reference'


def canonical(document):
    """Return the document as compact, key-sorted JSON bytes."""
    return json.dumps(document, sort_keys=True, separators=(',', ':')).encode()


def adoption_factory():
    """Build the reference adoption: its ownership, inventory and agent system."""
    ownership = {APPLICATION: AssetOwnership(project="AIGP", layer="application", purpose="reference",
        source_ref="blueprint:aws-reference-adoption")}
    inventory = ()
    if os.getenv("AIGP_CONSOLE_ONBOARDING_CONFIGURATION") or os.getenv("AIGP_CONSOLE_ONBOARDING_CONFIGURATION_KEY"):
        from aigp_console_api.providers.aws.platform_onboarding import load_configuration
        configuration = load_configuration()
        ownership.update(configuration.application_ownership)
        inventory = configuration.resource_inventory
    profile = ControlProfileManifest(
        profile_id='control:reference', version=1, scope_ref=APPLICATION,
        identity_profile_ref='identity:console@1', policy_profile_refs=('policy:reference@1',),
        contract_profile_refs=('contracts:reference@1',), observability_profile_ref='observability:console@1',
        health_profile_ref='health:reference@1', ci_profile_ref='ci:reference@1',
        cd_profile_ref='cd:reviewed@1', deployment_profile_ref='deployment:reviewed@1',
        evaluation_profile_refs=('evaluation:reference@1',), mode='enforce',
    )
    system = AgenticSystemManifest(
        system_ref='system:reference', version=1, application_ref=APPLICATION,
        environment=ENVIRONMENT, control_profile_ref=profile.ref, control_profile_digest=profile.digest,
        agents=({'agent_ref': 'agent:digest', 'registry_manifest_ref': 'registry:reference-digest@1',
                 'prompt_bundle_ref': 'prompt:deterministic@1', 'context_profile_ref': 'context:bounded@1',
                 'inference_requirement_ref': 'inference:deterministic@1', 'input_contract_ref': 'contract:text@1',
                 'output_contract_ref': 'contract:sha256@1', 'capability_refs': ('tool:sha256@1',),
                 'runtime_requirement_ref': 'runtime:python@1', 'identity_requirement_ref': 'identity:worker@1'},),
        edges=({'edge_ref': 'edge:input-digest', 'source_ref': 'boundary:input', 'target_ref': 'agent:digest',
                'operation': 'digest', 'input_contract_ref': 'contract:text@1', 'output_contract_ref': 'contract:sha256@1',
                'authorization_action': 'reference:digest'},),
        entry_boundaries=('boundary:input',), output_contract_refs=('contract:sha256@1',),
        evaluation_profile_refs=('evaluation:reference@1',), runtime_requirements=('runtime:python@1',),
    )
    domain = os.getenv('AIGP_CONSOLE_SECURITY_DOMAIN', 'security-domain:local')
    scopes = [ScopeRef(scope_type='environment', safe_ref=ENVIRONMENT, display_name='Reference environment',
                       security_domain_ref=domain, environment=ENVIRONMENT),
              ScopeRef(scope_type='application', safe_ref=APPLICATION, display_name='Reference application',
                       parent_ref=ENVIRONMENT, security_domain_ref=domain, environment=ENVIRONMENT)]
    activation = ControlActivation(profile_ref=profile.ref, digest=profile.digest,
        activated_by_ref='bootstrap:reference-adoption', authorization_decision_ref='bootstrap:reference-initialization',
        activated_at=utc_now())
    target = ConsoleDeploymentTarget(target_ref=TARGET_REF, display_name='AIGP reference stack', environment=ENVIRONMENT,
                                     application_ref=APPLICATION, provider='aws', scope_ref=f"aws:aws:{os.getenv('AIGP_CONSOLE_ACCOUNT_ID', '000000000000')}")
    return {'scopes': scopes, 'control_profiles': [profile], 'systems': [system],
            'application_ownership': ownership, 'resources': inventory,
            'control_activations': [activation], 'activation_scopes': {profile.ref: APPLICATION}, 'targets': [target],
            'build_choices': {APPLICATION: {'runtime_refs': ['runtime:python@1'], 'sdk_refs': ['sdk:aigp-python@0.2.1'],
                'orchestration_refs': ['orchestration:reference-digest@1'], 'identity_refs': ['identity:worker@1'],
                'gate_refs': ['ci:reference@1', 'reference.contract'], 'evaluation_profile_refs': ['evaluation:reference@1']}},
            'source_revisions': {'repository': os.environ['AIGP_CONSOLE_SOURCE_REVISION']}
            if os.getenv('AIGP_CONSOLE_SOURCE_REVISION') else {}}


def reference_template(stack_name: str, value: str):
    """Return the reference stack's CloudFormation template for a release value."""
    return {
        'AWSTemplateFormatVersion': '2010-09-09',
        'Description': 'AIGP reference adoption: release marker and encrypted queue data path.',
        'Resources': {
            'ReleaseMarker': {'Type': 'AWS::SSM::Parameter', 'Properties': {
                'Name': f'/aigp/console/{stack_name}/release', 'Type': 'String', 'Value': value,
                'Description': 'AIGP reference signed candidate release marker'}},
            'DataQueue': {'Type': 'AWS::SQS::Queue', 'Properties': {'QueueName': f'{stack_name}-data', 'SqsManagedSseEnabled': True, 'VisibilityTimeout': 45}},
        },
        'Outputs': {'QueueUrl': {'Value': {'Ref': 'DataQueue'}}, 'QueueArn': {'Value': {'Fn::GetAtt': ['DataQueue', 'Arn']}},
                    'ParameterName': {'Value': {'Ref': 'ReleaseMarker'}}},
    }


def run_reference_agent(value: str) -> str:
    """The reference workload: the SHA-256 hex digest of the input."""
    return hashlib.sha256(value.encode()).hexdigest()


def evaluate_reference():
    """Evaluate the reference workload against its fixed digest cases."""
    cases = (EvaluationCase(case_id='empty', input='', expected='e3b0c44298fc1c149afbf4c8996fb92427ae41e4649b934ca495991b7852b855'),
             EvaluationCase(case_id='abc', input='abc', expected='ba7816bf8f01cfea414140de5dae2223b00361a396177a9cb410ff61f20015ad'))
    dataset = InMemoryDataset(DatasetManifest(name='reference-digest', version='1', case_ids=tuple(case.case_id for case in cases)), cases)
    trajectories = InMemoryTrajectories([TrajectoryEvidence(case_id=case.case_id, output=run_reference_agent(case.input)) for case in cases])
    run = EvaluationRunner([ExactMatchEvaluator()]).run(dataset, trajectories, budget=RegressionBudget(max_failure_rate=0, min_mean_score=1))
    return run_suite([run], suite='reference-digest@1')


class ReferenceWorker:
    """The worker that certifies the reference adoption (the Console never deploys: option B)."""
    def __init__(self):
        self.session = boto3.Session()
        self.region = os.environ['AWS_REGION']
        self.account = os.environ['AIGP_CONSOLE_ACCOUNT_ID']
        self.stack_name = os.environ['AIGP_CONSOLE_REFERENCE_STACK']
        self.bucket = os.environ['AIGP_CONSOLE_MANIFEST_BUCKET']
        self.release_key = os.environ['AIGP_CONSOLE_CANDIDATE_KEY']

    def client(self, service):
        """Return a boto3 client for the service in the worker's Region."""
        return self.session.client(service, region_name=self.region)

    def evidence(self, state, job, category, attributes, outcome='passed'):
        """Record an evidence projection for the job and return its reference."""
        ref = f'evidence:{uuid4()}'
        state.evidence[ref] = EvidenceProjection(evidence_ref=ref, journey_ref=job.journey_ref, category=category,
            outcome=outcome, producer='reference-adoption-worker', observed_at=utc_now(), attributes=attributes)
        record_event(state, job, f'{category}: {outcome}.', ref)
        return ref

    def certify(self, state, job, detail):
        """Certify the reference system from its CI detail; marketplace lineage is refused."""
        if detail.get('marketplace_lineage_snapshot'):
            raise ValueError('Reference CI cannot attest generated application source or marketplace lineage')
        system = state.systems[str(detail['system_ref'])]
        if system.system_ref != 'system:reference' or system.application_ref != APPLICATION:
            raise ValueError('The reference worker is the onboarding starting image (system:reference only); other use cases certify through GenericCertifier')
        if system.digest != detail['system_digest'] or system.control_profile_digest != detail['control_profile_digest']:
            raise ValueError('System inputs changed after CI submission')
        baseline = AgenticSystemManifest.model_validate(adoption_factory()['systems'][0])
        # A different composition requires an adopter-supplied test and worker implementation.
        if any(getattr(system, field) != getattr(baseline, field) for field in (
            "schema_version", "system_ref", "application_ref", "environment", "agents", "edges",
            "entry_boundaries", "output_contract_refs", "evaluation_profile_refs", "runtime_requirements",
        )):
            raise ValueError('Reference CI cannot certify an unsupported composition')
        validation = BuildService(state).validate(system.system_ref)
        if not validation.valid:
            raise ValueError('Active Control binding failed validation')
        profile = state.profiles.get(system.control_profile_ref)
        baseline_profile = ControlProfileManifest.model_validate(adoption_factory()['control_profiles'][0])
        if not profile or any(getattr(profile, field) != getattr(baseline_profile, field)
                              for field in ControlProfileManifest.model_fields
                              if field not in {"profile_id", "version"}):
            raise ValueError('Reference worker cannot certify unsupported governance bindings')
        if not profile or (profile.ci_profile_ref, profile.cd_profile_ref, profile.deployment_profile_ref) != (
            'ci:reference@1', 'cd:reviewed@1', 'deployment:reviewed@1',
        ) or detail['ci_profile_ref'] != profile.ci_profile_ref:
            raise ValueError('Reference worker cannot certify unsupported AIGP profile bindings')
        expected_source = os.environ.get('AIGP_CONSOLE_SOURCE_REVISION')
        if not expected_source or detail.get('source_revision') != expected_source:
            raise ValueError('Reference CI requires its exact configured source revision')
        graph = InfrastructureReferenceGraph(producers=(ReferenceProducer(owner='reference', key='reference.marker'),
                                                       ReferenceProducer(owner='reference', key='reference.queue')),
                                             consumers=(ReferenceConsumer(owner='verification', key='reference.marker'),
                                                        ReferenceConsumer(owner='verification', key='reference.queue')))
        report = validate_reference_graph(graph)
        if not report.passed:
            raise ValueError('Deployment reference graph validation failed')
        suite = evaluate_reference()
        evidence = self.evidence(state, job, 'CI evaluation', suite.model_dump(mode='json'))
        contract_ref = self.evidence(state, job, 'Testing reference contract', asdict(report))
        candidate_ref = f'candidate-{uuid4()}'
        setup_evidence = []
        if detail.get('build_setup_digest'):
            from aigp_console_api.operations_contracts import BuildSetup
            setup = BuildSetup.model_validate(detail['build_setup'])
            if (setup.runtime_ref != 'runtime:python@1' or setup.sdk_ref != 'sdk:aigp-python@0.2.1'
                or setup.orchestration_ref != 'orchestration:reference-digest@1' or setup.identity_ref != 'identity:worker@1'
                or not set(setup.required_gate_refs).issubset({'ci:reference@1', 'reference.contract'})
                or setup.evaluation_profile_refs != ('evaluation:reference@1',)):
                raise ValueError('Reference CI cannot certify unsupported Build delivery choices')
            for ref in setup.required_gate_refs:
                setup_evidence.append(self.evidence(state, job, 'Selected CI gate',
                    {'gate_ref': ref, 'build_setup_digest': setup.digest, 'reference_contract_evidence_ref': contract_ref}))
            for ref in setup.evaluation_profile_refs:
                setup_evidence.append(self.evidence(state, job, 'Selected evaluation',
                    {'evaluation_profile_ref': ref, 'build_setup_digest': setup.digest, 'evaluation_evidence_ref': evidence}))
        if detail.get('owner_configuration_digest'):
            from aigp_console_api.control_configuration import validate_certification_configuration
            validate_certification_configuration(detail.get('owner_configurations'),
                detail['owner_configuration_digest'], system.application_ref)
            setup_evidence.append(self.evidence(state, job, 'Owner configuration schema integrity',
                {'owner_configuration_digest': detail['owner_configuration_digest'],
                 'configuration_effect': 'reviewed-intent-schema', 'provider_applied': False}))
        artifact = {'system': system.model_dump(mode='json'), 'template': reference_template(self.stack_name, candidate_ref),
                    'source_revision': os.environ['AIGP_CONSOLE_SOURCE_REVISION'], 'submitted_source_ref': str(detail['source_revision'])}
        if detail.get('build_setup_digest'):
            artifact['build_setup_digest'] = detail['build_setup_digest']
            artifact['build_setup'] = detail['build_setup']
        if detail.get('owner_configuration_digest'):
            artifact['owner_configuration_digest'] = detail['owner_configuration_digest']
            artifact['owner_configurations'] = detail['owner_configurations']
            artifact['owner_configuration_effect'] = 'reviewed-intent-schema; provider effects are adopter-owned'
        artifact_digest = review_digest(artifact)
        owner = produce_release_candidate(candidate_id=candidate_ref, source_revision=os.environ['AIGP_CONSOLE_SOURCE_REVISION'],
            policy=ReleaseGatePolicy(policy_id=str(detail['ci_profile_ref']), checks=(CICheck(check_id='reference.contract', description='Required reference graph checks'),)),
            artifacts=(ArtifactEvidence(artifact_id='reference-deployable', kind='manifest', digest=artifact_digest, media_type='application/json'),),
            checks=(CheckEvidence(check_id='reference.contract', status=CheckStatus.PASSED, summary='Testing owner validated the reference graph'),),
            evaluation=evaluation_evidence_from_suite(suite))
        payload = {'artifact': artifact, 'owner_candidate': owner.model_dump(mode='json'), 'artifact_digest': artifact_digest}
        signature = self.client('kms').sign(KeyId=self.release_key, Message=hashlib.sha256(canonical(payload)).digest(),
                                           MessageType='DIGEST', SigningAlgorithm='ECDSA_SHA_256')['Signature']
        key = f'candidates/{candidate_ref}.json'
        response = self.client('s3').put_object(Bucket=self.bucket, Key=key, IfNoneMatch='*',
            Body=canonical({'payload': payload, 'signature': base64.b64encode(signature).decode()}), ContentType='application/json')
        object_ref = f"s3://{self.bucket}/{key}?versionId={response['VersionId']}"
        return ReleaseCandidate(candidate_ref=candidate_ref, release_id=candidate_ref, system_ref=system.system_ref,
            system_digest=system.digest, control_profile_ref=system.control_profile_ref, control_profile_digest=system.control_profile_digest,
            source_revision=os.environ['AIGP_CONSOLE_SOURCE_REVISION'], signature_ref=self.release_key, ci_profile_ref=str(detail['ci_profile_ref']),
            state='certified', evidence_refs=(evidence, contract_ref, *setup_evidence), created_at=utc_now(), artifact_ref=object_ref,
            artifact_digest=artifact_digest, build_setup_digest=detail.get('build_setup_digest'))

def worker_factory():
    """Return the reference worker."""
    return ReferenceWorker()


def handler(event, context):
    """Lambda entry point for the reference worker."""
    from aigp_console_api.adoption import apply_configured_adoption

    state = state_from_environment()
    apply_configured_adoption(state, seed_persisted=False)
    worker = ConsoleWorker(state, load_extension('AIGP_CONSOLE_WORKER_FACTORY'))
    failed = []
    for record in event['Records']:
        try:
            command = json.loads(record['body'])
            worker.handle(command['detail-type'], command['detail'])
        except Exception:
            logging.getLogger(__name__).exception("Console worker command failed")
            failed.append({'itemIdentifier': record['messageId']})
    return {'batchItemFailures': failed}
