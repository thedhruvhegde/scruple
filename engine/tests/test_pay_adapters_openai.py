"""The OpenAI Agents adapter in the real SDK, with a fake model. See the module for the command."""

# mypy: disable-error-code="import-not-found,import-untyped,name-defined"
from __future__ import annotations

import asyncio
import json
from collections.abc import Callable, Sequence
from typing import Any
from uuid import uuid4

import pytest

agents = pytest.importorskip("agents", reason="openai-agents is not installed")
if not hasattr(agents, "Runner"):
    pytest.skip("another package is called agents", allow_module_level=True)

from openai.types.responses import (  # noqa: E402
    ResponseFunctionToolCall,
    ResponseOutputMessage,
    ResponseOutputText,
)

from scruple.pay import PayError  # noqa: E402
from scruple.pay.adapters import Gate, openai  # noqa: E402
from tests.pay_adapter_pause import CALL, NativePause, Resume, Rig, Tool  # noqa: E402
from tests.pay_conformance import Conformance  # noqa: E402

agents.set_tracing_disabled(True)


class Model(agents.Model):  # type: ignore[misc]
    """Asks for each turn's calls in order, then stops. Keeps what it was shown."""

    def __init__(self, turns: Sequence[Sequence[dict[str, Any]]], name: str = "pay_invoice"):
        self.turns, self.name = list(turns), name
        self.seen: list[str] = []

    async def get_response(self, system_instructions: Any, input: Any, *a: Any, **k: Any) -> Any:
        self.seen = [str(i["output"]) for i in input if isinstance(i, dict) and "output" in i]
        out: list[Any] = []
        for args in self.turns.pop(0) if self.turns else []:
            out.append(ResponseFunctionToolCall(
                arguments=json.dumps(args), call_id=uuid4().hex, name=self.name,
                type="function_call"))  # fmt: skip
        if not out:
            text = ResponseOutputText(text="done", type="output_text", annotations=[])
            out = [ResponseOutputMessage(id="m", content=[text], role="assistant",
                                         status="completed", type="message")]  # fmt: skip
        return agents.ModelResponse(output=out, usage=agents.Usage(), response_id=None)

    def stream_response(self, *a: Any, **k: Any) -> Any:
        raise NotImplementedError


def turns(calls: Sequence[dict[str, Any]], parallel: bool) -> list[list[dict[str, Any]]]:
    return [list(calls)] if parallel else [[c] for c in calls]


class OpenAI:
    def run(self, gate: Gate, tool: Callable[..., Any], calls: Sequence[dict[str, Any]],
            parallel: bool = False) -> list[str]:  # fmt: skip
        model = Model(turns(calls, parallel))
        guarded = openai.guard_tool(gate, agents.function_tool(tool))
        agents.Runner.run_sync(agents.Agent(name="a", model=model, tools=[guarded]), "pay")
        return model.seen


class TestOpenAI(Conformance):
    harness = OpenAI()


class Pausing:
    always = False

    def pause(self, gate: Gate, tool: Tool, args: dict[str, Any]) -> Resume | None:
        def agent(gate: Gate, tool: Tool, todo: list[list[dict[str, Any]]]) -> Any:
            guarded = openai.guard_tool(
                gate, agents.function_tool(tool), approver=lambda ctx: ctx.context["by"]
            )
            return agents.Agent(name="a", model=Model(todo), tools=[guarded])

        result = agents.Runner.run_sync(
            agent(gate, tool, [[{**args, "note": ""}]]), "pay", context={}
        )
        if not result.interruptions:
            return None
        saved = json.dumps(result.to_state().to_json())

        def resume(gate: Gate, tool: Tool, by: str | None, yes: bool) -> str:
            a = agent(gate, tool, [])
            context = {} if by is None else {"by": by}
            state = asyncio.run(agents.RunState.from_json(
                a, json.loads(saved), context_override=context))  # fmt: skip
            item = state.get_interruptions()[0]
            if yes:
                state.approve(item, always_approve=self.always)
            else:
                state.reject(item)
            agents.Runner.run_sync(a, state)
            return "\n".join(a.model.seen)

        return resume


