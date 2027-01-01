"""The LangGraph adapter in a real graph, with a scripted model. The `create_agent` tests need
`langchain`, which the repository does not install. To run them too:

    PYTHONPATH=. <env with langchain>/bin/python -m pytest -c /dev/null --rootdir=. \
        --noconftest tests/test_pay_adapters_langgraph.py"""

from __future__ import annotations

import asyncio
import itertools
from collections.abc import Callable, Sequence
from typing import Any

import pytest

pytest.importorskip("langgraph")
from langchain_core.language_models import BaseChatModel
from langchain_core.messages import AIMessage, BaseMessage, ToolMessage
from langchain_core.outputs import ChatGeneration, ChatResult
from langchain_core.tools import StructuredTool, tool
from langgraph.checkpoint.memory import InMemorySaver
from langgraph.errors import ParentCommand
from langgraph.graph import START, MessagesState, StateGraph
from langgraph.prebuilt import ToolNode
from langgraph.types import Command, interrupt
from pydantic import BaseModel

from scruple.pay.adapters import Gate, langgraph
from tests.pay_adapter_pause import CALL, NativePause, Resume, Rig
from tests.pay_conformance import Conformance, Ledger, gate, invoice

IDS = itertools.count()


def asks(calls: Sequence[dict[str, Any]], name: str = "pay_invoice") -> AIMessage:
    return AIMessage(
        "", tool_calls=[{"name": name, "args": c, "id": f"call_{next(IDS)}"} for c in calls]
    )


def graph(node: ToolNode, turns: Sequence[AIMessage], saver: Any = None) -> Any:
    """agent -> tools -> agent, until the script ends."""
    script = list(turns)

    def agent(state: MessagesState) -> dict[str, Any]:
        done = sum(isinstance(m, AIMessage) for m in state["messages"])
        return {"messages": [script[done] if done < len(script) else AIMessage("done")]}

    def route(state: MessagesState) -> str:
        last = state["messages"][-1]
        return "tools" if isinstance(last, AIMessage) and last.tool_calls else "__end__"

    g = StateGraph(MessagesState)
    g.add_node("agent", agent)
    g.add_node("tools", node)
    g.add_edge(START, "agent")
    g.add_conditional_edges("agent", route)
    g.add_edge("tools", "agent")
    return g.compile(checkpointer=saver)


def shown(state: dict[str, Any]) -> list[str]:
    return [str(m.content) for m in state["messages"] if isinstance(m, ToolMessage)]


def turns(calls: Sequence[dict[str, Any]], parallel: bool) -> list[AIMessage]:
    return [asks(calls)] if parallel else [asks([c]) for c in calls]


class Sync:
    def run(self, gate: Gate, tool: Callable[..., Any], calls: Sequence[dict[str, Any]],
            parallel: bool = False) -> list[str]:  # fmt: skip
        node = ToolNode([tool], wrap_tool_call=langgraph.wrap_tool_call({"pay_invoice": gate}))
        return shown(graph(node, turns(calls, parallel)).invoke({"messages": []}))


class Async:
    def run(self, gate: Gate, tool: Callable[..., Any], calls: Sequence[dict[str, Any]],
            parallel: bool = False) -> list[str]:  # fmt: skip
        node = ToolNode([tool], awrap_tool_call=langgraph.awrap_tool_call({"pay_invoice": gate}))
        return shown(asyncio.run(graph(node, turns(calls, parallel)).ainvoke({"messages": []})))


class Scripted(BaseChatModel):
    script: list[AIMessage]

    @property
    def _llm_type(self) -> str:
        return "scripted"

    def bind_tools(self, tools: Any, **_: Any) -> Any:
        return self

    def _generate(self, messages: list[BaseMessage], *_: Any, **__: Any) -> ChatResult:
        done = sum(isinstance(m, AIMessage) for m in messages)
        m = self.script[done] if done < len(self.script) else AIMessage("done")
        return ChatResult(generations=[ChatGeneration(message=m)])


