"""The runner's stream: live steps and answer text, then exactly one final (or error), same checks as run()."""
import json

from aigp_console_api import aigp_agents
from apps.console.api.tests.test_aigp_agents import (  # noqa: F401 - state is a fixture
    ANSWER,
    SCOPE,
    RecordedModel,
    state,
    text,
    tool_use,
)


def events(state, model, **kwargs):  # noqa: F811
    return list(aigp_agents.stream("assistant", persona=kwargs.pop("persona", "build"), scope=SCOPE,
                                   message="Help me configure", tables_state=state, invoker=model, **kwargs))


def test_steps_then_tokens_then_one_final_with_the_same_proposal_as_run(state):  # noqa: F811
    streamed = events(state, RecordedModel(tool_use("read_records", table="systems", key="system:reference"),
                                           text(json.dumps(ANSWER))))
    assert [item["event"] for item in streamed] == ["step", "token", "final"]
    assert streamed[0] == {"event": "step", "tool": "read_records", "records_read": ["systems/system:reference"]}
    assert json.loads(streamed[1]["text"]) == ANSWER
    final = streamed[-1]
    assert set(final) == {"event", "proposal", "duration_ms", "trace_url"} and final["trace_url"] is None
    ran = aigp_agents.run("assistant", persona="build", scope=SCOPE, message="Help me configure", tables_state=state,
                          invoker=RecordedModel(tool_use("read_records", table="systems", key="system:reference"),
                                                text(json.dumps(ANSWER))))
    assert aigp_agents.Proposal.model_validate(final["proposal"]) == ran


def test_an_invalid_answer_or_unserved_persona_ends_in_one_error_event(state):  # noqa: F811
    invalid = events(state, RecordedModel(text("not json")))
    assert invalid[-1]["event"] == "error" and "not a valid proposal" in invalid[-1]["reason"]
    refused = events(state, RecordedModel(), persona="nobody")
    assert refused == [{"event": "error", "reason": "AgentRefused: Agent assistant does not serve persona 'nobody'"}]
