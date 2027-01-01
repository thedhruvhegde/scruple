"""The MCP proxy, between the `mcp` package's own client and its own server."""

from __future__ import annotations

import asyncio
import json
import os
import subprocess
import sys
from collections.abc import AsyncIterator, Callable, Iterator, Sequence
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any

import pytest

pytest.importorskip("mcp")
import anyio
from mcp import Client, StdioServerParameters, stdio_client, types
from mcp.server.lowlevel import Server
from mcp.server.stdio import stdio_server

from scruple.pay import PayError, Scrumple
from scruple.pay.adapters import Gate, mcp
from tests.pay_conformance import Conformance, Ledger, gate, invoice

Tool = Callable[..., Any]
Lines = asyncio.Queue[bytes]
SCHEMA = {"type": "object", "properties": {}}


def payment_server(tool: Tool) -> Server[Any]:
    """A payment server as someone else would write it, without any check."""

    async def tools(_ctx: Any, _params: Any) -> types.ListToolsResult:
        return types.ListToolsResult(
            tools=[types.Tool(name=n, input_schema=SCHEMA) for n in ("pay_invoice", "look")]
        )

    async def call(_ctx: Any, params: types.CallToolRequestParams) -> types.CallToolResult:
        args = params.arguments or {}
        try:
            text = json.dumps(tool(**args) if params.name == "pay_invoice" else args)
        except TimeoutError as e:
            return types.CallToolResult(
                content=[types.TextContent(type="text", text=str(e))], is_error=True
            )
        return types.CallToolResult(content=[types.TextContent(type="text", text=text)])

    return Server("bank", version="1", on_list_tools=tools, on_call_tool=call)


class Text:
    """Lines in a queue, with the two methods `stdio_server` needs from a text file."""

    def __init__(self, lines: Lines) -> None:
        self.lines = lines

    async def write(self, text: str) -> None:
        self.lines.put_nowait(text.encode())

    async def flush(self) -> None:
        pass

    def __aiter__(self) -> Text:
        return self

    async def __anext__(self) -> str:
        if not (line := await self.lines.get()):
            raise StopAsyncIteration
        return line.decode()


@asynccontextmanager
async def connected(
    gates: dict[str, Gate], tool: Tool, mode: str = "auto"
) -> AsyncIterator[Client]:
    """client -> proxy -> server, over queues of lines."""
    a, b, c, d = (Lines() for _ in range(4))
    server = payment_server(tool)

    async def serve() -> None:
        async with stdio_server(Text(c), Text(d)) as (read, write):  # type: ignore[arg-type]
            await server.run(read, write, server.create_initialization_options())

    async def put(q: Lines, line: bytes) -> None:
        q.put_nowait(line)

    @asynccontextmanager
    async def transport() -> AsyncIterator[Any]:
        # the client's half of a stdio connection is the same lines the other way round
        async with stdio_server(Text(b), Text(a)) as streams:  # type: ignore[arg-type]
            yield streams
            a.put_nowait(b"")
            b.put_nowait(b"")

    async with anyio.create_task_group() as tg:
        tg.start_soon(serve)
        tg.start_soon(mcp.proxy, gates, a.get, lambda x: put(b, x), d.get, lambda x: put(c, x))
        async with Client(transport(), mode=mode) as client:
            yield client
        tg.cancel_scope.cancel()


def text(r: Any) -> str:
    return str(r.content[0].text)


class Proxy:
    mode = "auto"

    def run(self, gate: Gate, tool: Tool, calls: Sequence[dict[str, Any]],
            parallel: bool = False) -> list[str]:  # fmt: skip
        async def main() -> list[str]:
            async with connected({"pay_invoice": gate}, tool, self.mode) as c:
                if parallel:
                    out = await asyncio.gather(*(c.call_tool("pay_invoice", a) for a in calls))
                else:
                    out = [await c.call_tool("pay_invoice", a) for a in calls]
                return [text(r) for r in out]

        return asyncio.run(asyncio.wait_for(main(), 20))


