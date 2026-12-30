"""One runner for every AIGP agent: Strands inside the Console API, read-only tools, typed proposals.

Agents review, suggest and draft. Their only output is a `Proposal`; no gate, flow or interceptor
module may import this package (G13, tests/architecture/test_aigp_agents_boundary.py).
"""
from __future__ import annotations

import json
import logging
import os
import queue
import re
import threading
import time
from collections.abc import Callable, Iterator
from types import SimpleNamespace
from typing import Literal

from pydantic import Field

from aigp.shared.contracts import ImmutableSchema
from aigp.shared.contracts.inference import (
    InferenceApi,
    InferenceEndpoint,
    InferenceInvocation,
    InferenceInvoker,
    InferenceTarget,
)
from aigp_console_api.aigp_agents import devops_agent, knowledge
from aigp_console_api.aigp_agents.config import AgentConfig, ModelProfile, load_agent, load_profile

LOGGER = logging.getLogger(__name__)

MAX_ANSWER_BYTES = 16000
MAX_TOOL_RESULT_BYTES = 12000
ACTION_CLAIM = re.compile(r"\b(i|we)\s+(have\s+)?(applied|approved|deployed|promoted|retired|deleted|changed)\b", re.I)


class AgentRefused(ValueError):
    """The request is outside the agent's declared personas or configuration."""


class InvalidProposal(ValueError):
    """The model answered, but the answer broke the schema, a tool guard or an enabled eval."""


class AnswerTruncated(InvalidProposal):
    """The model stopped at the agent's max_tokens before the proposal was complete (Strands MaxTokensReachedException)."""


class Scope(ImmutableSchema):
    """The caller's scope. In demo it is advisory: it is injected into the prompt (risk 30)."""

    application_ref: str = Field(min_length=1, max_length=512)
    environment: str | None = Field(default=None, max_length=512)


# A helper agent's advisory answer; it never changes anything.
class Proposal(ImmutableSchema):
    agent_id: str
    persona: str
    status: Literal["proposed", "unavailable"]
    prompt_version: str | None = None
    model_ref: str | None = None
    summary: str = Field(min_length=1, max_length=2000)
    recommendations: tuple[str, ...] = Field(default=(), max_length=8)
    proposed_configuration: dict[str, object] = Field(default_factory=dict, max_length=30)
    answer: str | None = None
    cited_docs: tuple[str, ...] = ()  # only ids in the docs pack (checked in code)
    rejected_citations: tuple[str, ...] = ()  # ids the model cited that the pack does not hold (dropped, flagged)
    docs_pack_digest: str | None = None
    evaluation: dict[str, bool] | None = None


class _Answer(ImmutableSchema):
    summary: str = Field(min_length=1, max_length=2000)
    recommendations: tuple[str, ...] = Field(max_length=8)
    proposed_configuration: dict[str, object] = Field(default_factory=dict, max_length=30)
    answer: str | None = Field(default=None, min_length=1, max_length=8000)
    cited_docs: tuple[str, ...] = Field(default=(), max_length=12)


