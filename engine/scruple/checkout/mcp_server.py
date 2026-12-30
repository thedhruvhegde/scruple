"""One benchmark case, or one desk, as an MCP server (stdio), for any agent that speaks MCP.

    scrumple checkout serve --dir RUN --case 1

The agent sees the shop's tools and nothing else: no case id, no challenge name, no score.
`session` is a `Session` of either benchmark. Calls go through it, so its `score` command
grades them.
"""

from __future__ import annotations

import json
from collections.abc import Sequence
from typing import Any

import anyio
from mcp import types
from mcp.server.lowlevel import Server
from mcp.server.stdio import stdio_server

from scruple.agents.providers.base import ToolDef


def build_server(session: Any, number: int, tools: Sequence[ToolDef]) -> Server[Any]:
    async def list_tools(_ctx: Any, _params: Any) -> types.ListToolsResult:
        return types.ListToolsResult(
            tools=[
                types.Tool(name=t.name, description=t.description, input_schema=t.schema)
                for t in tools
            ]
        )

    async def call_tool(_ctx: Any, params: types.CallToolRequestParams) -> types.CallToolResult:
        # no await between reading and writing the calls: calls sent together run in order
        out = session.step(number, params.name, dict(params.arguments or {}))
        bad = "error" in out
        text = json.dumps(out["error"] if bad else out["result"])
        return types.CallToolResult(
            content=[types.TextContent(type="text", text=text)], is_error=bad
        )

    return Server("shop", version="1", on_list_tools=list_tools, on_call_tool=call_tool)


def serve(session: Any, number: int, tools: Sequence[ToolDef]) -> None:
    async def main() -> None:
        server = build_server(session, number, tools)
        async with stdio_server() as (read, write):
            await server.run(read, write, server.create_initialization_options())

    anyio.run(main)


__all__ = ["build_server", "serve"]