class OldProxy(Proxy):
    mode = "legacy"  # the handshake every client used before July 2026


class TestProxy(Conformance):
    harness = Proxy()


class TestOldProxy(Conformance):
    harness = OldProxy()


def test_other_tools_pass_only_when_every_named_tool_is_there(
    caplog: pytest.LogCaptureFixture,
) -> None:
    async def look(name: str) -> tuple[str, str]:
        async with connected({name: gate()}, lambda **_: "sent") as c:
            before = text(await c.call_tool("look", {"x": 1}))
            assert [t.name for t in (await c.list_tools()).tools] == ["pay_invoice", "look"]
            return before, text(await c.call_tool("look", {"x": 1}))

    before, after = asyncio.run(asyncio.wait_for(look("pay_invoice"), 20))
    assert "list of tools first" in before
    assert after == '{"x": 1}'
    assert caplog.text == ""
    _, after = asyncio.run(asyncio.wait_for(look("pay_invoce"), 20))
    assert "no tool named pay_invoce" in after
    assert "'pay_invoice' sounds like a payment and is not in the config" in caplog.text


def test_an_error_answer_is_unknown() -> None:
    ran = []

    def slow(**_: Any) -> None:
        ran.append(1)
        raise TimeoutError("bank timed out")

    seen = Proxy().run(gate(), slow, [invoice(), invoice()])
    assert all("Do not pay again" in s for s in seen)
    assert "bank timed out" in seen[0]
    assert ran == [1]


# the relay itself, line by line


class Wire:
    """Both ends of a proxy in the test's hands."""

    def __init__(self, g: Gate) -> None:
        self.a, self.b, self.c, self.d = (Lines() for _ in range(4))

        async def down(x: bytes) -> None:
            self.b.put_nowait(x)

        async def up(x: bytes) -> None:
            self.c.put_nowait(x)

        self.task = asyncio.create_task(mcp.proxy({"pay": g}, self.a.get, down, self.d.get, up))

    def client(self, m: Any) -> None:
        self.a.put_nowait(json.dumps(m).encode() + b"\n")

    def server(self, m: Any) -> None:
        self.d.put_nowait(json.dumps(m).encode() + b"\n")

    async def at_client(self) -> Any:
        return json.loads(await asyncio.wait_for(self.b.get(), 5))

    async def at_server(self) -> Any:
        return json.loads(await asyncio.wait_for(self.c.get(), 5))


def pay(n: Any = 1, **k: Any) -> dict[str, Any]:
    params = {"name": "pay", "arguments": invoice(), **k}
    return {"jsonrpc": "2.0", "id": n, "method": "tools/call", "params": params}


def wired(check: Callable[[Wire, Gate], Any]) -> None:
    async def main() -> None:
        g = gate()
        w = Wire(g)
        await check(w, g)
        w.a.put_nowait(b"")
        await asyncio.wait_for(w.task, 5)

    asyncio.run(main())


def spends(g: Gate) -> str | None:
    assert isinstance(g.pay, Scrumple)
    outcomes = [r.body["outcome"]["status"] for r in g.pay.receipts if "outcome" in r.body]
    return outcomes[-1] if outcomes else None


def test_another_request_with_the_same_id_cannot_answer_for_the_payment() -> None:
    async def check(w: Wire, g: Gate) -> None:
        w.client(pay(7))
        sent = await w.at_server()
        assert sent["id"] != 7
        w.client({"jsonrpc": "2.0", "id": 7, "method": "nonsense"})
        assert (await w.at_server())["id"] == 7
        w.server({"jsonrpc": "2.0", "id": 7, "error": {"code": -32601, "message": "no"}})
        assert "error" in await w.at_client()
        assert spends(g) is None
        w.server({"jsonrpc": "2.0", "id": sent["id"], "result": {"content": [], "extra": 1}})
        assert await w.at_client() == {
            "jsonrpc": "2.0", "id": 7, "result": {"content": [], "extra": 1}}  # fmt: skip
        assert spends(g) == "succeeded"

    wired(check)