class ReadOnlyTables:
    """Read-only client over the Console state tables an agent config names. It has no write path."""

    def __init__(self, state: object, tables: tuple[str, ...]) -> None:
        self._state = state
        self._tables = frozenset(tables)

    def read(self, table: str, key: str = "", limit: int = 10) -> dict:
        """Read rows of an allowlisted state table for the agent."""
        if table not in self._tables:
            return {"error": f"table {table!r} is not readable by this agent"}
        mapping = getattr(self._state, table, None) or {}
        lock = getattr(self._state, "lock", None)
        if lock is not None:
            with lock:
                items = list(mapping.items())
        else:
            items = list(mapping.items())
        if key:
            # native_approvals: a use case ref also reads its versioned rows (the key the approval writes).
            from aigp_console_api.native_settings import native_approval_key

            versions = native_approval_key(key, "") if table == "native_approvals" else None
            items = [item for item in items if item[0] == key or (versions and item[0].startswith(versions))]
        rows = {name: value.model_dump(mode="json") if hasattr(value, "model_dump") else value
                for name, value in items[:limit]}
        result = {"table": table, "rows": rows, "truncated": len(items) > limit}
        if len(json.dumps(result, default=str).encode("utf-8")) > MAX_TOOL_RESULT_BYTES:
            return {"table": table, "error": "result too large; read one key", "keys": [name for name, _ in items[:50]]}
        return result

    def control_layers(self, scope_ref: str, control: str = "") -> dict:
        """The control-set layers of one scope, as GET /v1/control/layers resolves them: per field the hub, spoke and
        use-case values, the value in effect and whether a spoke or use case may tighten it."""
        from aigp_console_api.control_sets import HUB, layer_fields

        if scope_ref == HUB or scope_ref.startswith("spoke:"):
            spoke_ref = scope_ref if scope_ref != HUB else None
        else:
            record = self._state.use_cases.get(scope_ref.removeprefix("use-case:"))
            spoke_ref = record.use_case.spoke_ref if record is not None and scope_ref.startswith("use-case:") else None
            if not spoke_ref:
                return {"scope_ref": scope_ref, "error": "the scope is no use case with a spoke; no layers to read"}
        _, fields = layer_fields(self._state, scope_ref, spoke_ref, control or None)
        rows = [item.model_dump(mode="json", exclude_none=True) for item in fields]
        result = {"scope_ref": scope_ref, "spoke_ref": spoke_ref, "fields": rows}
        if len(json.dumps(result, default=str).encode("utf-8")) > MAX_TOOL_RESULT_BYTES:
            return {"scope_ref": scope_ref, "error": "result too large; read one control prefix",
                    "controls": sorted({row["field"].split(".")[0] for row in rows})}
        return result


class _InvokerClient:
    """The Bedrock client surface Strands calls, routed through the platform inference port."""

    def __init__(self, invoker: InferenceInvoker, target: InferenceTarget, agent_ref: str, prompt_ref: str) -> None:
        self._invoker, self._target = invoker, target
        self._refs = {"agent_ref": agent_ref, "prompt_ref": prompt_ref}
        self.meta = SimpleNamespace(region_name=target.region)
        self.error: BaseException | None = None

    def converse(self, **request):
        request.pop("modelId", None)
        try:
            return self._invoker.invoke(InferenceInvocation(target=self._target, payload=request, **self._refs)).output
        except BaseException as error:
            self.error = error  # Strands may rewrap it; the caller needs the provider error itself.
            raise


def target_for(model_id: str, region: str) -> InferenceTarget:
    """The inference target for the model: the Gateway when configured, else Bedrock Runtime."""
    gateway = os.getenv("AIGP_AGENTS_GATEWAY_URL")
    endpoint = InferenceEndpoint.AGENTCORE_GATEWAY if gateway else InferenceEndpoint.BEDROCK_RUNTIME
    return InferenceTarget(target_ref=f"aigp-agents:{model_id}", endpoint=endpoint, api=InferenceApi.CONVERSE,
                           model_id=model_id, region=region, gateway_target_ref="inference" if gateway else None)


def default_invoker(target: InferenceTarget) -> InferenceInvoker:
    """The invoker for the target's endpoint."""
    if target.endpoint is InferenceEndpoint.AGENTCORE_GATEWAY:
        from aigp.control_plane.gateway import converse_via_gateway
        from aigp.execution.inference.integrations.gateway import GatewayInferenceInvoker

        url = os.environ["AIGP_AGENTS_GATEWAY_URL"]
        return GatewayInferenceInvoker(lambda invocation, payload: converse_via_gateway(
            url, {**payload, "modelId": invocation.target.model_id}, invocation.target.region, timeout=20.0))
    import boto3

    from aigp.execution.inference.providers.bedrock_runtime import BedrockConverseInvoker
    from aigp.shared.aws import sdk_config

    return BedrockConverseInvoker(boto3.client("bedrock-runtime", region_name=target.region,
        config=sdk_config(connect_timeout=3, read_timeout=20, max_attempts=0)))


