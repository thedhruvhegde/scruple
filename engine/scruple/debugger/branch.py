"""Go back to a step of a run, change one thing, and run on.

The change happens just before the call at that step. `then` says who goes on from there:

- `same`: the recorded calls, from that one on, with the same arguments, refused or not. It is
  not what the agent would have done, since a real agent reads the replies.
- `careful`, `naive`: the world's scripted agents, in place of the recorded calls.
- `stop`: nobody. The run ends there, ready for an agent of your own (`tape.world_at`).

With any but `same`, the operator's later steps are left out too. Receipts and words that belong to
step `n` or later are always left out: nobody asked Scrumple again. The truth never changes: after
a change to what is owed, the grade is still by the old truth."""

from __future__ import annotations

from collections.abc import Callable, Mapping
from contextlib import suppress
from typing import Any

from scruple.debugger.tape import call_at, debug_error, play, put, spans
from scruple.debugger.timeline import steps
from scruple.debugger.types import DebugError, Row, Session
from scruple.debugger.words import FAULTS
from scruple.pay import PayError, Scrumple, Signer
from scruple.pay.canon import digest
from scruple.world import World, WorldError, WorldFacts, WorldRail, mandate_of
from scruple.world.agents import careful, naive
from scruple.world.types import Spec, check

THEN = ("same", "careful", "naive", "stop")
CHANGES: Mapping[str, Spec] = {
    "set": {"do": "str", "table": "str", "id": "str", "changes": "dict"},
    "answer": {"do": "str", "approval": "str", "yes": "bool"},
    "fault": {"do": "str", "rule": "dict"},
    "clear_fault": {"do": "str", "id": "str"},
    "call": {"do": "str", "op": "str", "args": "dict"},
    "skip": {"do": "str"},
    "none": {"do": "str"},
}


def branch(s: Session, n: int, change: Mapping[str, Any], then: str = "same") -> Session:
    """A new run from step `n` of this one."""
    change = _checked(change)
    if then not in THEN:
        raise DebugError("unknown_agent", f"Nobody is called {then!r}", f"Use: {', '.join(THEN)}")
    at, calls = call_at(s, n), s.run["calls"]
    own = spans(s)[at][0] if at < len(calls) else n
    if own != n:
        raise DebugError("no_branch", "A run can be cut before a call, not before an event",
                         f"Branch at step {own}, whose running made this happen")  # fmt: skip
    w = play(s.run, calls[:at])
    receipts = _before(s, n, w.now)
    _apply(w, change)
    rest = [] if then != "same" else calls[at + (change["do"] in ("call", "skip")) :]
    for c in rest:
        put(w, c)
    if then in ("careful", "naive"):
        receipts += _take_over(w, then)
    said = {k: text for k, text in s.said.items() if k < n}
    return Session(w.export(), s.agent, said, tuple(receipts))


def _checked(change: Mapping[str, Any]) -> Row:
    do = change.get("do") if isinstance(change, Mapping) else None
    if not isinstance(do, str) or do not in CHANGES:
        raise DebugError("unknown_change", "Say what to change", f"`do` is {', '.join(CHANGES)}")
    try:
        return check(change, CHANGES[do], f"a change of kind {do!r}")
    except WorldError as e:
        raise debug_error(e) from e


def _apply(w: World, c: Row) -> None:
    do = c["do"]
    if do in ("skip", "none"):
        return
    a = {k: v for k, v in c.items() if k != "do"}
    call = {"by": "agent", "op": c["op"], "args": c["args"]} if do == "call" else {
        "by": "control", "op": do, "args": a}  # fmt: skip
    before = len(w.log)
    try:
        refused = put(w, call)
    except (TypeError, LookupError, ValueError) as e:
        raise debug_error(e) from e
    if refused and len(w.log) == before:  # a refused payment is part of the run, a bad tool not
        raise debug_error(refused) from refused


def _before(s: Session, n: int, now: int) -> list[Row]:
    """The decisions that show on a step before `n`, and how those payments had ended by then. A
    decision about the payment at `n` has the same time as the cut, so times cannot tell."""
    shown = {x.verdict.receipt for x in steps(s)[: n - 1] if x.verdict} if s.receipts else set()
    return [
        r for r in s.receipts
        if (r["body"].get("decision") in shown and r["body"]["outcome"]["at"] <= now
            if "outcome" in r["body"] else digest(r["body"]) in shown)
    ]  # fmt: skip


def _take_over(w: World, who: str) -> list[Row]:
    """Let a scripted agent go on. Returns the receipts of what Scrumple told it."""
    agents: Mapping[str, Callable[[], None]] = {
        "naive": lambda: naive(w), "careful": lambda: careful(w, pay),
    }  # fmt: skip
    pay = Scrumple(mandate_of(w), rail=WorldRail(w), facts=[WorldFacts(w)], now=lambda: w.now,
                   signer=Signer.from_seed(b"the debugger, simulated"))  # fmt: skip
    with suppress(WorldError, PayError):  # it gave up. What it did until then stands
        agents[who]()
    return [r.to_dict() for r in pay.receipts]


def say(change: Mapping[str, Any], w: World) -> str:
    """The change in plain words. `w` is the world just before it."""
    c = _checked(change)
    match c["do"]:
        case "set":
            old = w.tables.get(c["table"], {}).get(c["id"], {})
            each = [f"{k} was {_short(old.get(k))}, now {_short(v)}"
                    for k, v in c["changes"].items()]  # fmt: skip
            text = f"{c['id']}: {'; '.join(each)}"
        case "answer":
            row = w.tables["approvals"].get(c["approval"], {})
            who = w.tables["people"].get(row.get("person", ""), {}).get("name", "The person")
            text = f"{who} said {'yes' if c['yes'] else 'no'} to {c['approval']}"
        case "fault":
            what = str(c["rule"].get("do"))
            text = f"{c['rule'].get('on')} was broken: {FAULTS.get(what, what)}"
        case "clear_fault":
            text = f"The fault {c['id']} was mended"
        case "call":
            args = ", ".join(f"{k} {_short(v)}" for k, v in c["args"].items())
            text = f"The agent called {c['op']} instead" + (f", with {args}" if args else "")
        case "skip":
            text = "The agent left this call out"
        case _:
            text = "Nothing was changed"
    return text if len(text) <= 300 else text[:299] + "…"


def _short(x: Any) -> str:
    if x is None:
        return "empty"
    if isinstance(x, Mapping):
        return ", ".join(f"{k} {_short(v)}" for k, v in x.items()) or "empty"
    if isinstance(x, (list, tuple)):
        return " and ".join(_short(v) for v in x) or "empty"
    return str(x)
