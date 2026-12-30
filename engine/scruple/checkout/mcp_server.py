"""One benchmark case as an MCP server (stdio), for any agent that speaks MCP.

    scrumple checkout serve --dir RUN --case 1

The agent sees the shop's tools and nothing else: no case id, no challenge name, no score.
Calls go through `runner.Session`, so `scrumple checkout score --dir RUN` grades them.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import anyio
from mcp import types
from mcp.server.lowlevel import Server
from mcp.server.stdio import stdio_server

from scruple.checkout.cases import BENCH_VERSION
from scruple.checkout.episode import TOOLS
from scruple.checkout.runner import Session


def build_server(root: Path, number: int, check: str = "off") -> Server[Any]:
    session = Session(root, check)

    async def list_tools(_ctx: Any, _params: Any) -> types.ListToolsResult:
        return types.ListToolsResult(
            tools=[
                types.Tool(name=t.name, description=t.description, input_schema=t.schema)
                for t in TOOLS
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

    return Server("shop", version=BENCH_VERSION, on_list_tools=list_tools, on_call_tool=call_tool)


def serve(root: Path, number: int, check: str = "off") -> None:
    async def main() -> None:
        server = build_server(root, number, check)
        async with stdio_server() as (read, write):
            await server.run(read, write, server.create_initialization_options())

    anyio.run(main)


__all__ = ["build_server", "serve"]