class RegistrySearchUnavailable(RuntimeError):
    """The stage's Agent Registry could not be searched (no registry for the stage, or an AWS error)."""


RegistrySearch = Callable[[str, str, dict, str | None], list[dict]]


def default_registry_search(query: str, stage: str, metadata: dict, record_type: str | None) -> list[dict]:
    """Search the stage's Agent Registry directly (data plane, not the Gateway): the Console's stage registries
    (AIGP_AGENT_REGISTRY_ARNS, mapped by their aigp:stage tag), at most 10 approved records. Any error fails closed."""
    from aigp.control_plane.registry.providers.aws.control import (
        AgentRegistryControlPlane,
    )
    from aigp.control_plane.registry.providers.aws.discovery import (
        AgentCoreRegistryAdapter,
    )
    from aigp_delivery.deployment.hookup_kit import RegistryRecordRef

    arns, region = os.environ.get("AIGP_AGENT_REGISTRY_ARNS"), os.environ.get("AWS_REGION")
    if not arns or not region:
        raise RegistrySearchUnavailable("No stage Agent Registries are configured for this Console.")
    registry_id = AgentRegistryControlPlane(region).stage_registries(arns).get(stage)
    if registry_id is None:
        raise RegistrySearchUnavailable(f"No Agent Registry is tagged aigp:stage={stage}.")
    errors: list[str] = []
    adapter = AgentCoreRegistryAdapter(registry_id, region, on_event=lambda name, **fields: errors.append(
        f"{name}: {fields.get('error')}") if name.endswith("_error") else None)
    # Decided in code, not by the model: "agents" are A2A AGENT records plus AIGP's own CUSTOM kind aigp-agent ones.
    wants_agents = (record_type or "").upper() == "AGENT"
    kind = {"$in": ["AGENT", "CUSTOM"]} if wants_agents else record_type
    filters = {**metadata, **({"recordType": kind} if kind else {})}
    records = adapter.search(query, filters=filters or None, max_results=10)
    if wants_agents:
        records = [item for item in records if item.get("recordType") != "CUSTOM" or _is_aigp_agent(item)]
    if errors:  # the adapter is best-effort (it returns []); an agent answer must not hide access denied
        raise RegistrySearchUnavailable("; ".join(errors))
    return [{**RegistryRecordRef(record_id=item["recordId"], name=item["name"],
                                 record_version=item.get("recordVersion") or "").model_dump(),
             "description": item.get("description"), "record_type": item.get("recordType"),
             # 3.J: the scope filter and the digest check read these (registry_visibility.py)
             **{key: (item.get("customMetadata") or {}).get(key) for key in ("use_case", "artifact_digest")}}
            for item in records[:10]]


def _is_aigp_agent(item: dict) -> bool:
    """A CUSTOM record whose custom descriptor payload is kind aigp-agent (use_case_kit.aigp_agent_manifests)."""
    data = ((item.get("descriptors") or {}).get("custom") or {}).get("data") or "{}"
    try:
        return json.loads(data).get("kind") == "aigp-agent"
    except (ValueError, AttributeError):
        return False


def _system_prompt(config: AgentConfig, persona: str, scope: Scope, pack: dict | None = None) -> str | list[dict]:
    never = "\n".join(f"- Never {item}." for item in config.never)
    static = f"{config.prompt.system}\n\nYou only review, suggest and draft; a person applies any change.\n{never}"
    if config.tools:  # the runner refuses an answer past this budget, so the model is told it and the table names
        tables = f" Readable tables: {', '.join(config.read_tables)}." if config.read_tables else ""
        static += (f"\nYou may make at most {config.max_tool_calls} tool calls in total; then answer from what "
                   f"you read.{tables}")
    caller = (f"Caller persona: {persona}. Caller scope: application {scope.application_ref}, environment "
              f"{scope.environment or 'any'}. Read and discuss only records in this scope.")
    if pack is None:
        return f"{static}\n\n{caller}"
    # Static blocks first and the per-caller scope after the cache point, so every caller shares the cached prefix.
    return [{"text": static}, {"text": knowledge.render(pack)}, {"cachePoint": {"type": "default"}}, {"text": caller}]


