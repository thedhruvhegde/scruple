"""Pydantic AI. Run against `pydantic-ai-slim` 2.85.0 with its `FunctionModel`.

    from pydantic_ai import Agent, Tool
    from scrumple.pay.adapters import pydantic_ai

    agent = Agent(model, tools=[pydantic_ai.guard_tool(gate, Tool(pay_invoice))])

With `approver`, a held payment pauses the run as a deferred tool request. The agent needs
`output_type=[str, DeferredToolRequests]`. Send the approver's name with the yes:

    guard_tool(gate, tool, approver=lambda ctx: ctx.tool_call_metadata["approved_by"])
    DeferredToolResults(approvals={id: True}, metadata={id: {"approved_by": "maria"}})

Tests: PYTHONPATH=. <env>/bin/python -m pytest -c /dev/null --rootdir=. --noconftest
tests/test_pay_adapters_pydantic_ai.py
"""

# mypy: disable-error-code="import-not-found,import-untyped"
from __future__ import annotations

import copy
import inspect
from collections.abc import Callable
from dataclasses import replace
from typing import Any

from .gate import Gate
from .wrap import accept, wrap


def guard_tool(gate: Gate, tool: Any, *, approver: Callable[[Any], str] | None = None) -> Any:
    """The same `Tool` with the check inside it."""
    from pydantic_ai import ApprovalRequired, RunContext

    def ask(ctx: Any, args: dict[str, Any]) -> str | None:
        if approver is None:
            return None
        if ctx.tool_call_approved:
            return accept(gate, args, approver, ctx)
        if (held := gate.held(args)) is not None:
            raise ApprovalRequired(metadata={"reason": held.text})
        return None

    fn = tool.function
    takes = next(iter(inspect.signature(fn).parameters)) if tool.takes_ctx else None
    out = copy.copy(tool)
    out.function = wrap(gate, fn, context=RunContext[Any], takes=takes, ask=ask)
    out.takes_ctx = True
    out.function_schema = replace(tool.function_schema, function=out.function, takes_ctx=True)
    out.__scrumple__ = gate
    return out
