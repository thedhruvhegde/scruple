"""The Pydantic AI adapter in the real framework, with its `FunctionModel`. See the module for
the command."""

# mypy: disable-error-code="import-not-found,import-untyped,name-defined"
from __future__ import annotations

import asyncio
from collections.abc import Callable, Sequence
from typing import Any

import pytest

pai = pytest.importorskip("pydantic_ai", reason="pydantic-ai is not installed")

from pydantic_ai.messages import (  # noqa: E402
    ModelMessagesTypeAdapter,
    ModelResponse,
    TextPart,
    ToolCallPart,
    ToolReturnPart,
)
from pydantic_ai.models.function import FunctionModel  # noqa: E402

from scruple.pay.adapters import Gate, pydantic_ai  # noqa: E402
from tests.pay_adapter_pause import CALL, NativePause, Resume, Rig, Tool  # noqa: E402
from tests.pay_conformance import Conformance  # noqa: E402


def returned(messages: Sequence[Any]) -> list[str]:
    return [str(p.content) for m in messages for p in m.parts if isinstance(p, ToolReturnPart)]


def model(calls: Sequence[dict[str, Any]], parallel: bool = False) -> Any:
    """Asks for each call in order, then stops."""
    todo = [list(calls)] if parallel else [[c] for c in calls]

    def reply(messages: Any, info: Any) -> Any:
        if not todo:
            return ModelResponse(parts=[TextPart("done")])
        return ModelResponse(parts=[ToolCallPart("pay_invoice", c) for c in todo.pop(0)])

    return FunctionModel(reply)


class PydanticAI:
    def run(self, gate: Gate, tool: Callable[..., Any], calls: Sequence[dict[str, Any]],
            parallel: bool = False) -> list[str]:  # fmt: skip
        guarded = pydantic_ai.guard_tool(gate, pai.Tool(tool))
        agent = pai.Agent(model(calls, parallel), tools=[guarded])
        return returned(agent.run_sync("pay").all_messages())


class TestPydanticAI(Conformance):
    harness = PydanticAI()


class Pausing:
    def pause(self, gate: Gate, tool: Tool, args: dict[str, Any]) -> Resume | None:
        def agent(gate: Gate, tool: Tool, calls: list[dict[str, Any]]) -> Any:
            guarded = pydantic_ai.guard_tool(
                gate, pai.Tool(tool), approver=lambda ctx: ctx.tool_call_metadata["approved_by"]
            )
            return pai.Agent(
                model(calls), tools=[guarded], output_type=[str, pai.DeferredToolRequests]
            )

        result = agent(gate, tool, [args]).run_sync("pay")
        if not isinstance(result.output, pai.DeferredToolRequests):
            return None
        saved = result.all_messages_json()
        [call] = result.output.approvals
        assert "need a person" in result.output.metadata[call.tool_call_id]["reason"]

        def resume(gate: Gate, tool: Tool, by: str | None, yes: bool) -> str:
            answer = pai.DeferredToolResults(
                approvals={call.tool_call_id: yes},
                metadata={} if by is None else {call.tool_call_id: {"approved_by": by}},
            )
            out = agent(gate, tool, []).run_sync(
                message_history=ModelMessagesTypeAdapter.validate_json(saved),
                deferred_tool_results=answer,
            )
            return "\n".join(returned(out.all_messages()))

        return resume


class TestPydanticAIPause(NativePause):
    harness = Pausing()


def guarded(rig: Rig, fn: Tool, calls: list[dict[str, Any]], **options: Any) -> list[str]:
    tool = pydantic_ai.guard_tool(rig.gate, pai.Tool(fn, name="pay_invoice", **options))
    return returned(pai.Agent(model(calls), tools=[tool]).run_sync("pay").all_messages())


def test_the_framework_timeout_never_pays_twice() -> None:
    """Pydantic AI answers a timeout by asking the model to try again."""
    rig = Rig()

    async def pay(invoice_id: str, supplier: str, account: str, amount_cents: int) -> str:
        rig.paid.append(invoice_id)
        await asyncio.Event().wait()
        return "never"

    small = {**CALL, "amount_cents": 100}
    seen = guarded(rig, pay, [small, small], timeout=0.05)
    assert rig.paid == ["INV-1"] and "Do not pay again" in seen[-1]


def test_the_tool_keeps_its_context() -> None:
    rig = Rig()

    def pay(ctx: pai.RunContext[Any], invoice_id: str, supplier: str, account: str,
            amount_cents: int) -> str:  # fmt: skip
        return f"call {ctx.tool_name}"

    assert guarded(rig, pay, [{**CALL, "amount_cents": 100}]) == ["call pay_invoice"]