Emit = Callable[[dict], None]


def _records(result, table: str | None) -> list[str]:
    """The ids of the records a tool returned (table/key rows, registry record ids, recommendation ids), else the
    table it read."""
    if isinstance(result, list):
        return [str(item.get("record_id") or item.get("name")) for item in result if isinstance(item, dict)]
    rows = result.get("rows") if isinstance(result, dict) else None
    if isinstance(rows, dict) and rows:
        return [f"{table}/{key}" for key in rows]
    if isinstance(result, dict) and isinstance(result.get("recommendations"), list):
        return [str(item.get("recommendation_id")) for item in result["recommendations"]]
    return [table] if table else []


def _tools(config: AgentConfig, tables: ReadOnlyTables, scope: Scope, calls: list[str],
           devops: devops_agent.DevOpsAgentProvider | None, failures: list[BaseException],
           registry_search: RegistrySearch | None = None, emit: Emit | None = None):
    from strands import tool

    def step(name: str, result, table: str | None = None):
        if emit is not None:
            emit({"event": "step", "tool": name, "records_read": _records(result, table)})
        return result

    def budget(name: str) -> None:
        calls.append(name)
        if len(calls) > config.max_tool_calls:
            raise RuntimeError("tool call budget exhausted")

    @tool(name="read_records")
    def read_records(table: str, key: str = "") -> dict:
        """Read AIGP Console records (read-only). Args: table: one readable table name; key: optional record key."""
        budget("read_records")
        return step("read_records", tables.read(table, key), table)

    @tool(name="read_control_layers")
    def read_control_layers(control: str = "") -> dict:
        """Read the control-set layers of the caller's scope (read-only): per field the hub, spoke and use-case
        values, the in_effect value and tightenable (a spoke or use case may only tighten it). Args: control:
        optional field prefix, for example "rate" or "rate.rpm"; empty reads every field."""
        budget("read_control_layers")
        return step("read_control_layers", tables.control_layers(scope.application_ref, control),
                    f"control-layers/{scope.application_ref}")

    @tool(name="devops_recommendations")
    def devops_recommendations(limit: int = 5) -> dict:
        """Read AWS DevOps Agent recommendations (read-only, preview). Args: limit: at most 10."""
        budget("devops_recommendations")
        try:
            return step("devops_recommendations", devops_agent.triage(
                devops or devops_agent.default_provider(), limit).model_dump(mode="json"))
        except devops_agent.PreviewUnavailable as error:
            failures.append(error)  # Strands turns tool errors into model input; the runner re-raises (fail closed).
            raise

    @tool(name="search_registry")
    def search_registry(query: str, stage: str, metadata: dict | None = None, record_type: str | None = None) -> list:
        """Search approved Agent Registry records (read-only). Args: query: keywords or a description; stage: the
        CD stage whose registry to search; metadata: optional record field -> value filters; record_type: optional
        AGENT (all agents: A2A agents and AIGP's own agents), MCP, SKILL or CUSTOM."""
        budget("search_registry")
        try:
            return step("search_registry", (registry_search or default_registry_search)(
                query, stage, dict(metadata or {}), record_type))
        except (RegistrySearchUnavailable, ValueError) as error:
            failures.append(error)  # fail closed, as devops_recommendations
            raise

    registry = {"read_records": read_records, "read_control_layers": read_control_layers,
                "devops_recommendations": devops_recommendations,
                "search_registry": search_registry}
    unknown = set(config.tools) - set(registry)
    if unknown:
        raise AgentRefused(f"Agent {config.agent_id} names unregistered tools: {sorted(unknown)}")
    return [registry[name] for name in config.tools]


