"""Google Agent Development Kit. Run against `google-adk` 2.17.1 with a fake model.

    from google.adk.tools import FunctionTool
    from scrumple.pay.adapters import adk

    agent = LlmAgent(..., tools=[adk.guard_tool(gate, FunctionTool(pay_invoice))])

With `approver`, a held payment asks for a tool confirmation. Answer it with the approver's
name in the payload:

    guard_tool(gate, tool, approver=lambda ctx: ctx.tool_confirmation.payload["approved_by"])
    {"confirmed": True, "payload": {"approved_by": "maria"}}

Tests: PYTHONPATH=. <env>/bin/python -m pytest -c /dev/null --rootdir=. --noconftest
tests/test_pay_adapters_adk.py
"""

# mypy: disable-error-code="import-not-found,import-untyped"
from __future__ import annotations

from collections.abc import Callable
from typing import Any

from ..model import PayError
from .gate import Gate
from .wrap import accept, wrap


def guard_tool(gate: Gate, tool: Any, *, approver: Callable[[Any], str] | None = None) -> Any:
    """A `FunctionTool` with the check inside it, and the same name and description."""
    from google.adk.tools import FunctionTool, ToolContext

    if type(tool) is not FunctionTool:
        raise PayError(
            "not_supported",
            f"Pass a FunctionTool, not {type(tool).__name__}. Use @guard for others",
        )

    def ask(ctx: Any, args: dict[str, Any]) -> str | None:
        if approver is None:
            return None
        answer = ctx.tool_confirmation
        if answer is not None:
            if not answer.confirmed:
                return "Not paid. A person said no to this payment."
            return accept(gate, args, approver, ctx)
        if (held := gate.held(args)) is None:
            return None
        ctx.request_confirmation(hint=held.text)
        ctx.actions.skip_summarization = True
        return held.text

    # ADK's own detection, so that we and ADK agree on which argument is the context
    name = tool._context_param_name
    fn = tool.func
    takes = name if name in tool._spec.signature.parameters else None
    out = FunctionTool(
        wrap(gate, fn, context=ToolContext, takes=takes, ask=ask),
        require_confirmation=tool._require_confirmation,
    )
    out.name, out.description = tool.name, tool.description
    out.__scrumple__ = gate
    return out
