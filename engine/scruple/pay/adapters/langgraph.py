"""LangGraph and LangChain: a check around the tools a `ToolNode` runs.

    ToolNode(tools, wrap_tool_call=wrap_tool_call({"pay_invoice": Gate(pay, FIELDS)}))
    create_agent(model, tools, middleware=[..., middleware({"pay_invoice": gate})])  # last

Give `awrap_tool_call` too if the graph runs with `ainvoke`. With `approver=`, a held payment
pauses the graph. The interrupt's value has `payment`, `tool`, `args` and `why`. Resume with a
mapping which repeats `payment`; `approver` gets that mapping and returns the person's name:

    graph.invoke(Command(resume={"payment": shown["payment"], "by": "Ana"}), config)

Get the name from your own sign-in, not from the model. The name in `gates` must be the tool's
name: a tool that sounds like a payment and is not in `gates` is logged as a warning.

A guarded tool may pause the graph itself with `interrupt`, but only before it pays. LangGraph
runs it again from the top when the graph resumes. Tested with langgraph 1.2.20 and
1.3.6, and for `middleware` with langchain 1.7.1."""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Awaitable, Callable, Mapping
from typing import TYPE_CHECKING, Any

from ..model import PayError
from .fields import Args, read_text, sounds_like_paying
from .gate import Gate, Reply, Said

if TYPE_CHECKING:
    from langgraph.prebuilt.tool_node import ToolCallRequest

Approver = Callable[[Mapping[str, Any]], str]
Gates = Mapping[str, Gate]
log = logging.getLogger("scrumple")


def wrap_tool_call(gates: Gates, *, approver: Approver | None = None) -> Callable[..., Any]:
    from langgraph.errors import GraphInterrupt

    def wrap(request: ToolCallRequest, handler: Callable[[ToolCallRequest], Any]) -> Any:
        gate = _gate(gates, request.tool_call["name"])
        if gate is None:
            return handler(request)
        args = _args(request)
        if isinstance(args, str):
            return _message(request, args)
        held = gate.ask(args) if approver is not None else None
        if held is not None and (no := _ask(request, gate, args, held, approver)) is not None:
            return _message(request, no)

        def run() -> Said:
            try:
                return _said(handler(request))
            except GraphInterrupt as e:  # it will run again from the top, so it has not paid
                raise PayError("paused", "The tool paused the graph") from e

        return _answer(request, gate.call(args, run))

    return wrap


def awrap_tool_call(gates: Gates, *, approver: Approver | None = None) -> Callable[..., Any]:
    from langgraph.errors import GraphInterrupt

    async def wrap(
        request: ToolCallRequest, handler: Callable[[ToolCallRequest], Awaitable[Any]]
    ) -> Any:
        gate = _gate(gates, request.tool_call["name"])
        if gate is None:
            return await handler(request)
        args = _args(request)
        if isinstance(args, str):
            return _message(request, args)
        held = await asyncio.to_thread(gate.ask, args) if approver is not None else None
        if held is not None and (no := _ask(request, gate, args, held, approver)) is not None:
            return _message(request, no)

        async def run() -> Said:
            try:
                return _said(await handler(request))
            except GraphInterrupt as e:  # it will run again from the top, so it has not paid
                raise PayError("paused", "The tool paused the graph") from e

        return _answer(request, await gate.acall(args, run))

    return wrap


def middleware(gates: Gates, *, approver: Approver | None = None) -> Any:
    """For `create_agent`. List it last, so that nothing changes the arguments after the check."""
    from langchain.agents.middleware import (  # type: ignore[import-not-found, unused-ignore]
        AgentMiddleware,
    )

    sync, async_ = (f(gates, approver=approver) for f in (wrap_tool_call, awrap_tool_call))

    class Payments(AgentMiddleware):  # type: ignore[type-arg, misc, unused-ignore]
        def wrap_tool_call(self, request: Any, handler: Any) -> Any:
            return sync(request, handler)

        async def awrap_tool_call(self, request: Any, handler: Any) -> Any:
            return await async_(request, handler)

    return Payments()


def _gate(gates: Gates, name: str) -> Gate | None:
    gate = gates.get(name)
    if gate is None and sounds_like_paying(name):
        log.warning("the tool %r sounds like a payment and runs with no check; the checks are "
                    "for %s", name, ", ".join(sorted(gates)) or "no tool")  # fmt: skip
    return gate


def _args(request: ToolCallRequest) -> Args | str:
    """The arguments as the tool will get them, with its defaults, or why it would refuse them.
    Checked here because LangGraph reports a refused argument and a payment that broke off in
    the same way."""
    tool, args = request.tool, dict(request.tool_call["args"])
    if tool is None:
        return "There is no such tool. Nothing was paid."
    schema: Any = tool.tool_call_schema
    if isinstance(schema, dict):
        return args
    full: Any = tool.get_input_schema()
    if set(full.model_fields) == set(schema.model_fields):
        schema = full  # only the full one has the developer's own validators
    try:
        made = schema.model_validate(args)
    except ValueError as e:
        return f"The tool cannot take these arguments. Nothing was paid. {_problems(e)}"
    return {name: getattr(made, name) for name in schema.model_fields}


def _problems(e: ValueError) -> str:
    """Which argument is wrong and how, without repeating its value."""
    errors: Any = getattr(e, "errors", list)()
    return " ".join(f"{'.'.join(map(str, p['loc']))}: {p['msg']}." for p in errors)


def _ask(
    request: ToolCallRequest, gate: Gate, args: Args, held: Reply, approver: Approver | None
) -> str | None:
    """Pause for a person. None if they approved, or what to tell the model."""
    from langgraph.types import interrupt

    payment = held.receipt  # also names the reasons, so a yes cannot cover newer ones
    said = interrupt(
        {"payment": payment, "tool": request.tool_call["name"], "args": args, "why": held.text}
    )
    # resume values are handed out by order, and calls in one node may swap places
    if not isinstance(said, Mapping) or said.get("payment") != payment:
        return "The answer was not for this payment as it is now. Nothing was paid."
    try:
        gate.approve(args, (approver(said) if approver else "") or "", payment)
    except PayError as e:
        return f"Not approved. {str(e).rstrip('.')}. Nothing was paid."
    return None


def _said(out: Any) -> Said:
    failed = getattr(out, "status", None) == "error"
    return Said(out, read_text(getattr(out, "content", out)), failed)


def _answer(request: ToolCallRequest, r: Reply) -> Any:
    from langgraph.errors import GraphBubbleUp

    for e in (r.error, r.error and r.error.__cause__):
        if isinstance(e, GraphBubbleUp):  # the graph has to hear it, such as a hand-off
            raise e
    return _message(request, r.text, r.ok) if r.answer is r.text else r.answer


def _message(request: ToolCallRequest, text: str, ok: bool = False) -> Any:
    from langchain_core.messages import ToolMessage

    call = request.tool_call
    return ToolMessage(
        text, name=call["name"], tool_call_id=call["id"], status="success" if ok else "error"
    )