class TestOpenAIPause(NativePause):
    harness = Pausing()

    def test_always_approve_is_not_a_yes_to_one_payment(self) -> None:
        rig = Rig()
        harness = Pausing()
        harness.always = True
        resume = harness.pause(rig.gate, rig.pay_invoice, dict(CALL))
        assert resume is not None
        assert "Held" in resume(rig.gate, rig.pay_invoice, "maria", True)
        assert rig.paid == []


def guarded(rig: Rig, fn: Tool, calls: list[dict[str, Any]], **options: Any) -> list[str]:
    model = Model([[c] for c in calls], name=fn.__name__)
    tool = openai.guard_tool(rig.gate, agents.function_tool(fn, **options))
    agents.Runner.run_sync(agents.Agent(name="a", model=model, tools=[tool]), "pay")
    return model.seen


def test_a_tool_that_times_out_is_unknown_and_not_called_again() -> None:
    """The SDK turns an error into a polite string. It must not look like a payment."""
    rig = Rig()

    def pay(invoice_id: str, supplier: str, account: str, amount_cents: int) -> str:
        rig.paid.append(invoice_id)
        raise TimeoutError("no answer")

    seen = guarded(rig, pay, [{**CALL, "amount_cents": 100}] * 2)
    assert rig.paid == ["INV-1"]
    assert all("Do not pay again" in s for s in seen) and len(seen) == 2


def test_the_sdk_timeout_cancels_but_never_pays_twice() -> None:
    rig = Rig()

    async def pay(invoice_id: str, supplier: str, account: str, amount_cents: int) -> str:
        rig.paid.append(invoice_id)
        await asyncio.Event().wait()
        return "never"

    small = {**CALL, "amount_cents": 100}
    assert "timed out" in guarded(rig, pay, [small], timeout=0.5)[0]
    assert "Do not pay again" in guarded(rig, pay, [small])[0]
    assert rig.paid == ["INV-1"]


def test_arguments_the_tool_would_refuse_reserve_nothing() -> None:
    rig = Rig()
    bad = {k: v for k, v in CALL.items() if k != "account"}
    seen = guarded(rig, rig.pay_invoice, [bad, {**CALL, "amount_cents": 100, "note": ""}])
    assert rig.paid == ["INV-1"] and "error" in seen[0] and "tr_1" in seen[1]


def test_the_tool_keeps_its_context_settings_and_schema() -> None:
    got: list[Any] = []

    async def pay(ctx: agents.RunContextWrapper[Any], invoice_id: str, supplier: str,
                  account: str, amount_cents: int) -> str:  # fmt: skip
        """Pay an invoice."""
        got.append(ctx.context)
        return "ok"

    rig = Rig()
    plain = agents.function_tool(pay, name_override="wire", timeout=9)
    tool = openai.guard_tool(rig.gate, plain)
    assert (tool.name, tool.description, tool.timeout_seconds) == ("wire", "Pay an invoice.", 9)
    assert tool.params_json_schema == plain.params_json_schema
    model = Model([[{**CALL, "amount_cents": 100}]], name="wire")
    agents.Runner.run_sync(agents.Agent(name="a", model=model, tools=[tool]), "x", context="mine")
    assert got == ["mine"] and model.seen == ["ok"]


def test_only_function_tools_are_taken_and_only_once() -> None:
    rig = Rig()
    with pytest.raises(PayError, match="function_tool"):
        openai.guard_tool(rig.gate, agents.WebSearchTool())
    once = openai.guard_tool(rig.gate, agents.function_tool(rig.pay_invoice))
    with pytest.raises(PayError, match="already has a check"):
        openai.guard_tool(rig.gate, once)
