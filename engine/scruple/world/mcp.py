"""The agent's tools for models: as JSON Schema, and as an MCP server.

`mcp` is an optional package and is imported only when a server is built."""

from __future__ import annotations

import json
from typing import Any

from .kernel import OPS
from .types import Row, WorldError

_JSON: dict[str, Row] = {
    "str": {"type": "string"},
    "int": {"type": "integer"},
    "bool": {"type": "boolean"},
    "list": {"type": "array", "items": {"type": "string"}},
}


def tools() -> list[Row]:
    """Every tool as `{name, description, schema, http}`, ready for any model's tool list."""
    return [
        {
            "name": name,
            "description": op.text,
            "schema": {
                "type": "object",
                "properties": {k: _JSON[t.rstrip("?")] for k, t in op.args.items()},
                "required": [k for k, t in op.args.items() if t[-1] != "?"],
                "additionalProperties": False,
            },
            "http": op.http,
        }
        for name, op in OPS.items()
    ]


def build_mcp(w: Any) -> Any:
    """An MCP server with the agent's tools and nothing else. `w` is a `World`, or a
    `RemoteWorld` whose operator stays in another process, which is the one that hides the truth."""
    from mcp import types
    from mcp.server.lowlevel import Server

    async def list_tools(_ctx: Any, _params: Any) -> types.ListToolsResult:
        return types.ListToolsResult(
            tools=[
                types.Tool(name=t["name"], description=t["description"], input_schema=t["schema"])
                for t in tools()
            ]
        )

    async def call_tool(_ctx: Any, params: types.CallToolRequestParams) -> types.CallToolResult:
        # no await, so calls that arrive together run one after the other
        try:
            out, bad = w.agent.call(params.name, params.arguments or {}), False
        except WorldError as e:
            out, bad = e.body(), True
        text = types.TextContent(type="text", text=json.dumps(out))
        return types.CallToolResult(content=[text], is_error=bad)

    return Server("company", version="1", on_list_tools=list_tools, on_call_tool=call_tool)


def run_stdio(w: Any) -> None:
    import anyio
    from mcp.server.stdio import stdio_server

    async def main() -> None:
        server = build_mcp(w)
        async with stdio_server() as (read, write):
            await server.run(read, write, server.create_initialization_options())

    anyio.run(main)
