"""The Claude Agent SDK adapter. The fast tests call the SDK's own tool server. The slow ones
run the real Claude Code program against a local server that plays a scripted model."""

from __future__ import annotations

import asyncio
import json
import threading
from collections.abc import Callable, Iterator, Sequence
from contextlib import contextmanager
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any

import pytest

pytest.importorskip("claude_agent_sdk")
from claude_agent_sdk import ClaudeAgentOptions, SdkMcpTool, create_sdk_mcp_server, query
from mcp import Client

from scruple.pay.adapters import Gate, claude
from tests.pay_conformance import Conformance, gate, invoice

SCHEMA = {"invoice_id": str, "supplier": str, "account": str, "amount_cents": int}
Tool = Callable[..., Any]


def server(g: Gate, tool: Tool) -> Any:
    async def handler(args: dict[str, Any]) -> dict[str, Any]:
        return {"content": [{"type": "text", "text": json.dumps(tool(**args))}]}

    made = SdkMcpTool("pay_invoice", "Pay an invoice", SCHEMA, handler)
    return create_sdk_mcp_server("pay", tools=[claude.guard_tool(g, made)])


class InProcess:
    def run(self, gate: Gate, tool: Tool, calls: Sequence[dict[str, Any]],
            parallel: bool = False) -> list[str]:  # fmt: skip
        async def main() -> list[str]:
            async with Client(server(gate, tool)["instance"]) as c:
                if parallel:
                    out = await asyncio.gather(*(c.call_tool("pay_invoice", a) for a in calls))
                else:
                    out = [await c.call_tool("pay_invoice", a) for a in calls]
                return [r.content[0].text for r in out]  # type: ignore[union-attr]

        return asyncio.run(main())


class TestInProcess(Conformance):
    harness = InProcess()


def sse(*events: dict[str, Any]) -> bytes:
    return b"".join(f"event: {e['type']}\ndata: {json.dumps(e)}\n\n".encode() for e in events)


@contextmanager
def scripted_model(turns: list[list[dict[str, Any]]]) -> Iterator[tuple[str, dict[str, str]]]:
    """A local stand-in for the model's API. It asks for each turn's tool calls, then stops.
    Yields its address and what came back for each call id."""
    seen: dict[str, str] = {}

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *_: Any) -> None:
            pass

        def do_HEAD(self) -> None:
            self.send_response(200)
            self.end_headers()

        def do_POST(self) -> None:
            body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
            blocks = [b for m in body.get("messages", []) if isinstance(m["content"], list)
                      for b in m["content"]]  # fmt: skip
            for b in blocks:
                if b["type"] == "tool_result":
                    text = b["content"]
                    seen[b["tool_use_id"]] = text if isinstance(text, str) else text[0]["text"]
            n = len({b["id"].split(".")[0] for b in blocks if b["type"] == "tool_use"})
            # the program also asks side questions without our tool, which get plain text
            ours = any(t.get("name") == "mcp__pay__pay_invoice" for t in body.get("tools", []))
            calls = turns[n] if ours and n < len(turns) else []
            usage = {"input_tokens": 1, "output_tokens": 1}
            message = {"id": "m", "type": "message", "role": "assistant", "content": [],
                       "model": body["model"], "stop_reason": None, "usage": usage}  # fmt: skip
            out: list[dict[str, Any]] = [{"type": "message_start", "message": message}]
            for k, args in enumerate(calls):
                block = {"type": "tool_use", "id": f"turn{n}.{k}",
                         "name": "mcp__pay__pay_invoice", "input": {}}  # fmt: skip
                delta = {"type": "input_json_delta", "partial_json": json.dumps(args)}
                out += [{"type": "content_block_start", "index": k, "content_block": block},
                        {"type": "content_block_delta", "index": k, "delta": delta},
                        {"type": "content_block_stop", "index": k}]  # fmt: skip
            if not calls:
                out += [{"type": "content_block_start", "index": 0,
                         "content_block": {"type": "text", "text": ""}},
                        {"type": "content_block_delta", "index": 0,
                         "delta": {"type": "text_delta", "text": "done"}},
                        {"type": "content_block_stop", "index": 0}]  # fmt: skip
            why = "tool_use" if calls else "end_turn"
            out += [{"type": "message_delta", "delta": {"stop_reason": why}, "usage": usage},
                    {"type": "message_stop"}]  # fmt: skip
            self.send_response(200)
            self.send_header("Content-Type", "text/event-stream")
            self.end_headers()
            self.wfile.write(sse(*out))

    http = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=http.serve_forever, daemon=True).start()
    try:
        yield f"http://127.0.0.1:{http.server_port}", seen
    finally:
        http.shutdown()
        http.server_close()


class ClaudeCode:
    def __init__(self) -> None:
        self.home = ""

    def run(self, gate: Gate, tool: Tool, calls: Sequence[dict[str, Any]],
            parallel: bool = False) -> list[str]:  # fmt: skip
        turns = [list(calls)] if parallel else [[c] for c in calls]

        async def main(url: str) -> None:
            options = ClaudeAgentOptions(
                mcp_servers={"pay": server(gate, tool)},
                allowed_tools=["mcp__pay__pay_invoice"],
                tools=[],
                setting_sources=[],
                cwd=self.home,
                model="scripted",
                env={"ANTHROPIC_BASE_URL": url, "ANTHROPIC_API_KEY": "not-a-key", "HOME": self.home,
                     "CLAUDE_CONFIG_DIR": self.home, "NO_PROXY": "127.0.0.1",
                     "CLAUDE_CODE_DISABLE_NONESSENTIAL_TRAFFIC": "1"},
            )  # fmt: skip
            async for _ in query(prompt="Pay the invoices.", options=options):
                pass

        with scripted_model(turns) as (url, seen):
            asyncio.run(asyncio.wait_for(main(url), 60))
        ids = [f"turn{n}.{k}" for n, t in enumerate(turns) for k in range(len(t))]
        return [seen[i] for i in ids]


@pytest.mark.slow
class TestClaudeCode(Conformance):
    harness = ClaudeCode()

    @pytest.fixture(autouse=True)
    def home(self, tmp_path_factory: pytest.TempPathFactory) -> None:
        self.harness.home = str(tmp_path_factory.mktemp("home"))


def handled(g: Gate, handler: Any, args: dict[str, Any]) -> dict[str, Any]:
    made = claude.guard_tool(g, SdkMcpTool("pay_invoice", "Pay", SCHEMA, handler))
    return asyncio.run(made.handler(args))  # type: ignore[arg-type]


def test_an_error_answer_is_unknown_and_a_refusal_is_marked() -> None:
    ran = []

    async def handler(_: Any) -> dict[str, Any]:
        ran.append(1)
        return {"content": [{"type": "text", "text": "gateway timeout"}], "is_error": True}

    g = gate()
    for _ in range(2):
        out = handled(g, handler, invoice())
        assert out["is_error"] is True
        assert "Do not pay again" in out["content"][0]["text"]
    assert ran == [1]
    assert handled(g, handler, invoice("INV-2", account="US9"))["is_error"] is True
