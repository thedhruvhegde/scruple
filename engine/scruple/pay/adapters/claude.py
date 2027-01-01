"""Claude Agent SDK: a payment tool you wrote, with the check inside it.

    server = create_sdk_mcp_server("pay", tools=[guard_tool(Gate(pay, FIELDS), pay_invoice)])

We wrap the tool and not a `PreToolUse` hook, because the SDK goes ahead when a hook crashes.
For an external payment server use the proxy in `mcp`. Tested with claude-agent-sdk 0.2.179."""

from __future__ import annotations

import dataclasses
from typing import TYPE_CHECKING, Any

from .fields import read_text
from .gate import Gate, Said

if TYPE_CHECKING:
    from claude_agent_sdk import SdkMcpTool


def guard_tool(gate: Gate, tool: SdkMcpTool[Any]) -> SdkMcpTool[Any]:
    """The same tool, which pays only if the check approves. Claude sees the reason if not."""

    async def handler(args: Any) -> dict[str, Any]:
        async def run() -> Said:
            out = await tool.handler(args)
            return Said(out, read_text(out.get("content")), bool(out.get("is_error")))

        r = await gate.acall(args, run)
        if r.answer is not r.text:
            return dict(r.answer)
        return {"content": [{"type": "text", "text": r.text}], "is_error": not r.ok}

    return dataclasses.replace(tool, handler=handler)
