"""A recorded run, played again.

A session holds the calls and not the replies, so everything the debugger shows comes from
playing the calls in a new world. `load` proves that this gives the recorded run.

Most calls write their log entry and then fire what falls due. Waiting, and moving the clock, fire
first and write their entry after. So a run can be cut between two calls, and nowhere else."""

from __future__ import annotations

from collections.abc import Callable, Mapping, Sequence
from typing import Any

from scruple.debugger.types import SESSION, DebugError, Row, Session
from scruple.pay import PayError
from scruple.pay.canon import digest
from scruple.pay.receipt import OUTCOME, SCHEMA
from scruple.world import World, WorldError
from scruple.world.kernel import CONTROL, EXPORT
from scruple.world.types import check

Watch = Callable[[World, Row], None]  # the world just after an entry, and the entry
BROKEN = (WorldError, TypeError, LookupError, AttributeError, ValueError)
MOST_TEXT = 20_000  # characters of `agent`, and of each thing the agent said


class Watched(World):
    """A world that tells `watch` of each entry, when the entry is written."""

    watch: Watch | None = None

    def _write(self, *args: Any, **kwargs: Any) -> None:
        super()._write(*args, **kwargs)
        if self.watch:
            self.watch(self, self.log[-1])


def debug_error(e: Exception) -> DebugError:
    """What the world refused, in the debugger's own shape."""
    if isinstance(e, WorldError):
        return DebugError(e.code, e.message, e.fix, e.status)
    return DebugError("bad_file", f"This run cannot be read: {type(e).__name__}")


def play(run: Row, calls: Sequence[Row] | None = None) -> Watched:
    """A new world after the run's calls, or after these."""
    w = Watched(run["seed"], run["scenario"])
    for c in run["calls"] if calls is None else calls:
        put(w, c)
    return w


def put(w: World, c: Row) -> WorldError | None:
    """Make one call of a run. A refusal is part of the run, so it is returned."""
    try:
        if c["by"] == "agent":
            w.agent.call(c["op"], c["args"])
        elif c["op"] in CONTROL:
            w.control._do(c["op"], c["args"])
    except WorldError as e:
        return e
    return None


def load(doc: Mapping[str, Any]) -> Session:
    """A saved session, or a bare export of a world. Refused unless it replays to the same end."""
    try:
        if doc.get("schema") == EXPORT:
            doc = {"schema": SESSION, "run": dict(doc)}
        elif doc.get("schema") != SESSION:
            raise DebugError("wrong_schema", f"This is not a {SESSION} or a {EXPORT} file")
        doc = check(doc, {"schema": "str", "run": "dict", "agent": "str?", "said": "dict?",
                          "receipts": "list?"}, "session")  # fmt: skip
        w = World.replay(doc["run"])
        calls = [e for e in w.log if e["by"] != "event"]
        if len(calls) != len(doc["run"]["calls"]):
            raise DebugError("bad_file", "The run lists a call that left no trace in its log")
        said = {int(n): text for n, text in doc.get("said", {}).items()}
        if any(type(t) is not str for t in said.values()) or not said.keys() <= {
            e["n"] for e in w.log
        }:
            raise DebugError("bad_file", "`said` must give texts, by position in the log")
        if any(len(t) > MOST_TEXT for t in (doc.get("agent", ""), *said.values())):
            raise DebugError("too_large", f"One text may have {MOST_TEXT:,} characters at most")
        return Session(doc["run"], doc.get("agent", ""), said,
                       tuple(_receipt(r) for r in doc.get("receipts", ())))  # fmt: skip
    except BROKEN as e:
        raise debug_error(e) from e


def _receipt(given: Any) -> Row:
    """Its shape only. A receipt does not carry its public key, so the signature is not checked."""
    r: Row = check(given, {"body": "dict", "kid": "str", "signature": "str"}, "receipt")
    try:
        digest(r["body"])
    except (PayError, TypeError, ValueError) as e:
        raise DebugError("bad_receipt", f"One receipt cannot be read: {e}") from e
    body = r["body"]
    if body.get("schema") == OUTCOME:
        if type(body["outcome"]["at"]) is not int:
            raise DebugError("bad_receipt", "One receipt does not say when its payment ended")
    elif body.get("schema") != SCHEMA:
        raise DebugError("bad_receipt", f"One receipt is neither a {SCHEMA} nor a {OUTCOME}")
    else:
        decision, intent = body["decision"], body["intent"]
        texts = [decision["verdict"], intent["id"], intent["payee"], intent["currency"],
                 *(x for f in decision["findings"] for x in (f["text"], f["result"]))]  # fmt: skip
        whole = [decision["decided_at"], intent["amount_minor"]]
        if (
            decision["verdict"] not in ("approve", "hold", "stop")
            or any(type(t) is not str for t in texts)
            or any(type(n) is not int for n in whole)
        ):
            raise DebugError("bad_receipt", "One receipt does not hold a decision")
    return r


def dump(s: Session) -> Row:
    return {"schema": SESSION, "run": s.run, "agent": s.agent,
            "said": {str(n): text for n, text in s.said.items()},
            "receipts": [dict(r) for r in s.receipts]}  # fmt: skip


def spans(s: Session) -> list[tuple[int, int]]:
    """For each call: its own place in the log, and the last entry that its running wrote."""
    out: list[tuple[int, int]] = []
    w = play(s.run, ())
    for c in s.run["calls"]:
        before = len(w.log)
        put(w, c)
        out += [(e["n"], len(w.log)) for e in w.log[before:] if e["by"] != "event"]
    return out


def positions(s: Session) -> tuple[int, ...]:
    """The place in the log of each of the run's calls."""
    return tuple(n for n, _ in spans(s))


def call_at(s: Session, n: int) -> int:
    """Which call wrote entry `n`, or fired it. One past the end is the end of the run."""
    ends = [end for _, end in spans(s)]
    if type(n) is not int or not 1 <= n <= (ends[-1] if ends else 0) + 1:
        raise DebugError("no_step", f"This run has no step {n}", "", 404)
    return next((i for i, end in enumerate(ends) if n <= end), len(ends))


def world_at(s: Session, n: int) -> World:
    """A new world just before the call that wrote entry `n`. To go on from the end of a run with
    an agent of your own, ask for one step past the last. Its `export()` is the longer run."""
    return play(s.run, s.run["calls"][: call_at(s, n)])