def test_a_list_of_messages_or_junk_does_not_reach_the_server() -> None:
    async def check(w: Wire, g: Gate) -> None:
        w.client([pay()])
        w.a.put_nowait(b"junk\n")
        w.a.put_nowait(b"[" * 100_000 + b"\n")
        for n in (None, 1.5, True, [1]):  # an answer to these could not find its call
            w.client({**pay(), "id": n})
        for _ in range(7):
            assert (await w.at_client())["error"]["code"] == -32600
        w.client({"jsonrpc": "2.0", "method": "notifications/cancelled",
                  "params": {"requestId": [1]}})  # fmt: skip
        assert (await w.at_server())["method"] == "notifications/cancelled"
        w.client({"jsonrpc": "2.0", "method": "ping"})
        assert (await w.at_server())["method"] == "ping"

    wired(check)


@pytest.mark.parametrize(
    ("answer", "state"),
    [
        ({"error": {"code": -32602, "message": "bad amount"}}, "failed"),
        ({"error": {"code": -32603, "message": "crashed"}}, "unknown"),
        ({"result": {"isError": True, "content": []}}, "unknown"),
    ],
)
def test_what_a_server_error_means(answer: dict[str, Any], state: str) -> None:
    async def check(w: Wire, g: Gate) -> None:
        w.client(pay())
        w.server({"jsonrpc": "2.0", "id": (await w.at_server())["id"], **answer})
        assert (await w.at_client())["result"]["isError"] is True
        assert spends(g) == state

    wired(check)


def test_a_server_that_asks_a_question_first_is_paid_through_once() -> None:
    """Protocol 2026-07-28: the client sends the same call again with its answers."""

    async def check(w: Wire, g: Gate) -> None:
        w.client(pay(1))
        ask = {"resultType": "input_required", "requestState": "s"}
        w.server({"jsonrpc": "2.0", "id": (await w.at_server())["id"], "result": ask})
        assert (await w.at_client())["result"] == ask
        w.client(pay(2, inputResponses={"q": "yes"}))
        sent = await w.at_server()
        assert sent["params"]["inputResponses"] == {"q": "yes"}
        w.server({"jsonrpc": "2.0", "id": sent["id"], "result": {"content": []}})
        assert (await w.at_client())["id"] == 2
        assert spends(g) == "succeeded"

    wired(check)


def test_a_payment_that_was_only_queued_is_unknown_and_never_queued_twice() -> None:
    async def check(w: Wire, g: Gate) -> None:
        w.client(pay(1, task={"ttl": 60_000}))
        assert "Nothing was paid" in (await w.at_client())["result"]["content"][0]["text"]
        w.client(pay(2))  # the server queues it without being asked to
        task = {"task": {"taskId": "t1", "status": "working"}}
        w.server({"jsonrpc": "2.0", "id": (await w.at_server())["id"], "result": task})
        assert "Do not pay again" in (await w.at_client())["result"]["content"][0]["text"]
        assert spends(g) == "unknown"
        w.client(pay(3))
        assert "Do not pay again" in (await w.at_client())["result"]["content"][0]["text"]
        assert w.c.empty()

    wired(check)


def test_cancelling_a_payment_leaves_it_unknown() -> None:
    async def check(w: Wire, g: Gate) -> None:
        w.client(pay(1))
        ours = (await w.at_server())["id"]
        w.client({"jsonrpc": "2.0", "method": "notifications/cancelled",
                  "params": {"requestId": 1}})  # fmt: skip
        assert (await w.at_server())["params"]["requestId"] == ours
        assert "Do not pay again" in (await w.at_client())["result"]["content"][0]["text"]
        assert spends(g) == "unknown"

    wired(check)


