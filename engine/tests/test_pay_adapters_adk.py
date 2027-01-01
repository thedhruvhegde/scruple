"""The Google ADK adapter in the real framework, with a fake model. See the module for the
command."""

# mypy: disable-error-code="import-not-found,import-untyped,name-defined"
from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator, Callable, Sequence
from typing import Any

import pytest

pytest.importorskip("google.adk", reason="google-adk is not installed")

from google.adk.agents import LlmAgent
from google.adk.models import BaseLlm, LlmResponse
from google.adk.runners import InMemoryRunner
from google.adk.tools import FunctionTool, ToolContext
from google.genai import types

from scruple.pay import PayError
from scruple.pay.adapters import Gate, adk
from tests.pay_adapter_pause import CALL, NativePause, Resume, Rig, Tool
from tests.pay_conformance import Conformance


class Model(BaseLlm):  # type: ignore[misc]
    """Asks for each turn's calls in order, then stops."""

    model: str = "fake"
    todo: list[list[dict[str, Any]]]

    async def generate_content_async(self, request: Any, stream: bool = False) -> Any:
        calls = self.todo.pop(0) if self.todo else []
        parts = [types.Part(function_call=types.FunctionCall(name="pay_invoice", args=c))
                 for c in calls] or [types.Part(text="done")]  # fmt: skip
        yield LlmResponse(content=types.Content(role="model", parts=parts))


class Session:
    """One conversation with an agent that has one tool."""

    def __init__(self, tool: Any, calls: Sequence[dict[str, Any]], parallel: bool = False):
        todo = [list(calls)] if parallel else [[c] for c in calls]
        self.agent = LlmAgent(name="a", model=Model(todo=todo), tools=[tool])
        self.runner = InMemoryRunner(agent=self.agent, app_name="a")
        asyncio.run(self.runner.session_service.create_session(
            app_name="a", user_id="u", session_id="s"))  # fmt: skip

    def say(self, *parts: Any) -> list[Any]:
        async def go() -> list[Any]:
            message = types.Content(role="user", parts=list(parts))
            events: AsyncIterator[Any] = self.runner.run_async(
                user_id="u", session_id="s", new_message=message)  # fmt: skip
            return [p async for e in events for p in (e.content.parts if e.content else [])]

        return asyncio.run(go())


def returned(parts: Sequence[Any]) -> list[str]:
    return [str(p.function_response.response) for p in parts if p.function_response]


class ADK:
    def run(self, gate: Gate, tool: Callable[..., Any], calls: Sequence[dict[str, Any]],
            parallel: bool = False) -> list[str]:  # fmt: skip
        session = Session(adk.guard_tool(gate, FunctionTool(tool)), calls, parallel)
        return returned(session.say(types.Part(text="pay")))


class TestADK(Conformance):
    harness = ADK()


class Pausing:
    def pause(self, gate: Gate, tool: Tool, args: dict[str, Any]) -> Resume | None:
        def guarded(gate: Gate, tool: Tool) -> Any:
            return adk.guard_tool(
                gate,
                FunctionTool(tool),
                approver=lambda ctx: ctx.tool_confirmation.payload["approved_by"],
            )

        session = Session(guarded(gate, tool), [args])
        parts = session.say(types.Part(text="pay"))
        asked = [p.function_call for p in parts if p.function_call
                 and p.function_call.name == "adk_request_confirmation"]  # fmt: skip
        if not asked:
            return None
        assert "need a person" in str(asked[0].args)

        def resume(gate: Gate, tool: Tool, by: str | None, yes: bool) -> str:
            session.agent.tools = [guarded(gate, tool)]
            answer = types.FunctionResponse(
                id=asked[0].id,
                name="adk_request_confirmation",
                response={"confirmed": yes, "payload": by and {"approved_by": by}},
            )
            return "\n".join(returned(session.say(types.Part(function_response=answer))))

        return resume


class TestADKPause(NativePause):
    harness = Pausing()


def guarded(rig: Rig, fn: Tool, calls: list[dict[str, Any]]) -> list[str]:
    fn.__name__ = "pay_invoice"
    session = Session(adk.guard_tool(rig.gate, FunctionTool(fn)), calls)
    return returned(session.say(types.Part(text="pay")))


def test_the_tool_keeps_its_context_and_its_schema() -> None:
    rig = Rig()

    def pay(invoice_id: str, supplier: str, account: str, amount_cents: int,
            tc: ToolContext) -> str:  # fmt: skip
        return f"user {tc.user_id}"

    plain, tool = FunctionTool(pay), adk.guard_tool(rig.gate, FunctionTool(pay))
    a, b = plain._get_declaration(), tool._get_declaration()
    assert a.parameters_json_schema == b.parameters_json_schema and a.parameters == b.parameters
    assert "user u" in guarded(rig, pay, [{**CALL, "amount_cents": 100}])[0]


def test_an_error_in_an_async_tool_is_unknown() -> None:
    rig = Rig()

    async def pay(invoice_id: str, supplier: str, account: str, amount_cents: int) -> str:
        rig.paid.append(invoice_id)
        raise TimeoutError("no answer")

    seen = guarded(rig, pay, [{**CALL, "amount_cents": 100}] * 2)
    assert rig.paid == ["INV-1"] and all("Do not pay again" in s for s in seen)


def test_other_kinds_of_tool_are_refused() -> None:
    from google.adk.tools import LongRunningFunctionTool

    rig = Rig()
    with pytest.raises(PayError, match="Pass a FunctionTool"):
        adk.guard_tool(rig.gate, LongRunningFunctionTool(rig.pay_invoice))
