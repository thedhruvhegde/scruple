"""The world over HTTP, standard library only. One port, two kinds of key.

An agent key may call `/v1/*`, a control key `/control/*`. A key also names its session, so no
session id ever reaches the agent. The first control key may open more sessions. This is a
simulation for one developer's machine: it listens on loopback unless told otherwise, and it
speaks plain HTTP. It logs nothing; `/control/log` has every call."""

from __future__ import annotations

import json
from collections.abc import Mapping
from hmac import compare_digest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from ipaddress import ip_address
from threading import Lock
from typing import Any
from urllib.parse import urlsplit

from .kernel import OPS, ROUTES, STATE, World
from .mcp import tools
from .scenarios import scenario_names
from .types import Row, WorldError, check

PORT = 8788
MAX_SESSIONS = 256
AGENT_BODY = 64 * 1024
CONTROL_BODY = 8 * 1024 * 1024  # room for a snapshot or a large scenario
LOCAL_NAMES = {"localhost", "127.0.0.1", "::1"}


class WorldServer(ThreadingHTTPServer):
    daemon_threads = True

    def __init__(self, address: tuple[str, int], world: World) -> None:
        super().__init__(address, Handler)
        self.worlds = [(world, Lock())]
        self.world_keys = dict(world.keys)
        self.local = loopback(address[0])
        self.lock = Lock()  # for the list of worlds

    @property
    def url(self) -> str:
        return f"http://{self.server_address[0]!s}:{self.server_port}"

    def find(self, key: str) -> tuple[World, Lock, str]:
        """The world that a key opens, and which side of it."""
        given = key.encode()
        with self.lock:
            worlds = list(self.worlds)
        for w, lock in worlds:
            for side, k in w.keys.items():
                if compare_digest(given, k.encode()):
                    return w, lock, side
        raise WorldError(401, "wrong_key", "That key is not known",
                         "Send the header `Authorization: Bearer sk_agent_...`")  # fmt: skip

    def add(self, world: World) -> Row:
        with self.lock:
            if len(self.worlds) >= MAX_SESSIONS:
                raise WorldError(429, "too_many_sessions", f"At most {MAX_SESSIONS} are open",
                                 "End one with POST /control/close")  # fmt: skip
            self.worlds.append((world, Lock()))
        return {"seed": world.seed, "keys": dict(world.keys)}

    def answer(self, method: str, path: str, body: Row, w: World, lock: Lock,
               side: str) -> tuple[int, Row]:  # fmt: skip
        own = OWN.get((method, path.partition("?")[0]))
        if own is None:
            with lock:
                return w.handle(method, path, body, w.keys[side])
        if own[0] != side:
            raise WorldError(403, "forbidden", "That key may not be used here")
        args = check(body, own[1], path) if own[1] is not None else body
        with lock:
            return 200, own[2](self, w, args)


def _open(s: WorldServer, w: World, a: Row) -> Row:
    if w is not s.worlds[0][0]:
        raise WorldError(403, "forbidden", "Only the first control key may open a session")
    name = a.pop("scenario", None)
    a = check(a, {"seed": "int?"}, "sessions")
    if not isinstance(name, (str, dict, type(None))):
        raise WorldError(400, "wrong_type", "'scenario' must be a name or a scenario")
    if isinstance(name, str) and name not in scenario_names() and not name.startswith("gen:"):
        # load_scenario also takes a path, and a caller over HTTP must not read files here
        raise WorldError(404, "unknown_scenario", "There is no scenario with that name",
                         "See POST /control/scenarios, or send the scenario itself")  # fmt: skip
    return s.add(World(a.get("seed"), name))


def _branch(s: WorldServer, w: World, a: Row) -> Row:
    snap = a.get("snap") or w.control.snapshot()
    try:
        good = json.loads(snap).keys() == set(STATE)
    except (ValueError, AttributeError):
        good = False
    if not good:
        raise WorldError(400, "bad_snapshot", "That is not a snapshot of a world",
                         "Send `result` from POST /control/snapshot unchanged")  # fmt: skip
    return s.add(w.control.branch(snap))


def _close(s: WorldServer, w: World, a: Row) -> Row:
    with s.lock:
        if w is s.worlds[0][0]:
            raise WorldError(409, "first_session", "The first session stays open",
                             "Stop the server to end it")  # fmt: skip
        s.worlds = [x for x in s.worlds if x[0] is not w]
    return {"closed": True}


# What the server adds to `World.handle`: which side may call it, its arguments, what it does.
OWN: dict[tuple[str, str], tuple[str, Mapping[str, str] | None, Any]] = {
    ("GET", "/v1/tools"): ("agent", {}, lambda s, w, a: {"tools": tools()}),
    ("POST", "/control/sessions"): ("control", None, _open),
    ("POST", "/control/branch"): ("control", {"snap": "str?"}, _branch),
    ("POST", "/control/close"): ("control", {}, _close),
    ("POST", "/control/export"): ("control", {}, lambda s, w, a: w.export()),
    ("POST", "/control/scenarios"): (
        "control", {}, lambda s, w, a: {"scenarios": list(scenario_names())}),
}  # fmt: skip


