"""The world's own server, with the debugger added.

An agent uses `/v1/*` as before. The page is at `/debug`, and its data at
`POST /control/debug/<name>`, for the control key only: it shows the truth. Looking never changes
the live world. Every view is made from a copy.

It listens on this machine only, and keeps its runs in memory until someone saves them."""

from __future__ import annotations

from collections.abc import Callable, Sequence
from dataclasses import dataclass, field, replace
from functools import cached_property
from pathlib import Path
from threading import Lock, RLock
from typing import Any
from weakref import WeakKeyDictionary

from scruple.debugger.branch import branch, say
from scruple.debugger.compare import compare
from scruple.debugger.tape import dump, load, world_at
from scruple.debugger.timeline import detail, info, steps
from scruple.debugger.types import DebugError, Info, Row, Session, Step, Why, plain
from scruple.debugger.why import why
from scruple.world import World, WorldError
from scruple.world.server import PORT, Handler, WorldServer, loopback
from scruple.world.types import Spec, check

MOST_RUNS = 32  # for one world
LIVE = "live"
PAGE = Path(__file__).parent / "page"
API = "/control/debug/"
FILES = {
    "/debug": ("index.html", "text/html; charset=utf-8"),
    "/debug/page.js": ("page.js", "text/javascript; charset=utf-8"),
    "/debug/page.css": ("page.css", "text/css; charset=utf-8"),
    **{f"/debug/{name}": (name, "font/woff2") for name in (
        "space-grotesk-v22-latin-var.woff2", "martianmono-v6-latin-var.woff2")},
}  # fmt: skip
HEADERS = {
    "Content-Security-Policy": "default-src 'none'; script-src 'self'; style-src 'self'; "
    "font-src 'self'; connect-src 'self'; base-uri 'none'; form-action 'none'; "
    "frame-ancestors 'none'; require-trusted-types-for 'script'",
    "X-Content-Type-Options": "nosniff",
    "Referrer-Policy": "no-referrer",
    "Cache-Control": "no-store",
}


@dataclass
class _Run:
    session: Session
    about: Row  # id, and where the run came from
    causes: dict[int, Why] = field(default_factory=dict)

    @cached_property
    def info(self) -> Info:
        return info(self.session, **self.about)

    @cached_property
    def steps(self) -> tuple[Step, ...]:
        return steps(self.session)


class _Shelf:
    """The runs of one world. The live one is read again when the world has moved."""

    def __init__(self, w: World, sessions: Sequence[Session] = ()) -> None:
        self.lock = RLock()
        self.runs: dict[str, _Run] = {}
        self.made = 0
        self.live = self._live(w)
        for s in sessions:
            self.add(s)

    @staticmethod
    def _live(w: World) -> _Run:
        return _Run(Session(w.export()), {"id": LIVE})

    def get(self, w: World, id: str) -> _Run:
        with self.lock:
            if id == LIVE:
                if self.live.session.run["head"] != w.head:
                    self.live = self._live(w)
                return self.live
            if id not in self.runs:
                raise DebugError("no_run", f"There is no run {id!r}", "", 404)
            return self.runs[id]

    def add(self, s: Session, **about: Any) -> _Run:
        with self.lock:
            if len(self.runs) >= MOST_RUNS:
                raise DebugError("too_many_runs", f"At most {MOST_RUNS} runs are kept",
                                 "Save what you need, then drop a run", 429)  # fmt: skip
            self.made += 1
            id = f"run_{self.made}"
            run = self.runs[id] = _Run(s, {"id": id, **about})
            return run


# One function for each name under /control/debug/. `a` has been checked against its spec.


def _runs(shelf: _Shelf, w: World, a: Row) -> Row:
    with shelf.lock:
        ids = [LIVE, *shelf.runs]
    return {"runs": [plain(shelf.get(w, id).info) for id in ids]}


def _open(shelf: _Shelf, w: World, a: Row) -> Row:
    out: Row = plain(shelf.add(load(a["session"])).info)
    return out


def _run(shelf: _Shelf, w: World, a: Row) -> Row:
    r = shelf.get(w, a["id"])
    return {"info": plain(r.info), "steps": [plain(x) for x in r.steps]}


def _step(shelf: _Shelf, w: World, a: Row) -> Row:
    out: Row = plain(detail(shelf.get(w, a["id"]).session, a["n"]))
    return out


def _branch(shelf: _Shelf, w: World, a: Row) -> Row:
    old, n, then = shelf.get(w, a["id"]).session, a["n"], a.get("then", "same")
    new = branch(old, n, a["change"], then)
    text = say(a["change"], world_at(old, n))
    added = shelf.add(new, parent=a["id"], branched_at=n, changed=text, then=then)
    out: Row = plain(added.info)
    return out