class CreateAgent:
    def run(self, gate: Gate, tool: Callable[..., Any], calls: Sequence[dict[str, Any]],
            parallel: bool = False) -> list[str]:  # fmt: skip
        create_agent = pytest.importorskip("langchain.agents").create_agent
        agent = create_agent(
            Scripted(script=turns(calls, parallel)),
            [tool],
            middleware=[langgraph.middleware({"pay_invoice": gate})],
        )
        return shown(agent.invoke({"messages": [("user", "pay")]}))


class TestSync(Conformance):
    harness = Sync()


class TestAsync(Conformance):
    harness = Async()


class TestCreateAgent(Conformance):
    harness = CreateAgent()


def approver(answer: Any) -> str:
    return answer.get("by") or "" if answer["yes"] else ""


class Pausing:
    def pause(self, gate: Gate, tool: Any, args: dict[str, Any]) -> Resume | None:
        saver, config = InMemorySaver(), {"configurable": {"thread_id": "t"}}
        turn = asks([args])

        def build(gate: Gate, tool: Any) -> Any:
            wrap = langgraph.wrap_tool_call({"pay_invoice": gate}, approver=approver)
            return graph(ToolNode([tool], wrap_tool_call=wrap), [turn], saver)

        out = build(gate, tool).invoke({"messages": []}, config)
        if "__interrupt__" not in out:
            return None
        asked = out["__interrupt__"][0].value
        assert asked["args"]["amount_cents"] == args["amount_cents"]
        assert "need a person" in asked["why"]

        def resume(gate: Gate, tool: Any, by: str | None, yes: bool) -> str:
            said = {"payment": asked["payment"], "by": by, "yes": yes}
            answer: Command[Any] = Command(resume=said)
            return shown(build(gate, tool).invoke(answer, config))[-1]

        return resume


class TestPause(NativePause):
    harness = Pausing()


def test_an_answer_for_another_payment_approves_nothing() -> None:
    rig, config = Rig(), {"configurable": {"thread_id": "t"}}
    wrap = langgraph.wrap_tool_call({"pay_invoice": rig.gate}, approver=lambda a: "maria")
    calls = [CALL, {**CALL, "invoice_id": "INV-2"}]
    g = graph(ToolNode([rig.pay_invoice], wrap_tool_call=wrap), [asks(calls)], InMemorySaver())
    g.invoke({"messages": []}, config)
    answer: Any
    for answer in ({"payment": "other"}, True):
        out = g.invoke(Command(resume=answer), config)
    assert rig.paid == []
    assert any("not for this payment" in s for s in shown(out))


def one(node: ToolNode, args: dict[str, Any], name: str = "pay_invoice") -> ToolMessage:
    out = graph(node, [asks([args], name)]).invoke({"messages": []})
    return next(m for m in out["messages"] if isinstance(m, ToolMessage))


def node(g: Gate, *tools: Any, name: str = "pay_invoice", **k: Any) -> ToolNode:
    return ToolNode(list(tools), wrap_tool_call=langgraph.wrap_tool_call({name: g}), **k)


def test_arguments_the_tool_would_refuse_do_not_lock_the_invoice(tmp_path: Any) -> None:
    g, ledger = gate(), Ledger(tmp_path / "sent")
    bad = one(node(g, ledger.pay_invoice), {"invoice_id": "INV-1", "amount_cents": [1]})
    assert bad.status == "error"
    assert "cannot take these arguments" in str(bad.content)
    assert one(node(g, ledger.pay_invoice), invoice()).status == "success"


def test_the_tools_own_defaults_are_checked() -> None:
    ran = []

    @tool
    def pay_invoice(invoice_id: str, supplier: str, amount_cents: int, account: str = "US9") -> str:
        """Pay."""
        ran.append(account)
        return "sent"

    seen = one(
        node(gate(), pay_invoice),
        {"invoice_id": "INV-1", "supplier": "s1", "amount_cents": 1},
    )
    assert "not the one on file" in str(seen.content)
    assert ran == []


