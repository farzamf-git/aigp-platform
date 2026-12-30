"""Native AgentCore Policy binding helpers.

This module never evaluates Cedar and never maintains local rate counters.
AgentCore Gateway remains the policy-enforcement point; the reusable client only
carries stable policy/rate references for deployment, registry, and evidence.
"""

from __future__ import annotations

from aigp.governance.policies import GatewayGovernanceBinding

NativeAgentCorePolicyBinding = GatewayGovernanceBinding
