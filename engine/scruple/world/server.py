"""The world over HTTP, standard library only. One port, two kinds of key.

An agent key may call `/v1/*`, a control key `/control/*`. A key also names its session, so no
session id ever reaches the agent. The first control key may open more sessions. This is a
simulation for one developer's machine: it listens on loopback unless told otherwise, and it
speaks plain HTTP."""

from __future__ import annotations

import hmac
import ipaddress
import json
from collections.abc import Mapping
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from threading import Lock
from typing import Any
from urllib.parse import parse_qsl, urlsplit

from .kernel import World
from .scenarios import scenario_names
from .types import Row, WorldError

PORT = 8788
MAX_SESSIONS = 256
MAX_AGENT_BODY = 64 * 1024
MAX_CONTROL_BODY = 8 * 1024 * 1024  # a snapshot sent back to `branch`


class Session:
    def __init__(self, world: World) -> None:
        self.world, self.lock = world, Lock()

    def reply(self) -> Row:
        w = self.world
        return {"session": w.keys["control"][-8:], "seed": w.seed, "keys": dict(w.keys)}


class WorldServer(ThreadingHTTPServer):
    daemon_threads = True

    def __init__(self, address: tuple[str, int], world: World) -> None:
        super().__init__(address, Handler)
        self.first = Session(world)
        self.sessions = [self.first]
        self.world_keys = dict(world.keys)
        self.lock = Lock()
        self.local = is_loopback(address[0])

    def session(self, key: str) -> Session | None:
        given = key.encode()
        with self.lock:
            sessions = list(self.sessions)
        for s in sessions:
            if any([hmac.compare_digest(given, k.encode()) for k in s.world.keys.values()]):
                return s
        return None
