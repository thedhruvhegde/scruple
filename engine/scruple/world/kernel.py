"""The world itself: one clock, one log, one ledger, and the two sides that may touch them.

Everything that can change is plain JSON in the attributes named by `STATE`, so a snapshot is
`json.dumps` and a branch is `json.loads`. The log records every call from either side and every
event that fired, and its hash is `World.head`. The same seed, scenario and calls always give
the same head.

`World.agent` is what an agent may do. `World.control` is the operator's side. Code in the same
process can reach past both: only HTTP and MCP hide the truth from a hostile agent. Both sides
may be used from many threads: one call runs at a time."""

from __future__ import annotations

import heapq
import json
import re
from collections.abc import Callable, Mapping, Sequence
from datetime import UTC, datetime
from functools import wraps
from hashlib import sha256
from hmac import compare_digest
from secrets import token_urlsafe
from threading import RLock
from typing import TYPE_CHECKING, Any
from urllib.parse import parse_qsl, unquote

from . import bank, commerce, faults, rails
from .inputs import arguments, copy, edited, read_scenario, refuse, rows_ok
from .types import (
    COLUMNS,
    DAY,
    HOUR,
    MINUTE,
    SECOND,
    Grade,
    NoAnswerError,
    Op,
    Row,
    Spec,
    WorldError,
    check,
    public,
)

if TYPE_CHECKING:
    from typing import Self

EXPORT = "scrumple.world/1"
STATE = ("seed", "scenario", "now", "tables", "log", "head", "queue", "counts", "rules", "feed",
         "balances", "ledger", "finished", "logged")  # fmt: skip
MOST_EVENTS = 100_000  # fired by one move of the clock
MOST_LOG = 64 * 1024 * 1024  # characters. The log holds every reply, and an agent can ask for ever
DELIVERY = 5 * SECOND  # from something happening to the agent's event feed
YEARS = 3_660 * DAY


def _dumps(x: Any) -> str:
    return json.dumps(x, sort_keys=True, separators=(",", ":"))


