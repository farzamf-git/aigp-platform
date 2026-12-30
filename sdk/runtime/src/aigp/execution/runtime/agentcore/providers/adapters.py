"""Provider-neutral dispatch adapters for already-selected runtime hosts."""

from __future__ import annotations

import inspect
from collections.abc import Awaitable, Callable, Mapping
from typing import Any

from aigp.shared.contracts.execution import (
    RuntimeHostKind,
    RuntimeHostTarget,
    RuntimeInvocation,
)
from aigp.shared.contracts.execution.models import RuntimeResponse
from aigp.shared.contracts.execution.ports import RuntimeHostAdapter

LocalInvoke = Callable[[RuntimeInvocation], RuntimeResponse | Awaitable[RuntimeResponse]]
RuntimeDispatchAuthority = Callable[[RuntimeHostTarget, RuntimeInvocation], None]
RuntimeDispatchEvidence = Callable[[str, Mapping[str, str]], None]


async def _await_if_needed(value: Any) -> Any:
    return await value if inspect.isawaitable(value) else value


class RuntimeHostDispatcher:
    """Dispatch to a provider adapter without performing discovery or routing."""

    def __init__(
        self,
        adapters: Mapping[RuntimeHostKind, RuntimeHostAdapter],
        *,
        authority: RuntimeDispatchAuthority | None = None,
        evidence: RuntimeDispatchEvidence | None = None,
    ) -> None:
        self._adapters = dict(adapters)
        self._authority = authority
        self._evidence = evidence
        if not self._adapters:
            raise ValueError("at least one runtime host adapter is required")

    def invoke(self, target: RuntimeHostTarget, invocation: RuntimeInvocation) -> RuntimeResponse:
        self._before(target, invocation)
        try:
            adapter = self._adapters[target.kind]
        except KeyError as exc:
            raise LookupError(f"no runtime adapter is registered for {target.kind.value}") from exc
        result = adapter.invoke(target, invocation)
        self._after(target, result)
        return result

    async def ainvoke(
        self,
        target: RuntimeHostTarget,
        invocation: RuntimeInvocation,
    ) -> RuntimeResponse:
        self._before(target, invocation)
        try:
            adapter = self._adapters[target.kind]
        except KeyError as exc:
            raise LookupError(f"no runtime adapter is registered for {target.kind.value}") from exc
        result = await adapter.ainvoke(target, invocation)
        self._after(target, result)
        return result

    def _before(self, target: RuntimeHostTarget, invocation: RuntimeInvocation) -> None:
        if self._authority is not None:
            self._authority(target, invocation)
        self._emit(
            "runtime.dispatch.accepted",
            {
                "runtime.host": target.kind.value,
                "runtime.target": target.name,
                "runtime.protocol": target.protocol.value,
            },
        )

    def _after(self, target: RuntimeHostTarget, response: RuntimeResponse) -> None:
        self._emit(
            "runtime.dispatch.completed",
            {
                "runtime.host": target.kind.value,
                "runtime.target": target.name,
                "runtime.status_class": f"{response.status_code // 100}xx",
            },
        )

    def _emit(self, event: str, attributes: Mapping[str, str]) -> None:
        if self._evidence is None:
            return
        try:
            self._evidence(event, attributes)
        except Exception:
            return


class AgentCoreHostAdapter:
    """Bind the existing direct AgentCore invoker to the common host contract."""

    def __init__(self, invoker: Any) -> None:
        self._invoker = invoker

    @staticmethod
    def _bound(target: RuntimeHostTarget, invocation: RuntimeInvocation) -> RuntimeInvocation:
        if target.kind is not RuntimeHostKind.AGENTCORE or target.runtime is None:
            raise ValueError("AgentCore adapter requires an AgentCore runtime target")
        return invocation.model_copy(
            update={"runtime": target.runtime, "protocol": target.protocol}
        )

    def invoke(self, target: RuntimeHostTarget, invocation: RuntimeInvocation) -> RuntimeResponse:
        return self._invoker.invoke(self._bound(target, invocation))

    async def ainvoke(
        self,
        target: RuntimeHostTarget,
        invocation: RuntimeInvocation,
    ) -> RuntimeResponse:
        return await self._invoker.ainvoke(self._bound(target, invocation))


class LocalHostAdapter:
    """Explicit local/test adapter with no cloud provider dependency."""

    def __init__(self, invoke: LocalInvoke) -> None:
        self._invoke = invoke

    def invoke(self, target: RuntimeHostTarget, invocation: RuntimeInvocation) -> RuntimeResponse:
        if target.kind is not RuntimeHostKind.LOCAL:
            raise ValueError("local adapter requires a local runtime target")
        result = self._invoke(invocation)
        if inspect.isawaitable(result):
            raise RuntimeError("async local transport must be called through ainvoke")
        return result

    async def ainvoke(
        self,
        target: RuntimeHostTarget,
        invocation: RuntimeInvocation,
    ) -> RuntimeResponse:
        if target.kind is not RuntimeHostKind.LOCAL:
            raise ValueError("local adapter requires a local runtime target")
        return await _await_if_needed(self._invoke(invocation))
