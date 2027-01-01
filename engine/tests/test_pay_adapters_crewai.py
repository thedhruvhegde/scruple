"""The CrewAI adapter in the real framework, with a fake model. See the module for the command."""

# mypy: disable-error-code="import-not-found,import-untyped,name-defined"
from __future__ import annotations

import json
import os
from collections.abc import Callable, Sequence
from typing import Any
from uuid import uuid4

import pytest

os.environ.setdefault("CREWAI_DISABLE_TELEMETRY", "true")
os.environ.setdefault("CREWAI_TRACING_ENABLED", "false")
pytest.importorskip("crewai", reason="crewai is not installed")

from crewai import Agent, BaseLLM, Crew, Task
from crewai.tools import BaseTool, tool

from scruple.pay.adapters import Gate, crewai
from tests.pay_adapter_pause import CALL, Rig
from tests.pay_conformance import Conformance


class Model(BaseLLM):  # type: ignore[misc]
    """Asks for each turn's calls in order, then stops. Keeps what it was shown."""

    native: bool = True
    todo: list[list[dict[str, Any]]]
    seen: list[str]

    def supports_function_calling(self) -> bool:
        return self.native

    def call(self, messages: Any, *a: Any, **k: Any) -> Any:
        if self.native:
            self.seen = [str(m["content"]) for m in messages if m.get("role") == "tool"]
        else:
            self.seen = ["\n".join(str(m["content"]) for m in messages)]
        if not self.todo:
            return "done" if self.native else "Thought: ok\nFinal Answer: done"
        calls = self.todo.pop(0)
        if not self.native:
            return f"Thought: pay\nAction: pay_invoice\nAction Input: {json.dumps(calls[0])}"
        return [{"id": uuid4().hex, "type": "function",
                 "function": {"name": "pay_invoice", "arguments": json.dumps(c)}}
                for c in calls]  # fmt: skip


def crew(guarded: Any, todo: list[list[dict[str, Any]]], native: bool = True) -> Model:
    model = Model(model="fake", native=native, todo=todo, seen=[])
    agent = Agent(role="payer", goal="pay", backstory="pays", llm=model, tools=[guarded])
    job = Task(description="Pay the invoice", expected_output="done", agent=agent)
    Crew(agents=[agent], tasks=[job], cache=True).kickoff()
    return model


class CrewAI:
    def run(self, gate: Gate, fn: Callable[..., Any], calls: Sequence[dict[str, Any]],
            parallel: bool = False) -> list[str]:  # fmt: skip
        guarded = crewai.guard_tool(gate, tool(fn))
        return crew(guarded, [list(calls)] if parallel else [[c] for c in calls]).seen


class TestCrewAI(Conformance):
    harness = CrewAI()


def test_an_old_hold_is_not_repeated_from_the_cache() -> None:
    rig = Rig()
    guarded = crewai.guard_tool(rig.gate, tool(rig.pay_invoice))
    real = guarded.func

    def approve_after(*a: Any, **k: Any) -> Any:
        out = real(*a, **k)
        rig.gate.approve(dict(CALL), "maria") if not rig.paid else None
        return out

    guarded.func = approve_after
    seen = crew(guarded, [[CALL], [CALL]]).seen
    assert "Held" in seen[0] and "tr_1" in seen[1] and rig.paid == ["INV-1"]


def test_a_model_that_writes_its_calls_as_text() -> None:
    """CrewAI runs tools through other code when the model has no tool calls of its own."""
    rig = Rig()
    guarded = crewai.guard_tool(rig.gate, tool(rig.pay_invoice))
    seen = crew(guarded, [[{**CALL, "account": "XX9"}]], native=False).seen
    assert rig.paid == [] and "Not the verified account" in seen[0]


class Wire(BaseTool):  # type: ignore[misc]
    name: str = "pay_invoice"
    description: str = "Pays."

    def _run(self, invoice_id: str, supplier: str, account: str, amount_cents: int) -> str:
        return f"sent {invoice_id}"


def test_a_tool_class_is_guarded_and_cannot_be_restored_unguarded() -> None:
    rig = Rig()
    guarded = crewai.guard_tool(rig.gate, Wire())
    small = {**CALL, "amount_cents": 100}
    assert crew(guarded, [[small], [{**CALL, "account": "XX9"}]]).seen[0] == "sent INV-1"
    from crewai.tools.base_tool import _resolve_tool_dict, save_tool

    again = _resolve_tool_dict(save_tool(guarded), {"from_checkpoint": True})
    with pytest.raises(RuntimeError, match="not restored"):
        again.run(**small)
