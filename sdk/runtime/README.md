# AIGP Application-Time SDK

Install:

```bash
uv add "aigp-runtime==<approved-version>"
```

It contains:

- Core composition profiles and adoption contracts;
- Shared Contracts, Config, AWS, Identity, Observability, and Prompts;
- Governance Policies, Guardrails, HITL, Evaluation, Health, and FinOps;
- Execution Runtime, Inference, Orchestration, Durable, Memory, and Cache; and
- Control Plane Gateway, Registry, and Routing.

The repository folder remains `sdk/runtime` because this distribution is
installed into an application's runtime environment. It is the broad
application-time SDK, not the AgentCore host abstraction. Concrete AgentCore
hosting and invocation live under:

```python
from aigp.execution.runtime.agentcore import (
    AgentCoreRuntimeHost,
    AgentCoreRuntimeInvoker,
)
```

That capability owns hosting/invocation mechanics only. It does not own
business handlers, routing decisions, orchestration plans, deployment, or
application configuration.

Capability APIs remain ownership-oriented:

```python
from aigp import AigpApplication, build_profile
from aigp.shared.identity import IdentityContext
from aigp.control_plane.routing import RoutingEngine
```

Provider SDKs are explicit extras: `aws`, `agentcore`, `gateway`, `oidc`,
`temporal`, `valkey`, `observability`, or `full`. Delivery automation and
certification tooling are separate distributions and are not installed into a
production runtime by default.