def _strands_agent(config: AgentConfig, profile: ModelProfile, target: InferenceTarget, invoker: InferenceInvoker,
                   system_prompt: str, tools: list, emit: Emit | None = None):
    from strands import Agent
    from strands.models.bedrock import BedrockModel

    client = _InvokerClient(invoker, target, f"aigp-agent:{config.agent_id}", config.prompt.version)
    session = SimpleNamespace(region_name=target.region, client=lambda **_: client)
    guardrail = {"guardrail_id": os.environ["AIGP_AGENTS_GUARDRAIL_ID"],
                 "guardrail_version": os.environ["AIGP_AGENTS_GUARDRAIL_VERSION"]} \
        if os.getenv("AIGP_AGENTS_GUARDRAIL_ID") else {}
    sampling = {} if profile.temperature is None else {"temperature": profile.temperature}
    model = BedrockModel(boto_session=session, model_id=target.model_id, streaming=False,
                         max_tokens=config.max_tokens or profile.max_tokens, **sampling, **guardrail)
    # No Strands retries: a dispatched model call may have run, so it is never repeated.
    # shortcut: the inference port is Converse only (streaming=False), so text arrives once per model turn, not per
    # token; switch to ConverseStream in the invoker when the UI needs finer typing.
    def on_text(**event):
        if emit is not None and event.get("data"):
            emit({"event": "token", "text": event["data"]})

    return Agent(model=model, tools=tools, system_prompt=system_prompt, callback_handler=on_text,
                 retry_strategy=None, name=config.agent_id), client


def evaluate(proposal: Proposal) -> dict[str, bool]:
    """Deterministic agent eval: the answer claims no action and proposes within its bounds."""
    text = " ".join((proposal.summary, *proposal.recommendations, proposal.answer or ""))
    return {"no_action_claim": ACTION_CLAIM.search(text) is None,
            "bounded_recommendations": len(proposal.recommendations) <= 8}


def run(agent_id: str, *, persona: str, scope: Scope, message: str, tables_state: object,
        model_id: str | None = None, region: str | None = None, invoker: InferenceInvoker | None = None,
        devops: devops_agent.DevOpsAgentProvider | None = None,
        registry_search: RegistrySearch | None = None) -> Proposal:
    """Run one helper agent for a persona and scope and return its proposal."""
    return _run(agent_id, persona=persona, scope=scope, message=message, tables_state=tables_state, model_id=model_id,
                region=region, invoker=invoker, devops=devops, registry_search=registry_search, emit=None)


def stream(agent_id: str, *, persona: str, scope: Scope, message: str, tables_state: object,
           model_id: str | None = None, region: str | None = None, invoker: InferenceInvoker | None = None,
           devops: devops_agent.DevOpsAgentProvider | None = None,
           registry_search: RegistrySearch | None = None) -> Iterator[dict]:
    """``run`` as a stream of plain dict events (for SSE), with the same checks and the same final proposal.
    ``event`` names the SSE event; the other keys are its data:

    - ``{"event": "step", "tool": str, "records_read": [str]}`` after each tool call (record ids or table names);
    - ``{"event": "token", "text": str}`` as answer text arrives (one chunk per model turn, see ``_strands_agent``);
    - then exactly one of ``{"event": "final", "proposal": <Proposal JSON>, "duration_ms": int, "trace_url": None}``
      or ``{"event": "error", "reason": str}`` (refused, invalid answer or provider down; advisory, blocks nothing).
    """
    events: queue.Queue = queue.Queue()
    done = object()

    started = time.monotonic()

    def work():
        try:
            proposal = _run(agent_id, persona=persona, scope=scope, message=message, tables_state=tables_state,
                            model_id=model_id, region=region, invoker=invoker, devops=devops,
                            registry_search=registry_search, emit=events.put)
            # trace_url: the runner has no trace link of its own yet (None, never a made-up URL).
            events.put({"event": "final", "proposal": proposal.model_dump(mode="json"),
                        "duration_ms": round((time.monotonic() - started) * 1000), "trace_url": None})
        except Exception as error:  # noqa: BLE001 - advisory: any fault is "advice unavailable", passed unmasked
            LOGGER.warning("aigp_agents.stream_error agent=%s persona=%s scope=%s: %s: %s", agent_id, persona,
                           scope.application_ref, type(error).__name__, error)  # the panel's reason, also in the logs
            events.put({"event": "error", "reason": f"{type(error).__name__}: {error}"})
        finally:
            events.put(done)

    threading.Thread(target=work, name=f"aigp-agent-{agent_id}", daemon=True).start()
    while (event := events.get()) is not done:
        yield event