def _why(shelf: _Shelf, w: World, a: Row) -> Row:
    r, m = shelf.get(w, a["id"]), a["mistake"]
    if m not in r.causes:
        r.causes[m] = why(r.session, m)
    out: Row = plain(r.causes[m])
    return out


def _compare(shelf: _Shelf, w: World, a: Row) -> Row:
    x, y = shelf.get(w, a["a"]), shelf.get(w, a["b"])
    found = compare(x.session, y.session, (a["a"], a["b"]))
    out: Row = plain(replace(found, left=x.info, right=y.info))
    return out


def _drop(shelf: _Shelf, w: World, a: Row) -> Row:
    with shelf.lock:
        if a["id"] == LIVE:
            raise DebugError("live_run", "The live run cannot be dropped", "", 409)
        shelf.get(w, a["id"])
        del shelf.runs[a["id"]]
    return {"dropped": a["id"]}


OWN: dict[str, tuple[Spec, Callable[[_Shelf, World, Row], Row]]] = {
    "runs": ({}, _runs),
    "open": ({"session": "dict"}, _open),
    "run": ({"id": "str"}, _run),
    "step": ({"id": "str", "n": "int"}, _step),
    "branch": ({"id": "str", "n": "int", "change": "dict", "then": "str?"}, _branch),
    "why": ({"id": "str", "mistake": "int"}, _why),
    "compare": ({"a": "str", "b": "str"}, _compare),
    "save": ({"id": "str"}, lambda shelf, w, a: dump(shelf.get(w, a["id"]).session)),
    "drop": ({"id": "str"}, _drop),
}


class DebugServer(WorldServer):
    def __init__(
        self, address: tuple[str, int], world: World, sessions: Sequence[Session] = ()
    ) -> None:
        self.shelves: WeakKeyDictionary[World, _Shelf] = WeakKeyDictionary()
        self.shelves[world] = _Shelf(world, sessions)
        self.shelf_lock = Lock()
        super().__init__(address, world)
        self.RequestHandlerClass = DebugHandler

    @property
    def page(self) -> str:
        """The address to open. The key is after the #, so a browser never sends it."""
        return f"{self.url}/debug#key={self.world_keys['control']}"

    def answer(self, method: str, path: str, body: Row, w: World, side: str) -> tuple[int, Row]:
        path_only = path.partition("?")[0]
        if not path_only.startswith(API):
            return super().answer(method, path, body, w, side)
        if side != "control":
            raise WorldError(403, "forbidden", "That key may not be used here")
        own = OWN.get(path_only.removeprefix(API))
        if own is None or method != "POST":
            raise WorldError(404, "no_route", "There is nothing at that address",
                             f"POST {API} and one of: {', '.join(OWN)}")  # fmt: skip
        try:
            return 200, own[1](self._shelf(w), w, check(body, own[0], path_only))
        except DebugError as e:
            return e.status, WorldError(e.status, e.code, e.message, e.fix).body()

    def _shelf(self, w: World) -> _Shelf:
        """Runs belong to the world of the key, and go when that world is closed."""
        with self.shelf_lock:
            if w not in self.shelves:
                self.shelves[w] = _Shelf(w)
            return self.shelves[w]


class DebugHandler(Handler):
    def do_GET(self) -> None:  # noqa: N802
        file = FILES.get(self.path.partition("?")[0])
        if file is None or "Content-Length" in self.headers or "Transfer-Encoding" in self.headers:
            return super().do_GET()
        try:
            self._check_host()
        except WorldError as e:
            return self._send(e.status, e.body())
        try:
            data = (PAGE / file[0]).read_bytes()
        except FileNotFoundError:
            return self._send(404, WorldError(404, "no_page", f"{file[0]} is missing").body())
        self.send_response(200)
        for name, value in {"Content-Type": file[1], **HEADERS}.items():
            self.send_header(name, value)
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)


def serve(
    host: str = "127.0.0.1", port: int = PORT, *, scenario: str | Row | None = None,
    seed: int | None = None, sessions: Sequence[Session] = (),
) -> DebugServer:  # fmt: skip
    """A server that is listening but not yet running: call `serve_forever()`. Its `page` is the
    address to open, and port 0 picks a free one."""
    if not loopback(host):
        raise ValueError(f"{host} is not this machine, and this page shows everything. "
                         "The debugger listens on 127.0.0.1 only")  # fmt: skip
    return DebugServer((host, port), World(seed, scenario), sessions)