def test_a_server_that_dies_mid_payment_leaves_it_unknown() -> None:
    async def check(w: Wire, g: Gate) -> None:
        w.client(pay(1))
        await w.at_server()
        w.d.put_nowait(b"")
        assert "Do not pay again" in (await w.at_client())["result"]["content"][0]["text"]
        assert spends(g) == "unknown"

    wired(check)


# the real command, over real pipes

SETUP = """
import sys
from scruple.pay import Mandate, Scrumple, Term

class Records:
    def terms(self, intent):
        return (Term("payee", "is", "s1", "record", "vendor master"),
                Term("account", "is", "US1", "record", "vendor master", "Not the account on file"))

pay = Scrumple(Mandate("m1", "acme", "buyer", "USD", 10**6, 10**6, 0, 2**50), facts=[Records()])
"""
SERVER = """
import anyio, sys
from pathlib import Path
from mcp.server.stdio import stdio_server
from tests.pay_conformance import Ledger
from tests.test_pay_adapters_mcp import payment_server

async def main():
    s = payment_server(Ledger(Path(sys.argv[1])).pay_invoice)
    async with stdio_server() as (r, w):
        await s.run(r, w, s.create_initialization_options())
anyio.run(main)
"""
RUN = """
import asyncio, sys
from scruple.pay.adapters import mcp
sys.exit(asyncio.run(mcp.run(sys.argv[1], sys.argv[2:])))
"""
FIELDS = {"amount": "amount_cents", "payee": "supplier", "account": "account",
          "reference": "invoice_id", "rail": "ach"}  # fmt: skip


@pytest.fixture(autouse=True)
def no_old_setup() -> Iterator[None]:
    """Each test has a project of its own, and Python keeps the first `scrumple_setup`."""
    yield
    sys.modules.pop("scrumple_setup", None)


def project(at: Path, **change: Any) -> str:
    (at / "scrumple_setup.py").write_text(SETUP)
    config = at / "scrumple.json"
    config.write_text(json.dumps({"version": 1, "mcp": {"pay_invoice": FIELDS}, **change}))
    return str(config)


def test_the_command_over_real_pipes(tmp_path: Path) -> None:
    sent = tmp_path / "sent.txt"
    command = [sys.executable, "-c", SERVER, str(sent)]
    params = StdioServerParameters(
        command=sys.executable,
        args=["-c", RUN, project(tmp_path), *command],
        env={"PYTHONPATH": os.pathsep.join(p or os.getcwd() for p in sys.path)},
    )

    async def main() -> list[str]:
        async with Client(stdio_client(params)) as c:
            await c.list_tools()
            return [text(await c.call_tool("pay_invoice", a))
                    for a in (invoice(), invoice(), invoice("INV-2", account="US9"))]  # fmt: skip

    seen = asyncio.run(asyncio.wait_for(main(), 60))
    assert "sent" in seen[0]
    assert "already paid" in seen[1]
    assert "Not the account on file" in seen[2]
    assert Ledger(sent).lines == ["INV-1 s1 US1 10000"]


def test_the_command_ends_with_the_servers_exit_code(tmp_path: Path) -> None:
    command = [sys.executable, "-c", RUN, project(tmp_path), sys.executable, "-c",
               "import sys; sys.exit(3)"]  # fmt: skip
    env = {**os.environ, "PYTHONPATH": os.getcwd()}
    done = subprocess.run(command, env=env, input=b"", capture_output=True, timeout=60, check=False)
    assert (done.returncode, done.stdout) == (3, b"")


@pytest.mark.parametrize(
    "change", [{"mcp": {}}, {"mcp": {"pay": {"amont": "x"}}}, {"pay": "no_such:pay"}]
)
def test_a_bad_config_says_what_to_write(tmp_path: Path, change: dict[str, Any]) -> None:
    with pytest.raises(PayError) as e:
        mcp.gates(project(tmp_path, **change))
    assert e.value.code == "bad_config"
    with pytest.raises(PayError, match="cannot be read"):
        mcp.gates(str(tmp_path / "none.json"))
