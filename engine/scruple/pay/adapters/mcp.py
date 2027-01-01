"""A proxy that puts the check in front of any payment MCP server.

    scrumple mcp proxy --config scrumple.json -- npx some-payment-server

It relays JSON-RPC lines and steps in for `tools/call` only, so every other message, and
every protocol revision, goes through as it is. Standard library only. Tested with the Python
`mcp` package 2.3.0, over stdio.

The config is `scrumple.json`. `pay` names your `Scrumple`, here `pay` in `scrumple_setup.py`:

    {"version": 1, "pay": "scrumple_setup:pay", "mcp": {"create_payment":
        {"amount": "amount", "payee": "vendor", "reference": "invoice"}}}

Tools that are not in the config pass unchecked, but only once the server has listed every tool
that is in it: a wrong name must not turn the check off.

MCP does not say whether an `isError` answer came before or after the money moved, so it counts
as unknown: the budget stays reserved and the payment is not sent again."""

from __future__ import annotations

import asyncio
import importlib
import json
import logging
import sys
import threading
import uuid
from collections.abc import Awaitable, Callable, Mapping, Sequence
from pathlib import Path
from typing import Any

from ..model import PayError
from .fields import Fields, read_text, sounds_like_paying
from .gate import Gate, Said

Read = Callable[[], Awaitable[bytes]]  # one line, b"" at the end
Write = Callable[[bytes], Awaitable[None]]
MAX_LINE = 16 * 1024 * 1024
REFUSED = (-32601, -32602)  # no such tool, bad arguments: nothing ran
log = logging.getLogger("scrumple")


def gates(config: str) -> dict[str, Gate]:
    """The guarded tools in a config file."""
    path = Path(config).resolve()
    try:
        data = json.loads(path.read_text("utf-8"))
        tools = data.get("mcp")
    except (OSError, ValueError, AttributeError) as e:
        raise PayError("bad_config", f"{config} cannot be read: {type(e).__name__}") from e
    if not isinstance(tools, dict) or not tools:
        raise PayError("bad_config", f'{path.name} needs "mcp": {{"tool name": {{fields}}}}')
    module, _, name = data.get("pay", "scrumple_setup:pay").partition(":")
    sys.path.insert(0, str(path.parent))
    try:
        pay = getattr(importlib.import_module(module), name or "pay")
    except (ImportError, AttributeError) as e:
        raise PayError("bad_config", f'"pay" in {path.name} names nothing we can load: {e}') from e
    finally:
        sys.path.remove(str(path.parent))
    try:
        return {tool: Gate(pay, Fields(**fields)) for tool, fields in tools.items()}
    except TypeError as e:
        raise PayError("bad_config", f"{path.name}: {e}") from None


async def run(config: str, command: Sequence[str]) -> int:
    """Serve on this process's stdin and stdout, with `command` as the real server."""
    guarded = gates(config)
    server = await asyncio.create_subprocess_exec(
        *command, stdin=asyncio.subprocess.PIPE, stdout=asyncio.subprocess.PIPE, limit=MAX_LINE
    )
    assert server.stdin is not None
    assert server.stdout is not None
    up = server.stdin
    lines: asyncio.Queue[bytes] = asyncio.Queue()
    loop = asyncio.get_running_loop()

    def read_stdin() -> None:
        while True:
            line = sys.stdin.buffer.readline(MAX_LINE)
            loop.call_soon_threadsafe(lines.put_nowait, line)
            if not line:
                return

    async def write(line: bytes) -> None:
        def put() -> None:
            sys.stdout.buffer.write(line)
            sys.stdout.buffer.flush()

        await asyncio.to_thread(put)

    async def write_up(line: bytes) -> None:
        up.write(line)
        await up.drain()

    # a daemon, because nothing can interrupt a thread which waits for stdin
    threading.Thread(target=read_stdin, daemon=True).start()
    try:
        await proxy(guarded, lines.get, write, server.stdout.readline, write_up)
    finally:
        up.close()
        try:
            code = await asyncio.wait_for(server.wait(), 5)
        except TimeoutError:
            server.kill()
            code = await server.wait()
    return code