def test_a_timeout_langgraph_turns_into_text_is_unknown() -> None:
    ran = []

    def pay_invoice(invoice_id: str, supplier: str, account: str, amount_cents: int) -> str:
        """Pay."""
        ran.append(1)
        raise TimeoutError("read timed out")

    g = gate()
    for handle in (True, False):  # the framework catches it, or lets it out
        seen = one(node(g, pay_invoice, handle_tool_errors=handle), invoice())
        assert "may have gone through" in str(seen.content)
        assert seen.status == "error"
    assert ran == [1]


def test_a_tool_that_pauses_the_graph_itself_pays_once_when_resumed() -> None:
    ran = []

    def pay_invoice(invoice_id: str, supplier: str, account: str, amount_cents: int) -> str:
        """Pay."""
        ran.append(interrupt("which card?"))
        return "sent"

    g = graph(node(gate(), pay_invoice), [asks([invoice()])], InMemorySaver())
    config = {"configurable": {"thread_id": "t"}}
    assert g.invoke({"messages": []}, config)["__interrupt__"][0].value == "which card?"
    assert shown(g.invoke(Command(resume="blue"), config)) == ["sent"]
    assert ran == ["blue"]


def test_a_tool_that_pays_and_hands_off_is_not_paid_again() -> None:
    """A hand-off leaves the tool the same way a pause does, but the tool does not run again."""
    sent, g = list[int](), gate()

    def pay_invoice(invoice_id: str, supplier: str, account: str, amount_cents: int) -> str:
        """Pay."""
        sent.append(1)
        raise ParentCommand(Command(graph=Command.PARENT, goto="done"))

    with pytest.raises(ParentCommand):
        one(node(g, pay_invoice), invoice())
    assert "Do not pay again" in str(one(node(g, pay_invoice), invoice()).content)
    assert sent == [1]


def test_a_payment_tool_with_no_check_is_reported(
    tmp_path: Any, caplog: pytest.LogCaptureFixture
) -> None:
    one(node(gate(), Ledger(tmp_path / "sent").pay_invoice, name="pay_invoce"), invoice())
    assert "'pay_invoice' sounds like a payment and runs with no check" in caplog.text


def test_other_tools_and_missing_tools() -> None:
    def look(x: int) -> int:
        """Look."""
        return x

    assert one(node(gate(), look), {"x": 3}, "look").content == "3"
    assert "no such tool" in str(one(node(gate(), look), {}).content)


def test_a_tool_with_a_json_schema_is_checked_on_its_raw_arguments(tmp_path: Any) -> None:
    class Args(BaseModel):
        invoice_id: str
        supplier: str
        account: str
        amount_cents: int

    ledger = Ledger(tmp_path / "sent")
    t = StructuredTool.from_function(
        ledger.pay_invoice, name="pay_invoice", args_schema=Args.model_json_schema()
    )
    assert "sent" in str(one(node(gate(), t), invoice()).content)
    assert len(ledger.lines) == 1


def test_async_pause_and_other_tools() -> None:
    rig, config = Rig(), {"configurable": {"thread_id": "t"}}

    async def look(x: int) -> int:
        """Look."""
        return x

    wrap = langgraph.awrap_tool_call({"pay_invoice": rig.gate}, approver=approver)
    g = graph(
        ToolNode([rig.pay_invoice, look], awrap_tool_call=wrap),
        [asks([{"x": 3}], "look"), asks([CALL])],
        InMemorySaver(),
    )

    async def main() -> list[str]:
        out = await g.ainvoke({"messages": []}, config)
        answer = {"payment": out["__interrupt__"][0].value["payment"], "by": "maria", "yes": True}
        return shown(await g.ainvoke(Command(resume=answer), config))

    seen = asyncio.run(main())
    assert seen[0] == "3"
    assert "tr_1" in seen[1]
    assert rig.paid == ["INV-1"]
