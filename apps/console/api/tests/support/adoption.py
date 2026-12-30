"""Test double: an in-memory sample adoption bundle for apply_adoption_bundle (no AWS, no deployment config).

The scope and profile refs keep the historical ``reference`` literals so existing assertions stay valid.
"""
from __future__ import annotations

import os

from aigp.core import ControlProfileManifest
from aigp_console_api.contracts import (
    AgenticSystemManifest,
    ConsoleDeploymentTarget,
    ControlActivation,
    ScopeRef,
    utc_now,
)
from aigp_console_api.operations_contracts import AssetOwnership

APPLICATION = 'application:reference'
ENVIRONMENT = 'environment:reference'
TARGET_REF = 'target:reference'


def sample_adoption():
    """An in-memory adoption bundle: one application, its environment, control profile, system and target."""
    ownership = {APPLICATION: AssetOwnership(project="AIGP", layer="application", purpose="reference",
        source_ref="blueprint:aws-reference-adoption")}
    inventory = ()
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
