"""Journey agents: the helper routes answer SSE on Accept: text/event-stream, cached by input digest."""
import json

import pytest
from fastapi.testclient import TestClient

from aigp_console_api import aigp_agents, build_review_routes
from aigp_console_api.main import create_app
from apps.console.api.tests.test_build_review import client, state  # noqa: F401 - fixtures

SSE = {"X-AIGP-Subject": "actor:test", "X-AIGP-Actions": "control:read", "X-AIGP-Scopes": "*",
       "Accept": "text/event-stream"}
BODY = {"persona": "control", "scope_ref": "application:reference", "question": "What conflicts?"}


def parse(body: str):
    return [(block.split("\n")[0].removeprefix("event: "), json.loads(block.split("\n")[1].removeprefix("data: ")))
            for block in body.strip().split("\n\n")]


@pytest.fixture
def streams(monkeypatch):
    calls = []
    build_review_routes._FINALS.clear()

    def fake(agent_id, *, persona, scope, message, tables_state, **_):
        calls.append((agent_id, persona, message))
        yield {"event": "step", "tool": "read_records", "records_read": ["drafts/draft:1"]}
        if message == "broken":
            yield {"event": "error", "reason": "InvalidProposal: The agent answer is not a valid proposal"}
            return
        yield {"event": "token", "text": "{"}
        proposal = aigp_agents.Proposal(agent_id=agent_id, persona=persona, status="proposed", summary="advice")
        yield {"event": "final", "proposal": proposal.model_dump(mode="json"), "duration_ms": 5, "trace_url": None}

    monkeypatch.setattr(aigp_agents, "stream", fake)
    return calls


def test_the_step_streams_steps_tokens_and_a_final_and_replays_it_from_cache(streams):
    http = TestClient(create_app())
    first = http.post("/v1/control/drafts/contradiction-check", json=BODY, headers=SSE)
    assert first.status_code == 200 and first.headers["content-type"].startswith("text/event-stream")
    assert [name for name, _ in parse(first.text)] == ["step", "token", "final"]
    again = http.post("/v1/control/drafts/contradiction-check", json=BODY, headers=SSE)
    assert [name for name, _ in parse(again.text)] == ["final"] and len(streams) == 1  # cached: not re-run
    http.post("/v1/control/drafts/contradiction-check", json={**BODY, "question": "Changed?"}, headers=SSE)
    assert len(streams) == 2  # a changed input re-runs


def test_a_failed_agent_is_one_error_event_and_is_not_cached(streams):
    http = TestClient(create_app())
    for _ in range(2):
        response = http.post("/v1/control/policy-drafting", json={**BODY, "question": "broken"}, headers=SSE)
        assert response.status_code == 200 and parse(response.text)[-1][0] == "error"
    assert len(streams) == 2


def test_authority_and_persona_are_checked_before_any_agent_runs(streams):
    http = TestClient(create_app())
    assert http.post("/v1/control/drafts/contradiction-check", json=BODY,
                     headers={**SSE, "X-AIGP-Actions": "fleet:read"}).status_code == 403
    assert http.post("/v1/control/policy-drafting", json={**BODY, "persona": "build"},
                     headers={**SSE, "X-AIGP-Actions": "build:read"}).status_code == 403
    assert streams == []


def test_build_sees_controls_that_apply_through_contradiction_check(streams):
    http = TestClient(create_app())
    response = http.post("/v1/control/drafts/contradiction-check", json={**BODY, "persona": "build"},
                         headers={**SSE, "X-AIGP-Actions": "build:read"})
    assert response.status_code == 200 and parse(response.text)[-1][0] == "final"


def test_build_review_streams_and_a_draft_outside_the_catalog_ends_in_an_error(client, monkeypatch):  # noqa: F811
    from apps.console.api.tests.test_build_review import ANSWER, body
    from apps.console.api.tests.test_build_review import text as reply

    http, model, _scopes = client
    build_review_routes._FINALS.clear()
    real = aigp_agents.stream
    monkeypatch.setattr(aigp_agents, "stream", lambda *args, **kwargs: real(*args, invoker=model, **kwargs))
    model.responses.append(reply(json.dumps({**ANSWER, "proposed_configuration": {"actions": ["s3:GetObject"]}})))
    good = http.post("/v1/build/reviews", json=body(agent="iam_review"), headers={"Accept": "text/event-stream"})
    assert [name for name, _ in parse(good.text)] == ["token", "final"]
    model.responses.append(reply(json.dumps({**ANSWER, "proposed_configuration": {"actions": ["s3:*"]}})))
    bad = http.post("/v1/build/reviews", json=body(agent="build_review", persona="control"),
                    headers={"Accept": "text/event-stream"})
    assert parse(bad.text)[-1][0] == "error" and "outside the Control catalog" in parse(bad.text)[-1][1]["reason"]
