"""Retire an older generation (item 36): its stack is deleted, its record stays and reads ``retired``, audited once.
Retire refuses the only live generation of a display name. Hermetic: no AWS client."""
from __future__ import annotations

from types import SimpleNamespace

import pytest
from fastapi import HTTPException

from aigp_console_api import audit_chain
from aigp_console_api import use_case_registry as registry
from aigp_console_api.contracts import utc_now
from aigp_console_api.state import ConsoleState


def record(use_case_id: str, name: str = "Simple RAG") -> registry.UseCaseRecord:
    return registry.UseCaseRecord(
        use_case=registry.UseCase(id=use_case_id, use_case_ref=f"use-case:{use_case_id}",
                                  application_ref=f"application:{use_case_id}", display_name=name,
                                  generator=use_case_id),
        environments=("demo",), grants=registry.UseCaseGrants(), version=1, status="approved", reason="r",
        prepared_by="builder-1", prepared_at=utc_now(), approved_by="controller-1", approved_at=utc_now())


def world(*records: registry.UseCaseRecord) -> ConsoleState:
    state = ConsoleState()
    for item in records:
        state.use_cases[item.use_case.id] = item
        state.use_case_versions[registry.version_key(item.use_case.id, item.version)] = item
    return state


def test_retire_marks_the_older_generation_retired_keeps_the_record_and_audits_it():
    state = world(record("simple-rag"), record("simple-rag-g2"))
    retired = registry.retire(state, "simple-rag", "executor-1", "aigp-demo-uc-simple-rag")
    assert retired.status == state.use_cases["simple-rag"].status == "retired"
    assert state.use_case_versions[registry.version_key("simple-rag", 1)].status == "retired"
    assert state.use_cases["simple-rag-g2"].status == "approved"  # the current generation is untouched
    [entry] = audit_chain.chain(state, "use-case:simple-rag").records
    assert (entry.action, entry.actor_ref) == ("use-case.retire", "executor-1")
    with pytest.raises(HTTPException) as again:  # a retired generation is not live any more
        registry.retire_check(state, "simple-rag")
    assert again.value.status_code == 404


def test_retire_refuses_the_only_live_generation_of_a_display_name():
    state = world(record("simple-rag"), record("other", name="Other"))
    with pytest.raises(HTTPException) as refused:
        registry.retire_check(state, "simple-rag")
    assert refused.value.status_code == 409


def test_stack_retire_deletes_the_generations_stack_only():
    from aigp_console_api.native_deploy import StackDeploy

    calls = []
    cfn = SimpleNamespace(delete_stack=lambda StackName: calls.append(StackName))
    deploy = StackDeploy(session=lambda: SimpleNamespace(client=lambda _service: cfn), values=lambda _ref: {}, tags={})
    deploy.state = lambda _approval: "read back"  # the stack read is covered by the deploy state tests
    approval = SimpleNamespace(stack_artifact=SimpleNamespace(stack_name="aigp-demo-uc-simple-rag"))
    assert deploy.retire(approval) == "read back"
    assert calls == ["aigp-demo-uc-simple-rag"]