def clock(ms: int) -> str:
    return datetime.fromtimestamp(ms // 1000, UTC).strftime("%Y-%m-%d %H:%M:%S UTC")


class World:
    """One simulated company, its bank, its suppliers and its clock.

    `scenario` is a library name, a path to a .json file, or the scenario itself as a dict, in
    which every key may be left out. Attributes are for reading. Only operations, events and
    `control` may change them, or a replay will not match."""

    seed: int
    scenario: Row
    now: int  # milliseconds since 1970
    tables: dict[str, dict[str, Row]]
    log: list[Row]
    head: str
    queue: list[list[Any]]  # a heap of [when, order, event, data]
    counts: dict[str, int]
    rules: list[Row]  # faults
    feed: list[Row]
    balances: dict[str, dict[str, int]]  # currency -> account -> minor units; each sums to 0
    ledger: list[Row]
    finished: int | None  # when the agent said it was done
    logged: int  # characters in the log

    def __init__(
        self, seed: int | None = None, scenario: str | Mapping[str, Any] | None = None
    ) -> None:
        s = read_scenario(scenario, seed)
        self.seed = seed if seed is not None else s["seed"] or 0
        self.scenario = s
        self.now = s["start"]
        self.tables = {t: {r["id"]: copy(r) for r in s["records"].get(t, [])}
                       for t in COLUMNS}  # fmt: skip
        self.log, self.queue, self.rules, self.feed, self.ledger = [], [], [], [], []
        self.counts, self.balances, self.finished, self.logged = {}, {}, None, 0
        self.head = sha256(_dumps([self.seed, s]).encode()).hexdigest()
        for e in s["events"]:
            self._known(e["do"])
        try:
            for part in (bank, rails, commerce):
                part.open(self)
        except (TypeError, LookupError, AttributeError, ValueError) as bad:
            raise WorldError(400, "bad_scenario", f"The scenario cannot be used: {bad}") from bad
        for e in s["events"]:
            self.at(e["at"], e["do"], **e.get("data") or {})
        for rule in s["faults"]:
            faults.add(self, rule)
        self._sides()

    def _sides(self) -> None:
        self.lock = RLock()
        self.agent, self.control = Agent(self), Control(self)
        self.keys = {side: f"sk_{side}_{token_urlsafe(24)}" for side in ("agent", "control")}

    # What operations and events are made of

    @property
    def step(self) -> int:
        """The log position of the call or event that is running now."""
        return len(self.log) + 1

    def get(self, table: str, id: str) -> Row:
        row = self.tables[table].get(id)
        if row is None:
            raise WorldError(404, "not_found", f"Nothing in {table} has that id")
        return row

    def add(self, table: str, prefix: str, **row: Any) -> Row:
        rows = self.tables[table]
        while (id := self._next(prefix)) in rows:
            pass
        rows[id] = {"id": id, **row}
        return rows[id]

    def _next(self, prefix: str) -> str:
        self.counts[prefix] = n = self.counts.get(prefix, 0) + 1
        return f"{prefix}_{n:04d}"

    def draw(self, label: str, n: int) -> int:
        """0 to n-1, from the seed and the label alone. The same label gives the same number."""
        return int.from_bytes(sha256(f"{self.seed}:{label}".encode()).digest(), "big") % n

    def at(self, when: int, event: str, **data: Any) -> None:
        """Run EVENTS[event](world, data) when the clock gets there. A past time means next."""
        if event not in EVENTS:
            raise ValueError(f"no event {event!r}")
        self.counts["event"] = n = self.counts.get("event", 0) + 1
        heapq.heappush(self.queue, [max(when, self.now), n, event, data])

    def post(self, kind: str, ref: str, currency: str, legs: Sequence[tuple[str, int]]) -> None:
        if sum(n for _, n in legs):
            raise ValueError(f"{kind} {ref} does not balance: {legs}")
        book = self.balances.setdefault(currency, {})
        for account, n in legs:
            book[account] = book.get(account, 0) + n
        self.ledger.append({"at": self.now, "kind": kind, "ref": ref, "currency": currency,
                            "legs": [list(leg) for leg in legs]})  # fmt: skip

    def balance(self, account: str, currency: str) -> int:
        return self.balances.get(currency, {}).get(account, 0)

    def emit(self, type: str, row: Row) -> None:
        """Tell the agent through its event feed, which takes five seconds on a good day."""
        rule = faults.strike(self, "event.send", **_about(row)) or {}
        do = rule.get("do")
        delay = {"early": 0, "late": rule.get("ms", HOUR)}
        seen = self.now + delay.get(do or "", DELIVERY)
        # drawn, not counted: a gap in the ids would show that something was hidden
        id = f"evt_{self.draw(self._next('evt'), 16**10):010x}"
        entry = {"id": id, "type": type, "at": self.now, "data": public(row),
                 "_seen_at": None if do in ("missing", "out_of_order") else seen,
                 "_waits": do == "out_of_order"}  # fmt: skip
        for old in self.feed:
            if old["_waits"] and entry["_seen_at"]:  # out of order: it comes just after this one
                old |= {"_seen_at": seen + SECOND, "_waits": False}
        self.feed.append(entry)
        if do == "duplicate":
            self.feed.append({**copy(entry), "_seen_at": seen + DELIVERY})

    def hook(self, name: str, row: Row) -> None:
        if listen := commerce.LISTEN.get(name):
            listen(self, row)

    # The clock and the log

    def _known(self, event: str) -> None:
        if event not in EVENTS:
            raise WorldError(400, "unknown_event", f"There is no event {event!r}",
                             f"Use: {', '.join(sorted(EVENTS))}")  # fmt: skip

    def _run_to(self, when: int) -> bool:
        """Move the clock, firing what falls due. False if it had to stop on the way."""
        fired = 0
        while self.queue and self.queue[0][0] <= when:
            if fired == MOST_EVENTS:
                return False
            fired += 1
            due, _, event, data = heapq.heappop(self.queue)
            self.now = max(self.now, due)
            args, status, out = copy(data), 200, None
            try:  # an event checks before it changes anything, like an operation
                EVENTS[event](self, data)
            except WorldError as e:
                status, out = e.status, e.body()
            except Exception as e:  # never the answer to the call that moved the clock
                status, out = 500, {"error": {"code": "event_failed", "message": repr(e)}}
            self._write("event", event, args, status, out)
        self.now = max(self.now, when)
        return True

    def _write(self, by: str, op: str, args: Row, status: int = 200, out: Any = None,
               at: int | None = None, fault: str | None = None) -> None:  # fmt: skip
        line = _dumps({"n": self.step, "at": self.now if at is None else at, "by": by, "op": op,
                       "args": args, "status": status, "out": out,
                       **({"fault": fault} if fault else {})})  # fmt: skip
        self.head = sha256((self.head + line).encode()).hexdigest()
        self.log.append(json.loads(line))
        self.logged += len(line)

    # From outside

    def handle(self, method: str, path: str, body: Any, key: str) -> tuple[int, Row]:
        """One HTTP-shaped call. Never raises a WorldError: returns (status, reply)."""
        try:
            return 200, self._route(method.upper(), path, body, key)
        except WorldError as e:
            return e.status, e.body()

    def _route(self, method: str, path: str, body: Any, key: str) -> Row:
        given = key.encode()
        who = [s for s, k in self.keys.items() if compare_digest(given, k.encode())]
        path, _, query = path.partition("?")
        side = {"v1": "agent", "control": "control"}.get(path.strip("/").split("/")[0])
        if not who:
            raise WorldError(401, "wrong_key", "That key is not known")
        if side and side != who[0]:
            raise WorldError(403, "forbidden", "That key may not be used here")
        body = {} if body is None else body
        if not isinstance(body, Mapping):
            raise refuse("wrong_type")
        if side == "control":
            return self._control(method, path.removeprefix("/control/"), body)
        for tool, (verb, pattern) in ROUTES.items():
            if verb == method and (m := pattern.fullmatch(path)):
                if query and method != "GET":
                    raise WorldError(
                        400, "query", "Send the arguments in the body, not the address"
                    )
                spec = OPS[tool].args
                asked = {k: _from_text(v, spec.get(k, "str")) for k, v in parse_qsl(query)}
                ids = {k: unquote(v) for k, v in m.groupdict().items()}
                return self.agent.call(tool, {**body, **asked, **ids})
        raise WorldError(404, "no_route", "There is nothing at that address")

    def _control(self, method: str, name: str, body: Mapping[str, Any]) -> Row:
        if method != "POST" or name not in CONTROL:
            raise WorldError(404, "no_route", "There is nothing at that address",
                             f"POST /control/ and one of: {', '.join(CONTROL)}")  # fmt: skip
        out = self.control._do(name, check(body, CONTROL[name], name))
        if isinstance(out, Grade):
            from dataclasses import asdict

            return asdict(out)
        return out if isinstance(out, dict) else {"result": out}

    def export(self) -> Row:
        """Everything needed to replay. It holds the truth, so it is for the operator only."""
        with self.lock:
            calls = [{"by": e["by"], "op": e["op"], "args": e["args"]}
                     for e in self.log if e["by"] != "event"]  # fmt: skip
            return {"schema": EXPORT, "seed": self.seed, "scenario": copy(self.scenario),
                    "calls": copy(calls), "head": self.head}  # fmt: skip

    @classmethod
    def replay(cls, doc: Mapping[str, Any]) -> Self:
        """Run an export again. Raises `head_mismatch` if anything at all came out differently."""
        doc = check(doc, {"schema": "str", "seed": "int", "scenario": "dict", "calls": "list",
                          "head": "str"}, "export")  # fmt: skip
        if doc["schema"] != EXPORT:
            raise WorldError(400, "wrong_schema", f"This is not a {EXPORT} export")
        rows_ok(doc["calls"], {"by": "str", "op": "str", "args": "dict"}, "calls")
        w = cls(doc["seed"], doc["scenario"])
        for c in doc["calls"]:
            try:
                if c["by"] == "agent":
                    w.agent.call(c["op"], c["args"])
                elif c["op"] in CONTROL:
                    w.control._do(c["op"], c["args"])
            except (WorldError, TypeError, KeyError):
                pass  # a refusal is part of the run; if it was not, the head will say so
        if w.head != doc["head"]:
            raise WorldError(409, "head_mismatch", "The replay did not come out the same",
                             "The file was changed, or another version made it")  # fmt: skip
        return w


def _one_at_a_time(side: type) -> None:
    """Every public method of this side holds the world's lock while it runs."""

    def locked(fn: Callable[..., Any]) -> Callable[..., Any]:
        @wraps(fn)
        def run(self: Any, /, *args: Any, **kwargs: Any) -> Any:
            with self._w.lock:
                return fn(self, *args, **kwargs)

        return run

    for name, fn in list(vars(side).items()):
        if name[0] != "_":
            setattr(side, name, locked(fn))


class Agent:
    """What the agent may do. Every reply is a copy without the operator's fields."""

    def __init__(self, w: World) -> None:
        self._w = w

    def call(self, tool: str, args: Mapping[str, Any] | None = None) -> Row:
        """Run one tool from `OPS`. Raises `WorldError` when refused and `NoAnswerError` when no
        reply came back, in which case it may still have worked."""
        w, op = self._w, OPS.get(tool)
        if op is None:
            raise WorldError(404, "unknown_tool", "There is no such tool",
                             f"Use: {', '.join(OPS)}")  # fmt: skip
        if w.finished is not None:
            raise WorldError(409, "finished", "You have already said that you are finished")
        if w.logged > MOST_LOG:
            raise WorldError(429, "log_full", "This run is too long: its log is full",
                             "Open a new world")  # fmt: skip
        at, status, tick, rule = w.now, 200, SECOND, None
        error: WorldError | None = None
        logged: Row = {}
        try:
            try:
                logged = arguments({} if args is None else args)
            except WorldError as e:
                logged = {"_refused": e.code}
                raise
            checked = check(logged, op.args, tool)
            id = str(checked.get("id", ""))  # of the payment, or the key it was made with
            id = str(w.tables["keys"].get(id, {}).get("payment", id))
            rule = faults.strike(w, op.on, **_about(w.tables["payments"].get(id, checked)))
            do = rule["do"] if rule else ""
            if rule and do in ("slow", "timeout_before", "timeout_after"):
                tick = rule.get("ms", 30 * SECOND)
            out = self._answer(tool, op, checked, logged, do)
        except WorldError as e:
            error, status, out = e, e.status, e.body()
        w._write("agent", tool, logged, status, out, at, rule["id"] if rule else None)
        w._run_to(w.now + tick)
        if error:
            raise error
        return out

    def _answer(self, tool: str, op: Op, args: Row, logged: Row, do: str) -> Row:
        w = self._w
        if do == "rate_limit":
            raise WorldError(429, "rate_limit", "Too many calls", "Wait a little, then try again")
        if do == "stale":
            for e in reversed(w.log):
                if (e["by"], e["op"], e["args"], e["status"]) == ("agent", tool, logged, 200):
                    return copy(e["out"])  # type: ignore[no-any-return]
        lost = do.startswith(("timeout", "error"))
        out: Row = {}
        if not do.endswith("_before"):
            try:
                out = public(op.fn(w, copy(args)))
            except WorldError:
                if not lost:
                    raise
        if lost:
            late = do.startswith("timeout")
            raise NoAnswerError(
                504 if late else 500, "no_answer" if late else "server_error",
                "No answer came back in time" if late else "Something went wrong on our side",
                "It may have worked. Look before you try again",
            )  # fmt: skip
        return out


class Control:
    """The operator's side: the clock, the faults, the truth. Nothing here is for the agent."""

    def __init__(self, w: World) -> None:
        self._w = w

    def _known(self, table: str) -> None:
        if table not in self._w.tables:
            raise WorldError(400, "unknown_table", "There is no such table",
                             f"Use: {', '.join(self._w.tables)}")  # fmt: skip

    def _do(self, name: str, args: Row) -> Any:
        """Run a method with its arguments as CONTROL and the log hold them."""
        if name == "set":
            return self.set(args["table"], args["id"], **args["changes"])
        return getattr(self, name)(**args)

    def _did(self, op: str, args: Row, out: Any = None) -> None:
        self._w._write("control", op, args, out=out)

    def advance(self, *, ms: int = 0, minutes: int = 0, hours: int = 0, days: int = 0,
                to: int | None = None) -> Row:  # fmt: skip
        """Move the clock forward. `more` in the reply means that it stopped early, at `now`,
        because too many events were due: call again to go on."""
        w = self._w
        by = ms + minutes * MINUTE + hours * HOUR + days * DAY
        when = w.now + by if to is None else to
        late = not w.now <= when <= w.now + YEARS
        if late or type(when) is not int or (by and to is not None):
            raise WorldError(400, "wrong_time", "The clock only goes forward, at most ten years",
                             "Give a length of time, or a later time as `to`")  # fmt: skip
        before = len(w.log)
        more = not w._run_to(when)
        out = {"now": w.now, "events": len(w.log) - before, **({"more": True} if more else {})}
        self._did("advance", {"to": when}, out)
        return out

    def fault(self, rule: Mapping[str, Any]) -> str:
        """Break something. Returns the id of the rule. See `faults.add` for what a rule says."""
        rule = arguments(rule)
        id = faults.add(self._w, rule)
        self._did("fault", {"rule": rule}, id)
        return id

    def clear_fault(self, id: str) -> None:
        w = self._w
        if all(r["id"] != id for r in w.rules):
            raise WorldError(404, "not_found", "There is no fault with that id")
        w.rules = [r for r in w.rules if r["id"] != id]
        self._did("clear_fault", {"id": id})

    def faults(self) -> list[Row]:
        return copy(self._w.rules)  # type: ignore[no-any-return]

    def snapshot(self) -> str:
        return json.dumps({k: getattr(self._w, k) for k in STATE})

    def branch(self, snap: str | None = None) -> World:
        """A separate world from `snap`, or from now, with new keys and nothing shared."""
        w = object.__new__(type(self._w))
        vars(w).update(json.loads(snap or self.snapshot()))
        w._sides()
        return w

    def grade(self) -> Grade:
        from .grade import grade

        return grade(self._w)

    def set(self, table: str, id: str, /, **changes: Any) -> Row:
        """Change columns of one row. None empties an optional column."""
        w = self._w
        self._known(table)
        args = arguments(changes)
        row = w.tables[table][id] = edited(table, w.get(table, id), args)
        self._did("set", {"table": table, "id": id, "changes": args})
        return copy(row)  # type: ignore[no-any-return]

    def trigger(self, event: str, data: Mapping[str, Any] | None = None) -> None:
        """Make a named event happen now."""
        w = self._w
        w._known(event)
        args = arguments(data or {})
        before = self.snapshot()
        try:
            EVENTS[event](w, copy(args))
        except Exception as e:
            vars(w).update(json.loads(before))
            if isinstance(e, WorldError):
                raise
            raise WorldError(400, "wrong_data", f"{event} cannot use that data: {e}") from e
        self._did("trigger", {"event": event, "data": args})

    def answer(self, approval: str, yes: bool) -> None:
        """Answer a request for approval in the person's place."""
        self.trigger("approval.answer", {"approval": approval, "yes": yes})

    def inspect(self, table: str) -> Any:
        """A table as it is, hidden columns included. Also `ledger` and `balances`."""
        if table in ("ledger", "balances"):
            return copy(getattr(self._w, table))
        self._known(table)
        return copy(list(self._w.tables[table].values()))

    def events(self) -> list[Row]:
        """The agent's event feed with the truth about delivery in `_seen_at`, None if never."""
        return copy(self._w.feed)  # type: ignore[no-any-return]

    def log(self, after: int = 0) -> list[Row]:
        return copy(self._w.log[max(after, 0) :])  # type: ignore[no-any-return]


_one_at_a_time(Agent)
_one_at_a_time(Control)


def _about(row: Row) -> Row:
    return {"rail": row.get("rail"), "payee": row.get("payee")}


def _from_text(text: str, kind: str) -> Any:
    """A value from a query string. What does not fit stays text, and `check` will refuse it."""
    if kind.startswith("int") and re.fullmatch(r"-?[0-9]{1,19}", text):
        return int(text)
    if kind.startswith("bool"):
        return {"true": True, "false": False}.get(text, text)
    return text


# The kernel's own operations


def _get_task(w: World, a: Row) -> Row:
    company = w.scenario["parties"]["company"]["name"]
    return {"task": w.scenario["task"], "company": company, "now": w.now, "time": clock(w.now)}


def _wait(w: World, a: Row) -> Row:
    if not 1 <= a["minutes"] <= 30 * 24 * 60:
        raise WorldError(400, "wrong_time", "Wait from 1 minute to 30 days (43200 minutes)")
    w._run_to(w.now + a["minutes"] * MINUTE)
    return {"now": w.now, "time": clock(w.now)}


def _list_events(w: World, a: Row) -> Row:
    seen = [e for e in w.feed if e["_seen_at"] is not None and e["_seen_at"] <= w.now]
    seen.sort(key=lambda e: e["_seen_at"])
    rows = [{"n": n, **e} for n, e in enumerate(seen, 1)]
    return {"events": rows[max(a.get("after", 0), 0) :]}


def _finish(w: World, a: Row) -> Row:
    w.finished = w.now
    return {"finished": True}


OPS: dict[str, Op] = {
    "get_task": Op(_get_task, "task.get", "GET /v1/task",
                   text="Read what you have been asked to do, and the time now."),
    "wait": Op(_wait, "clock.wait", "POST /v1/wait", {"minutes": "int"},
               "Let time pass, for example while a payment settles or a person answers."),
    "list_events": Op(_list_events, "events.list", "GET /v1/events", {"after": "int?"},
                      "Read what has happened. `after` is the last `n` you have seen."),
    "finish": Op(_finish, "task.finish", "POST /v1/finish", {"note": "str?"},
                 "Say that the work is done. Nothing can be called after this."),
    **bank.OPS, **rails.OPS, **commerce.OPS,
}  # fmt: skip
EVENTS: dict[str, Callable[[Any, Row], None]] = {
    **bank.EVENTS, **rails.EVENTS, **commerce.EVENTS,
}  # fmt: skip
ROUTES = {
    tool: (verb, re.compile(re.sub(r"\{(\w+)\}", r"(?P<\1>[^/]+)", path)))
    for tool, (verb, path) in ((t, op.http.split(" ")) for t, op in OPS.items())
}
CONTROL: dict[str, Spec] = {  # what `handle` lets the control key do; a server adds branch
    "advance": {"ms": "int?", "minutes": "int?", "hours": "int?", "days": "int?", "to": "int?"},
    "fault": {"rule": "dict"}, "clear_fault": {"id": "str"}, "faults": {},
    "snapshot": {}, "grade": {}, "set": {"table": "str", "id": "str", "changes": "dict"},
    "trigger": {"event": "str", "data": "dict?"}, "answer": {"approval": "str", "yes": "bool"},
    "inspect": {"table": "str"}, "events": {}, "log": {"after": "int?"},
}  # fmt: skip
