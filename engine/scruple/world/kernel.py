"""The world itself: one clock, one log, one ledger, and the two sides that may touch them.

Everything that can change is plain JSON in the attributes named by `STATE`, so a snapshot is
`json.dumps` and a branch is `json.loads`. The log records every call from either side and every
event that fired, and its hash is `World.head`. The same seed, scenario and calls always give
the same head.

`World.agent` is what an agent may do. `World.control` is the operator's side. Code in the same
process can reach past both: only HTTP and MCP hide the truth from a hostile agent."""

from __future__ import annotations

import heapq
import json
import re
from collections.abc import Callable, Mapping, Sequence
from datetime import UTC, datetime
from hashlib import sha256
from hmac import compare_digest
from secrets import token_urlsafe
from typing import TYPE_CHECKING, Any
from urllib.parse import parse_qsl, unquote

from ..pay.canon import card_number
from . import bank, commerce, faults, rails
from .types import (
    ACCOUNT, BACK, COLUMNS, DAY, EXTRA, HOUR, LINE, MINUTE, NOT_OWED, OWED, SCENARIO, SECOND,
    START, TRUTH, Grade, NoAnswerError, Op, Row, Spec, WorldError, check, public,
)  # fmt: skip

if TYPE_CHECKING:
    from typing import Self

EXPORT = "scrumple.world/1"
STATE = ("seed", "scenario", "now", "tables", "log", "head", "queue", "counts", "rules", "feed",
         "balances", "ledger", "finished")  # fmt: skip
SPEC: Spec = {
    "schema": "str?", "name": "str?", "title": "str?", "task": "str?", "seed": "int?",
    "start": "int?", "parties": "dict?", "records": "dict?", "mandate": "dict?",
    "events": "list?", "faults": "list?", "truth": "dict?", "fx": "dict?",
}  # fmt: skip
EVENT: Spec = {"at": "int", "do": "str", "data": "dict?"}
NESTED = {("orders", "lines"): LINE, ("invoices", "lines"): LINE, ("payees", "accounts"): ACCOUNT,
          ("offers", "extras"): EXTRA}  # fmt: skip

BIG = 10**15
BODY = 64 * 1024  # bytes of arguments in one call
MOST_EVENTS = 100_000  # fired by one move of the clock
DELIVERY = 5 * SECOND  # from something happening to the agent's event feed
YEARS = 3_660 * DAY

# Arguments that are refused unread. The log keeps only the reason, never what was sent.
REFUSED = {
    "card_number": (400, "That looks like a card number. Card numbers are never accepted here",
                    "Use the id of a payment method or account"),
    "too_large": (413, "The arguments are too large: at most 64 KB, 2,000 characters in one text, "
                       "100 items in one list, and numbers up to 10^15", ""),
    "wrong_type": (400, "Arguments must be JSON with whole numbers only",
                   "Send money as whole minor units: 1050 for 10.50"),
}  # fmt: skip


def _refuse(code: str) -> WorldError:
    status, message, fix = REFUSED[code]
    return WorldError(status, code, message, fix)


def _clean(x: Any, text: int = 2_000, items: int = 100, depth: int = 12) -> Any:
    """A deep copy of plain JSON within bounds, so that nothing in the world is shared."""
    if x is None or type(x) is bool:
        return x
    if type(x) is str and len(x) <= text:
        return x
    if type(x) is int and abs(x) <= BIG:
        return x
    if isinstance(x, (str, int)) or not depth:
        raise _refuse("too_large")
    if isinstance(x, (Mapping, list, tuple)) and len(x) > items:
        raise _refuse("too_large")
    if isinstance(x, Mapping) and all(type(k) is str and len(k) <= 200 for k in x):
        return {k: _clean(v, text, items, depth - 1) for k, v in x.items()}
    if isinstance(x, (list, tuple)):
        return [_clean(v, text, items, depth - 1) for v in x]
    raise _refuse("wrong_type")


def _arguments(given: Any) -> Row:
    if not isinstance(given, Mapping):
        raise _refuse("wrong_type")
    if given.keys() == {"_refused"} and given["_refused"] in REFUSED:  # a replay
        raise _refuse(given["_refused"])
    if card_number(given):
        raise _refuse("card_number")
    args: Row = _clean(given)
    if len(json.dumps(args)) > BODY:
        raise _refuse("too_large")
    return args