class Handler(BaseHTTPRequestHandler):
    server: WorldServer
    protocol_version = "HTTP/1.1"
    server_version, sys_version = "scrumple-world", ""
    timeout = 30  # a silent connection gives its thread back
    wbufsize = -1  # headers and body in one packet, or Nagle adds 40 ms to each call

    def do_GET(self) -> None:
        status, out = self._reply()
        self._send(status, out)

    do_POST = do_GET  # noqa: N815

    def _reply(self) -> tuple[int, Row]:
        try:
            size = self._size()
            self._check_host()
            if self.command == "GET" and self.path == "/":
                return 200, {"name": "Scrumple world", "simulated": True}
            kind, _, key = self.headers.get("Authorization", "").partition(" ")
            w, lock, side = self.server.find(key.strip() if kind.lower() == "bearer" else "")
            body = self._body(size, CONTROL_BODY if side == "control" else AGENT_BODY)
            return self.server.answer(self.command, self.path, body, w, lock, side)
        except WorldError as e:
            return e.status, e.body()
        except RecursionError:
            return 400, WorldError(400, "too_deep", "The body is nested too deeply").body()
        except OSError:
            raise
        except Exception:  # a bug in the world must not look like an answer, nor show its insides
            bug = WorldError(500, "server_error", "Something went wrong on our side",
                             "It may have worked. Look before you try again")  # fmt: skip
            return 500, bug.body()

    def _size(self) -> int:
        size = self.headers.get("Content-Length", "0")
        if "Transfer-Encoding" in self.headers or not (size.isascii() and size.isdigit()):
            self.close_connection = True
            raise WorldError(411, "length_required", "Send the body with a Content-Length")
        self.left = int(size[:12])
        return self.left

    def _check_host(self) -> None:
        # A web page can point its own name at 127.0.0.1. Its requests still carry that name.
        try:
            name = urlsplit("//" + self.headers.get("Host", "")).hostname
        except ValueError:
            name = None
        if self.server.local and name not in LOCAL_NAMES:
            raise WorldError(421, "wrong_host", "This server answers to localhost only")

    def _body(self, size: int, most: int) -> Row:
        if size > most:
            raise WorldError(413, "too_large", f"The body is too large: at most {most // 1024} KB")
        raw, self.left = self.rfile.read(size), 0
        try:
            body = json.loads(raw) if raw else {}
        except ValueError:
            raise WorldError(400, "bad_json", "The body is not valid JSON") from None
        if not isinstance(body, dict):
            raise WorldError(400, "bad_json", "The body must be a JSON object")
        key = self.headers.get("Idempotency-Key")
        if key and self._takes_key() and body.setdefault("idempotency_key", key) != key:
            raise WorldError(400, "two_keys", "The header and the body name different "
                             "idempotency keys", "Send one of them")  # fmt: skip
        return body

    def _takes_key(self) -> bool:
        asked = self.path.partition("?")[0]
        return any("idempotency_key" in OPS[tool].args
                   for tool, (verb, path) in ROUTES.items()
                   if verb == self.command and path.fullmatch(asked))  # fmt: skip

    def _send(self, status: int, out: Row) -> None:
        # Read what was refused unread, within bounds, or the client never sees the reply.
        left = getattr(self, "left", 0)
        if left:
            self.close_connection = True
            for _ in range(0, min(left, 2 * CONTROL_BODY), 65_536):
                if not self.rfile.read(min(left, 65_536)):
                    break
                left -= 65_536
            self.left = 0
        data = json.dumps(out).encode()
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(data)))
        self.send_header("Cache-Control", "no-store")
        if self.close_connection:
            self.send_header("Connection", "close")
        self.end_headers()
        self.wfile.write(data)

    def send_error(self, code: int, message: str | None = None, explain: str | None = None) -> None:
        self.close_connection = True  # a request that http.server itself refused
        self._send(int(code), WorldError(int(code), "bad_request", "That is not a request this "
                                         "server understands").body())  # fmt: skip

    def log_message(self, format: str, *args: Any) -> None:
        pass


def loopback(host: str) -> bool:
    try:
        return host == "localhost" or ip_address(host).is_loopback
    except ValueError:
        return False


def serve(
    host: str = "127.0.0.1", port: int = PORT, *, allow_remote: bool = False,
    scenario: str | Mapping[str, Any] | None = None, seed: int | None = None,
) -> WorldServer:  # fmt: skip
    """A server that is listening but not yet running: call `serve_forever()`. Port 0 picks a
    free one. The keys of its first session are in `world_keys`, its address in `url`."""
    if not (allow_remote or loopback(host)):
        raise ValueError(f"{host} is not this machine: anyone who can reach it could use the "
                         "world. Allow it with --allow-remote")  # fmt: skip
    return WorldServer((host, port), World(seed, scenario))
