"""OpenAI Agents SDK. Run against `openai-agents` 0.30.0 with a fake model.

    from agents import function_tool
    from scrumple.pay.adapters import openai

    pay_invoice = openai.guard_tool(Gate(pay, Fields(...)), function_tool(pay_invoice))

With `approver`, a held payment pauses the run through the SDK's own approvals. Put the
approver's name where the function can read it on resume, never where the model can write:

    guard_tool(gate, tool, approver=lambda ctx: ctx.context.approved_by)
    state.approve(item)          # not always_approve: a yes is for one payment

The SDK also pauses, whatever we say, when the model leaves out an argument that has a default.

Tests: PYTHONPATH=. <env>/bin/python -m pytest -c /dev/null --rootdir=. --noconftest
tests/test_pay_adapters_openai.py
"""

# mypy: disable-error-code="import-not-found,import-untyped"
from __future__ import annotations

import copy
import inspect
from collections.abc import Callable
from typing import Any

from ..model import PayError
from .gate import Gate
from .wrap import accept, wrap


def guard_tool(gate: Gate, tool: Any, *, approver: Callable[[Any], str] | None = None) -> Any:
    """The same `FunctionTool` with the check inside it. Its name, schema, guardrails,
    timeout and approval rule are kept."""
    from agents import function_tool
    from agents.function_schema import function_schema
    from agents.tool_context import ToolContext

    fn = getattr(tool, "__wrapped__", None)
    if fn is None:
        raise PayError(
            "not_supported",
            "Only a tool made with @function_tool can be guarded. Put an MCP server behind "
            "`scrumple mcp proxy`, and use @guard for other functions",
        )
    strict = tool.strict_json_schema
    takes = function_schema(fn, strict_json_schema=strict).takes_context

    def ask(ctx: Any, args: dict[str, Any]) -> str | None:
        def yes(call: str) -> bool:
            return bool(ctx.is_tool_approved(ctx.tool_name, call))

        # if a call nobody has seen is approved too, this is "always", not a yes to this one
        if approver is None or not yes(ctx.tool_call_id) or yes("another call"):
            return None
        return accept(gate, args, approver, ctx)

    async def needs_approval(ctx: Any, args: dict[str, Any], call_id: str) -> bool:
        asked = tool.needs_approval
        if callable(asked):
            asked = await asked(ctx, args, call_id)
        # the SDK asks this again on resume, when the question must stay as it was
        answered = ctx.is_tool_approved(tool.name, call_id) is not None
        return bool(asked) or (gate.held if answered else gate.ask)(args) is not None

    inner = function_tool(
        wrap(gate, fn, context=ToolContext[Any],
             takes=next(iter(inspect.signature(fn).parameters)) if takes else None, ask=ask),
        strict_mode=strict,
    )  # fmt: skip
    out = copy.copy(tool)
    out.on_invoke_tool = inner.on_invoke_tool
    if approver is not None:
        out.needs_approval = needs_approval
    out.__scrumple__ = gate
    return out