async def proxy(
    gates: Mapping[str, Gate], read: Read, write: Write, up_read: Read, up_write: Write
) -> None:
    """Relay until either side ends. When the client leaves, payments in flight are waited for."""
    listed = _Listed(gates)
    waiting: dict[str, asyncio.Future[dict[str, Any]]] = {}  # our id -> the server's answer
    mine: dict[Any, str] = {}  # the client's id -> ours
    busy: set[asyncio.Task[None]] = set()
    locks = asyncio.Lock(), asyncio.Lock()

    async def down(m: dict[str, Any]) -> None:
        async with locks[0]:
            await write(json.dumps(m).encode() + b"\n")

    async def send_up(m: dict[str, Any]) -> None:
        async with locks[1]:
            await up_write(json.dumps(m).encode() + b"\n")

    async def call(m: dict[str, Any], gate: Gate, args: Any) -> None:
        # our own id, so that no other request of the client can be taken for this payment
        ours = f"scrumple-{uuid.uuid4()}"
        answer: asyncio.Future[dict[str, Any]] = asyncio.get_running_loop().create_future()

        async def run() -> Said:
            waiting[ours], mine[m["id"]] = answer, ours
            try:
                await send_up({**m, "id": ours})
                out = {**await answer, "id": m["id"]}
            finally:
                del waiting[ours], mine[m["id"]]
            if "error" in out:
                code, text = out["error"].get("code"), str(out["error"].get("message"))
                if code in REFUSED:
                    raise PayError("refused", text)
                return Said(out, text, failed=True)
            result = out["result"]
            if result.get("resultType") == "input_required":
                raise _Later(out)  # the client comes back with the same call and its answers
            if result.get("resultType", "complete") != "complete" or "task" in result:
                return Said(out, "The payment server has not finished the call", failed=True)
            value = result.get("structuredContent") or read_text(result.get("content"))
            return Said(out, value, bool(result.get("isError")))

        r = await gate.acall(args, run)
        if isinstance(r.error, _Later):
            return await down(r.error.message)
        if r.answer is not r.text:
            return await down(r.answer)
        await say(m["id"], r.text, r.ok)

    async def say(id: Any, text: str, ok: bool = False) -> None:
        # the newest revision wants `resultType`, and older ones ignore it
        result = {"resultType": "complete", "content": [{"type": "text", "text": text}],
                  "isError": not ok}  # fmt: skip
        await down({"jsonrpc": "2.0", "id": id, "result": result})

    async def refuse(id: Any, why: str) -> None:
        await down({"jsonrpc": "2.0", "id": id, "error": {"code": -32600, "message": why}})

    async def from_client() -> None:
        while line := await read():
            try:
                m = json.loads(line)
            except (ValueError, RecursionError):
                m = None
            if not isinstance(m, dict):  # a list would carry calls past the check
                await refuse(None, "Send one JSON-RPC message per line")
                continue
            params = m.get("params")
            params = params if isinstance(params, dict) else {}
            name = params.get("name")
            gate = gates.get(name) if isinstance(name, str) else None
            if m.get("method") == "tools/call":
                id = m.get("id")
                if type(id) not in (str, int) or id in mine:
                    await refuse(None, "A call needs an id of its own, as text or a whole number")
                    continue
                if gate is None and listed.problem:
                    await say(id, f"{listed.problem} Nothing was done.")
                    continue
                if gate is not None and "task" in params:
                    await say(id, "This tool pays, so it cannot run as a task in the background. "
                                  "Make the call without `task`. Nothing was paid.")  # fmt: skip
                    continue
            if m.get("method") == "tools/call" and gate is not None:
                task = asyncio.create_task(call(m, gate, params.get("arguments") or {}))
                busy.add(task)
                task.add_done_callback(busy.discard)
                continue
            if m.get("method") == "notifications/cancelled":
                asked = params.get("requestId")
                ours = mine.get(asked) if isinstance(asked, str | int) else None
                if ours is not None:
                    m = {**m, "params": {**params, "requestId": ours}}
                    if not waiting[ours].done():
                        waiting[ours].set_exception(TimeoutError("cancelled"))
            await send_up(m)
        while busy:
            await asyncio.wait(busy)

    async def from_server() -> None:
        while line := await up_read():
            try:
                m = json.loads(line)
            except (ValueError, RecursionError):
                continue  # a server that prints to stdout: clients ignore it too
            if not isinstance(m, dict):
                continue
            answer = waiting.get(str(m.get("id"))) if "method" not in m else None
            if answer is None:
                listed.read(m)
                await down(m)
            elif not answer.done():
                answer.set_result(m)

    sides = [asyncio.create_task(from_client()), asyncio.create_task(from_server())]
    try:
        await asyncio.wait(sides, return_when=asyncio.FIRST_COMPLETED)
        for f in waiting.values():
            if not f.done():
                f.set_exception(ConnectionError("The payment server closed the connection"))
        while busy:
            await asyncio.wait(busy)
        for s in sides:
            if s.done():
                s.result()
    finally:
        for s in sides:
            s.cancel()


class _Later(PayError):  # noqa: N818
    def __init__(self, message: dict[str, Any]) -> None:
        self.message = message
        super().__init__("not_finished", "The server has not finished the call")


class _Listed:
    """Whether the server has every tool the config names. A wrong name would leave the real
    tool unchecked."""

    def __init__(self, gates: Mapping[str, Gate]) -> None:
        self.gates, self.names = gates, set[str]()
        self.problem = "The payment check needs the server's list of tools first. List them."

    def read(self, m: dict[str, Any]) -> None:
        """Look for a page of `tools/list` in a message from the server."""
        result = m.get("result")
        if not isinstance(result, dict) or not isinstance(tools := result.get("tools"), list):
            return
        self.names |= {str(t.get("name")) for t in tools if isinstance(t, dict)}
        if result.get("nextCursor"):
            return
        names, self.names, self.problem = self.names, set(), ""
        for name in sorted(n for n in names - set(self.gates) if sounds_like_paying(n)):
            log.warning("the tool %r sounds like a payment and is not in the config, so nothing "
                        "checks it", name)  # fmt: skip
        if missing := sorted(set(self.gates) - names):
            self.problem = (f"The payment server has no tool named {', '.join(missing)}, which "
                            "the payment check was set up for. Correct scrumple.json.")  # fmt: skip
            log.error(self.problem)