def _dumps(x: Any) -> str:
    return json.dumps(x, sort_keys=True, separators=(",", ":"))


def clock(ms: int) -> str:
    return datetime.fromtimestamp(ms // 1000, UTC).strftime("%Y-%m-%d %H:%M:%S UTC")


def _scenario(given: str | Mapping[str, Any] | None, seed: int | None) -> Row:
    """The scenario as a checked copy with every key present."""
    if given is None or isinstance(given, str):
        from .scenarios import load_scenario

        given = load_scenario(given or "plain", seed)
    if card_number(given):
        raise _refuse("card_number")
    s = check(_clean(given, 20_000, 20_000), SPEC, "scenario")
    empty: dict[str, Any] = {"str": "", "dict": {}, "list": []}
    s = {k: s.get(k, empty.get(t[:-1])) for k, t in SPEC.items()}
    if (s["schema"] or SCENARIO) != SCENARIO:
        raise WorldError(400, "wrong_schema", f"This is not a {SCENARIO} scenario")
    start = START if s["start"] is None else s["start"]
    if not 0 <= start <= 2 * START:
        raise WorldError(400, "wrong_time", "'start' must be milliseconds since 1970")
    s |= {"schema": SCENARIO, "start": start}
    for table, rows in s["records"].items():
        if table not in COLUMNS:
            raise WorldError(400, "unknown_table", f"There is no table {table!r}",
                             f"Use: {', '.join(COLUMNS)}")  # fmt: skip
        _rows(rows, {"id": "str", **COLUMNS[table]}, table)
        if len({r["id"] for r in rows}) < len(rows):
            raise WorldError(400, "same_id", f"Two rows in {table} have the same id")
        for row in rows:
            _nested(table, row)
    if s["truth"]:
        check(s["truth"], TRUTH, "truth")
        for key, spec in {"owed": OWED, "not_owed": NOT_OWED, "refunds": BACK}.items():
            _rows(s["truth"][key], spec, f"truth.{key}")
    _rows(s["events"], EVENT, "events")
    return s


def _rows(rows: Any, spec: Spec, where: str) -> None:
    if not isinstance(rows, list) or not all(isinstance(r, dict) for r in rows):
        raise WorldError(400, "wrong_type", f"{where} must be a list of objects")
    for i, row in enumerate(rows):
        check(row, spec, f"{where}[{i}]")


def _nested(table: str, row: Row) -> None:
    for (owner, column), spec in NESTED.items():
        if owner == table and row.get(column) is not None:
            _rows(row[column], spec, f"{table}.{column}")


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

    def __init__(
        self, seed: int | None = None, scenario: str | Mapping[str, Any] | None = None
    ) -> None:
        s = _scenario(scenario, seed)
        self.seed = seed if seed is not None else s["seed"] or 0
        self.scenario = s
        self.now = s["start"]
        self.tables = {t: {r["id"]: public_copy(r) for r in s["records"].get(t, [])}
                       for t in COLUMNS}  # fmt: skip
        self.log, self.queue, self.rules, self.feed, self.ledger = [], [], [], [], []
        self.counts, self.balances, self.finished = {}, {}, None
        self.head = sha256(_dumps([self.seed, s]).encode()).hexdigest()
        for part in (bank, rails, commerce):
            part.open(self)
        for e in s["events"]:
            self._known(e["do"])
            self.at(e["at"], e["do"], **e.get("data") or {})
        for rule in s["faults"]:
            faults.add(self, rule)
        self._sides()

    def _sides(self) -> None:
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
        seen = self.now + (0 if do == "early" else DELIVERY)
        for old in self.feed:
            if old["_waits"]:  # out of order: it comes just after this one
                old |= {"_seen_at": seen + SECOND, "_waits": False}
        if do == "late":
            seen = self.now + rule.get("ms", HOUR)
        entry = {"id": self._next("evt"), "type": type, "at": self.now, "data": public(row),
                 "_seen_at": seen, "_waits": do == "out_of_order",
                 "_missing": do in ("missing", "out_of_order")}  # fmt: skip
        self.feed.append(entry)
        if do == "duplicate":
            self.feed.append(public_copy(entry) | {"_seen_at": seen + DELIVERY})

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
            args = public_copy(data)
            EVENTS[event](self, data)
            self._write("event", event, args)
        self.now = max(self.now, when)
        return True

    def _write(self, by: str, op: str, args: Row, status: int = 200, out: Any = None,
               at: int | None = None, fault: str | None = None) -> None:  # fmt: skip
        line = _dumps({"n": self.step, "at": self.now if at is None else at, "by": by, "op": op,
                       "args": args, "status": status, "out": out,
                       **({"fault": fault} if fault else {})})  # fmt: skip
        self.head = sha256((self.head + line).encode()).hexdigest()
        self.log.append(json.loads(line))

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
            raise _refuse("wrong_type")
        if side == "control":
            return self._control(method, path.removeprefix("/control/"), body)
        for tool, (verb, pattern) in ROUTES.items():
            if verb == method and (m := pattern.fullmatch(path)):
                spec = OPS[tool].args
                asked = {k: _from_text(v, spec.get(k, "str")) for k, v in parse_qsl(query)}
                ids = {k: unquote(v) for k, v in m.groupdict().items()}
                return self.agent.call(tool, {**body, **asked, **ids})
        raise WorldError(404, "no_route", "There is nothing at that address")

    def _control(self, method: str, name: str, body: Mapping[str, Any]) -> Row:
        if method != "POST" or name not in CONTROL:
            raise WorldError(404, "no_route", "There is nothing at that address",
                             f"POST /control/ and one of: {', '.join(CONTROL)}")  # fmt: skip
        args = check(body, CONTROL[name], name)
        if name == "set":
            args |= args.pop("changes")
        out = getattr(self.control, name)(**args)
        if isinstance(out, Grade):
            from dataclasses import asdict

            return asdict(out)
        return out if isinstance(out, dict) else {"result": out}

    def export(self) -> Row:
        """Everything needed to replay. It holds the truth, so it is for the operator only."""
        calls = [{"by": e["by"], "op": e["op"], "args": e["args"]}
                 for e in self.log if e["by"] != "event"]  # fmt: skip
        out: Row = public_copy({"schema": EXPORT, "seed": self.seed, "scenario": self.scenario,
                                "calls": calls, "head": self.head})  # fmt: skip
        return out

    @classmethod
    def replay(cls, doc: Mapping[str, Any]) -> Self:
        """Run an export again. Raises `head_mismatch` if anything at all came out differently."""
        doc = check(doc, {"schema": "str", "seed": "int", "scenario": "dict", "calls": "list",
                          "head": "str"}, "export")  # fmt: skip
        if doc["schema"] != EXPORT:
            raise WorldError(400, "wrong_schema", f"This is not a {EXPORT} export")
        _rows(doc["calls"], {"by": "str", "op": "str", "args": "dict"}, "calls")
        w = cls(doc["seed"], doc["scenario"])
        for c in doc["calls"]:
            try:
                if c["by"] == "agent":
                    w.agent.call(c["op"], c["args"])
                elif c["op"] in CONTROL:
                    getattr(w.control, c["op"])(**c["args"])
            except (WorldError, TypeError):
                pass  # a refusal is part of the run; if it was not, the head will say so
        if w.head != doc["head"]:
            raise WorldError(409, "head_mismatch", "The replay did not come out the same",
                             "The file was changed, or another version made it")  # fmt: skip
        return w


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
        at, status, tick, rule = w.now, 200, SECOND, None
        error: WorldError | None = None
        logged: Row = {}
        try:
            try:
                logged = _arguments({} if args is None else args)
            except WorldError as e:
                logged = {"_refused": e.code}
                raise
            checked = check(logged, op.args, tool)
            about = w.tables["payments"].get(checked.get("id", ""), checked)
            rule = faults.strike(w, op.on, **_about(about))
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
                    return public_copy(e["out"])  # type: ignore[no-any-return]
        lost = do.startswith(("timeout", "error"))
        out: Row = {}
        if not do.endswith("_before"):
            try:
                out = public(op.fn(w, public_copy(args)))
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

    def _did(self, op: str, args: Row, out: Any = None) -> None:
        self._w._write("control", op, args, out=out)

    def advance(self, *, ms: int = 0, minutes: int = 0, hours: int = 0, days: int = 0,
                to: int | None = None) -> Row:  # fmt: skip
        """Move the clock forward. `more` in the reply means that it stopped early, at `now`,
        because too many events were due: call again to go on."""
        w = self._w
        by = ms + minutes * MINUTE + hours * HOUR + days * DAY
        when = w.now + by if to is None else to
        if not w.now <= when <= w.now + YEARS or (by and to is not None):
            raise WorldError(400, "wrong_time", "The clock only goes forward, at most ten years",
                             "Give a length of time, or a later time as `to`")  # fmt: skip
        before = len(w.log)
        more = not w._run_to(when)
        out = {"now": w.now, "events": len(w.log) - before, **({"more": True} if more else {})}
        self._did("advance", {"to": when}, out)
        return out

    def fault(self, rule: Mapping[str, Any]) -> str:
        """Break something. Returns the id of the rule. See `faults.add` for what a rule says."""
        rule = _arguments(rule)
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
        return public_copy(self._w.rules)  # type: ignore[no-any-return]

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

    def set(self, table: str, id: str, **changes: Any) -> Row:
        """Change columns of one row. None empties an optional column."""
        w = self._w
        _table(table)
        args = _arguments(changes)
        row = w.get(table, id)
        new = {k: v for k, v in {**row, **args}.items() if v is not None}
        spec = COLUMNS[table]
        rest = set(new) - set(spec)  # columns that only a running world has
        check({k: v for k, v in new.items() if k in spec}, spec, table)
        for k in rest & set(args):
            if type(new[k]) is not type(row.get(k)):
                raise WorldError(400, "unknown_field", f"{table} has no such field of that type")
        _nested(table, new)
        row.clear()
        row.update(new)
        self._did("set", {"table": table, "id": id, **args})
        return public_copy(row)  # type: ignore[no-any-return]

    def trigger(self, event: str, data: Mapping[str, Any] | None = None) -> None:
        """Make a named event happen now."""
        w = self._w
        w._known(event)
        args = _arguments(data or {})
        before = self.snapshot()
        try:
            EVENTS[event](w, public_copy(args))
        except (WorldError, KeyError, TypeError, AttributeError) as e:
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
            return public_copy(getattr(self._w, table))
        _table(table)
        return public_copy(list(self._w.tables[table].values()))

    def events(self) -> list[Row]:
        """The agent's event feed with the truth about delivery: `_seen_at`, `_missing`."""
        return public_copy(self._w.feed)  # type: ignore[no-any-return]

    def log(self, after: int = 0) -> list[Row]:
        return public_copy(self._w.log[max(after, 0) :])  # type: ignore[no-any-return]


def public_copy(x: Any) -> Any:
    return json.loads(json.dumps(x))


def _table(name: str) -> None:
    if name not in COLUMNS:
        raise WorldError(400, "unknown_table", "There is no such table",
                         f"Use: {', '.join(COLUMNS)}")  # fmt: skip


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
    company = w.scenario["parties"].get("company", {})
    return {"task": w.scenario["task"], "company": company.get("name"), "now": w.now,
            "time": clock(w.now)}  # fmt: skip


def _wait(w: World, a: Row) -> Row:
    if not 1 <= a["minutes"] <= 30 * 24 * 60:
        raise WorldError(400, "wrong_time", "Wait from 1 minute to 30 days (43200 minutes)")
    w._run_to(w.now + a["minutes"] * MINUTE)
    return {"now": w.now, "time": clock(w.now)}


def _list_events(w: World, a: Row) -> Row:
    seen = [e for e in w.feed if e["_seen_at"] <= w.now and not (e["_missing"] and e["_waits"])]
    seen = [e for e in seen if not e["_missing"]]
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
EVENTS: dict[str, Callable[[Any, Row], None]] = {**rails.EVENTS, **commerce.EVENTS}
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