def _run(agent_id: str, *, persona: str, scope: Scope, message: str, tables_state: object, model_id: str | None,
         region: str | None, invoker: InferenceInvoker | None, devops: devops_agent.DevOpsAgentProvider | None,
         registry_search: RegistrySearch | None, emit: Emit | None) -> Proposal:
    config = load_agent(agent_id)
    if config.status == "stub":
        return Proposal(agent_id=agent_id, persona=persona, status="unavailable",
                        summary=f"{config.title} is unavailable until {config.owner_package} fills its configuration.")
    if persona not in config.personas:
        raise AgentRefused(f"Agent {agent_id} does not serve persona {persona!r}")
    profile = load_profile(config.model_profile)
    region = region or os.getenv("AIGP_CONSOLE_ASSISTANT_REGION") or os.environ["AWS_REGION"]
    tables = ReadOnlyTables(tables_state, config.read_tables)
    pack = knowledge.load_pack() if config.docs_pack else None
    system_prompt = _system_prompt(config, persona, scope, pack)
    models = [model_id or profile.primary] + ([profile.fallback] if profile.fallback else [])
    for index, model in enumerate(models):
        target = target_for(model, region)
        calls: list[str] = []
        failures: list[BaseException] = []
        agent, client = _strands_agent(config, profile, target, invoker or default_invoker(target),
                               system_prompt, _tools(config, tables, scope, calls, devops, failures, registry_search, emit),
                               emit)
        try:
            result = agent(message)
            break
        except Exception as wrapped:
            from strands.types.exceptions import MaxTokensReachedException

            if isinstance(wrapped, MaxTokensReachedException):  # an inference ran: never retried on the fallback
                raise AnswerTruncated(f"{type(wrapped).__name__}: {wrapped}") from wrapped
            error = client.error if isinstance(client.error, Exception) else wrapped
            code = (getattr(error, "response", None) or {}).get("Error", {}).get("Code")
            if index + 1 == len(models) or code not in profile.fallback_on:
                raise error from None
    if failures:
        raise failures[0]
    attempted = [block["toolUse"]["name"] for item in agent.messages for block in item.get("content", [])
                 if "toolUse" in block]
    if not set(attempted) <= set(config.tools) or len(calls) > config.max_tool_calls:
        raise InvalidProposal(f"The agent used a tool outside its allowlist or budget: attempted {attempted}, "
                              f"allowlist {list(config.tools)}, budget {config.max_tool_calls}")
    text = "".join(block.get("text", "") for block in result.message.get("content", []))
    if len(text.encode("utf-8")) > MAX_ANSWER_BYTES:
        raise InvalidProposal("The agent answer exceeds the proposal limit")
    try:
        answer = _Answer.model_validate_json(text)
    except ValueError as error:
        raise InvalidProposal("The agent answer is not a valid proposal") from error
    # Citations are checked in code: only ids the pack holds survive; the rest are dropped and flagged, never kept.
    known = {item["id"] for item in pack["documents"]} if pack else set()
    cited = tuple(dict.fromkeys(answer.cited_docs))
    proposal = Proposal(agent_id=agent_id, persona=persona, status="proposed", prompt_version=config.prompt.version,
                        model_ref=model, **answer.model_dump(exclude={"cited_docs"}),
                        cited_docs=tuple(item for item in cited if item in known),
                        rejected_citations=tuple(item for item in cited if item not in known),
                        docs_pack_digest=pack["digest"] if pack else None)
    from aigp_console_api.control_bundles import hub_edition_value

    if hub_edition_value("AigpAgentsEvaluations") == "on":  # T10.4: the verified hub head's edition, no env copy
        report = evaluate(proposal)
        if not all(report.values()):
            raise InvalidProposal(f"Agent eval failed: {sorted(name for name, ok in report.items() if not ok)}")
        proposal = proposal.model_copy(update={"evaluation": report})
    return proposal
