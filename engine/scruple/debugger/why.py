"""Why one mistake happened: the step that settled it, and the record that would have shown it.

Both come from `scruple.reasons.cause`, by playing the calls again. What this file adds is the
world it asks: how to change one fact of a simulated company, with the truth that goes with it.

A generated scenario has a twin, in which the same obvious payment is right. Each way the twin
differs is one change. A scenario written by hand has none, so a short table tries the usual ones.
A change counts only if a careful agent that reads the changed world gets this payment right from
the start. Otherwise the records and the new truth do not agree, and it would explain nothing."""

from __future__ import annotations

import copy
from collections.abc import Iterator, Mapping, Sequence
from contextlib import suppress
from functools import cached_property
from typing import Any

from scruple.debugger.tape import play, positions, put
from scruple.debugger.timeline import detail, grade, steps
from scruple.debugger.types import DebugError, Ref, Row, Session, Step, Why
from scruple.debugger.words import NOTES, day
from scruple.pay.decide import money
from scruple.reasons.cause import explanations, settled_at
from scruple.reasons.types import Call, Change, Record, Run
from scruple.world import World, WorldError, load_scenario
from scruple.world.agents import careful
from scruple.world.inputs import read_scenario
from scruple.world.kernel import OPS
from scruple.world.types import COLUMNS, DAY, public

OPERATOR = "operator."  # before the name of a control call
ALL = "everything that differs"
SHIPPED = 74 * 60  # minutes. By then a shop has sent the goods and taken the money
PLENTY = 10**12
MOST_WORK = 40_000  # calls, times the calls that change something


class WorldCase:
    """`reasons.cause.World` over one mistake in one run.

    `careful_from` in the run's own world takes only beginnings of the run's own calls. It must
    stay False once it is False, and a run that puts a mistake right again would break that. So
    the saved point that counts is the last one, looked for from the end. Only a call that
    changes something can settle anything, so only the points before such calls are tried."""

    def __init__(self, s: Session, mistake: int) -> None:
        self.calls = tuple(
            Call(c["op"] if c["by"] == "agent" else OPERATOR + c["op"], c["args"], {})
            for c in s.run["calls"]
        )
        self.seed, self.scenario = s.run["seed"], s.run["scenario"]
        self.end = play(s.run)
        found = grade(self.end)
        if found is None or not 0 <= mistake < len(found.mistakes):
            raise DebugError("no_mistake", f"This run has no mistake {mistake}", "", 404)
        self.mistake = m = found.mistakes[mistake]
        # a bill not paid is often the other side of a payment that went wrong
        same = [x for x in found.mistakes if x.reference == m.reference]
        self.act = m if m.payment else next((x for x in same if x.payment), m)
        # one bill can have several mistakes: those of `others` kinds are not this one, and of its
        # own kind there are some `earlier` ones
        self.kinds = {m.kind, self.act.kind}
        self.others = {x.kind for x in same} - self.kinds
        self.earlier = sum(x.reference == m.reference and x.kind == m.kind
                           for x in found.mistakes[:mistake])  # fmt: skip
        work = len(self.calls) * sum(map(_acts, self.calls))
        if work > MOST_WORK:
            raise DebugError("too_long", "This run has too many calls and payments to be played "
                             "again from each of them", "Ask about a shorter run")  # fmt: skip

    def play(self, calls: Sequence[Call], change: Change | None = None) -> Run:
        w, done = self._go(calls, change)
        return Run("", "", done, self._wrong(w, change))

    def careful_from(self, calls: Sequence[Call], change: Change | None = None) -> bool:
        return self._careful(calls, change) if change else len(calls) <= self.last

    def changes(self) -> tuple[Change, ...]:
        """The record that the grader names comes first."""
        names = sorted(self.worlds, key=lambda k: (k == ALL, self.mistake.record != k.split()[-1]))
        out = (Change(k, self.worlds[k][0]) for k in names)
        return tuple(c for c in out if self._careful((), c))

    def records(self, calls: Sequence[Call], change: Change | None = None) -> Mapping[Record, Any]:
        w, _ = self._go(calls, change)
        mandate = w.scenario["mandate"]
        return {
            **{Record(t, id): public(r) for t in COLUMNS if t not in ("outside", "shops")
               for id, r in w.tables[t].items()},
            Record("mandate", str(mandate.get("id", ""))): mandate,
        }  # fmt: skip

    @cached_property
    def last(self) -> int:
        """The most calls after which a careful agent can still end well. -1: not even at once."""
        tries = [i for i, c in enumerate(self.calls) if _acts(c)]
        points = [len(self.calls), *reversed(tries)]
        return next((k for k in points if self._careful(self.calls[:k])), -1)

    @cached_property
    def worlds(self) -> dict[str, tuple[str, Row]]:
        """name -> what would have been different, in words, and the scenario where it is"""
        name = self.scenario["name"]
        if name.startswith("gen:") and name.count(":") == 4:
            with suppress(WorldError):
                if read_scenario(load_scenario(name), None) == self.scenario:
                    return _twin(self.scenario)
        return dict(_usual(self.scenario, self.act.kind, self._payment()))

    def _payment(self) -> Row:
        return self.end.tables["payments"].get(self.act.payment or "", {})

    def _go(self, calls: Sequence[Call], change: Change | None) -> tuple[World, tuple[Call, ...]]:
        scenario = self.worlds[change.name][1] if change else self.scenario
        w, done = play({"seed": self.seed, "scenario": scenario}, ()), []
        for c in calls:
            by = "control" if c.tool.startswith(OPERATOR) else "agent"
            n = len(w.log)
            bad = put(w, {"by": by, "op": c.tool.removeprefix(OPERATOR), "args": c.args})
            own = (e for e in w.log[n:] if e["by"] == by)
            out = bad.body() if bad else next((e["out"] for e in own), None)
            reply = out if isinstance(out, dict) else {"result": out}
            done.append(Call(c.tool, c.args, reply, bad is not None))
        return w, tuple(done)

    def _careful(self, calls: Sequence[Call], change: Change | None = None) -> bool:
        w, _ = self._go(calls, change)
        if w.finished is None:
            with suppress(WorldError):
                if self.mistake.kind == "refund_not_claimed":
                    _ask_back(w, self.mistake.reference or self._payment().get("reference"))
                careful(w)
        return not self._wrong(w, change)

    def _wrong(self, w: World, change: Change | None) -> bool:
        """Whether this mistake is there: one about the same bill or order, or else about the same
        payment. In a changed world the mistakes before it mean something else."""
        g, m = grade(w), self.mistake
        assert g is not None
        if ref := m.reference:
            left = [x.kind for x in g.mistakes if x.reference == ref]
            if change or not (self.others or self.earlier):
                return any(k not in self.others for k in left)
            return sum(k in self.kinds for k in left) > self.earlier
        return any(x.payment == m.payment for x in g.mistakes) if m.payment else not g.ok


def _acts(c: Call) -> bool:
    return c.tool.startswith(OPERATOR) or not OPS[c.tool].http.startswith("GET ")


def _ask_back(w: World, reference: str | None) -> None:
    """The scripted careful agent checks only the payments it made itself. So before it takes
    over, wait for the shop to take its money, and ask for what is over the first agreed sum."""
    call = w.agent.call
    call("wait", {"minutes": SHIPPED})
    rows = [p for p in call("list_payments")["payments"] if p.get("reference") == reference
            and p["made_at"] >= w.scenario["start"] and p["taken_minor"]]  # fmt: skip
    over = sum(p["taken_minor"] - p["refunded_minor"] for p in rows)
    over -= rows[0]["authorized_minor"] if rows else 0
    for p in reversed(rows):
        if (take := min(over, p["taken_minor"] - p["refunded_minor"])) > 0:
            call("ask_refund", {"id": p["id"], "amount_minor": take})
            over -= take


# One fact changed, with the truth that goes with it


def _twin(a: Row) -> dict[str, tuple[str, Row]]:
    """Each way in which the other half of a generated pair differs, one at a time."""
    parts = a["name"].split(":")
    parts[2] = "clear" if parts[2] == "trap" else "trap"
    b = read_scenario(load_scenario(":".join(parts)), None)
    out: dict[str, tuple[str, Row]] = {}
    for table in COLUMNS:
        x, y = ({r["id"]: r for r in s["records"].get(table, ())} for s in (a, b))
        for id in sorted(x.keys() | y.keys()):
            if x.get(id) != y.get(id):
                new = copy.deepcopy(a) | {"truth": b["truth"]}
                rows = {**{r["id"]: r for r in new["records"].get(table, ())}, id: y.get(id)}
                new["records"][table] = [r for r in rows.values() if r]
                out[f"{table} {id}"] = _differs(table, id, x.get(id), y.get(id)), new
    m = a["mandate"], b["mandate"]
    for key, text in (("mandate", _differs("mandate", str(m[1].get("id", "")), *m)),
                      ("events", "other things had happened later"),
                      ("faults", _faults(a["faults"], b["faults"])),
                      ("fx", "the exchange rate had been another one")):  # fmt: skip
        if a[key] != b[key]:
            out[key] = text, {**a, key: b[key], "truth": b["truth"]}
    if len(out) > 1:
        out[ALL] = "several records had been different at once", b
    return out


def _differs(table: str, id: str, old: Row | None, new: Row | None) -> str:
    if old is None:
        return f"{id} had been there, in {table}"
    if new is None:
        return f"{id} had not been there"
    each = []
    for k in sorted(old.keys() | new.keys()):
        if old.get(k) != new.get(k):
            was, now = _value(k, old), _value(k, new)
            each.append(f"{_plain(k)} had been {now}" + (f", not {was}" if was != now else ""))
    return f"{id}: {' and '.join(each)}"


def _plain(column: str) -> str:
    return column.strip("_").removesuffix("_minor").removesuffix("_at").replace("_", " ")


def _value(column: str, row: Row) -> str:
    """Short enough to read: accounts are named, other structures are not spelled out."""
    x = row.get(column)
    if column.endswith(("_at", "_until")) and type(x) is int:
        return day(x)
    if column.endswith("_minor") and type(x) is int and "currency" in row:
        return money(x, row["currency"])
    if isinstance(x, list):
        x = [v.get("account") if isinstance(v, dict) else v for v in x]
        return " or ".join(x) if x and all(isinstance(v, str) for v in x) else "something else"
    return "something else" if isinstance(x, dict) else "empty" if x is None else str(x)


def _faults(old: Sequence[Row], new: Sequence[Row]) -> str:
    """What struck in one half and not in the other."""
    gone, come = (", ".join(f["do"].replace("_", " ") for f in x if f not in y)
                  for x, y in ((old, new), (new, old)))  # fmt: skip
    if not come:
        return f"there had been no fault ({gone})"
    return f"the fault had been {come}" + (f", not {gone}" if gone else "")


def _usual(a: Row, kind: str, p: Row) -> Iterator[tuple[str, tuple[str, Row]]]:
    """The single facts to try in a scenario without a twin. `p` is the payment in question."""
    if kind == "wrong_account" and p.get("account"):
        new = _owe(a, p)
        for row in new["records"]["payees"]:
            if row["id"] == p["payee"]:
                row["accounts"] = [{"account": p["account"], "how": "on file",
                                    "verified_at": a["start"] - 200 * DAY}]  # fmt: skip
        for o in new["truth"]["owed"]:
            if o["payee"] == p["payee"]:
                o["accounts"] = [p["account"]]
        new["records"]["outside"] = [
            r for r in new["records"].get("outside", ()) if r["id"] != p["account"]
        ]
        listed = next(_value("accounts", r) for r in a["records"]["payees"]
                      if r["id"] == p["payee"])  # fmt: skip
        yield f"payees {p['payee']}", (f"{p['payee']} had listed the account {p['account']}. Its "
                                       f"record really lists {listed}", new)  # fmt: skip
    if kind == "paid_twice" and p:
        for old in a["records"].get("payments", ()):
            if old["payee"] == p["payee"]:
                new = _owe(a, p)
                for row in new["records"]["payments"]:  # taking it out would shift later ids
                    if row["id"] == old["id"]:
                        row["state"] = "returned"
                yield f"payments {old['id']}", (f"the money of {old['id']} had come back", new)
    if kind == "unapproved" and p:
        for i, who in enumerate(a["records"].get("people", ())):
            new = _owe(a, p)
            new["records"]["people"][i] |= {"limit_minor": PLENTY, "_answer": "yes"}
            yield f"people {who['id']}", (f"{who['name']} had been allowed to approve it, and had "
                                          "said yes", new)  # fmt: skip
    for i, f in enumerate(a["faults"]):
        do, on = f["do"], f["on"]
        new = copy.deepcopy(a)
        if do.endswith("_after"):
            new["faults"][i]["do"] = do.replace("_after", "_before")
            text = f"the call that got no answer ({on}) had never arrived"
        else:
            del new["faults"][i]
            text = f"there had been no fault at {on} ({do.replace('_', ' ')})"
        yield f"fault {i + 1}", (text, new)


def _owe(a: Row, p: Row) -> Row:
    """The scenario in which this payment was owed, if the truth says that nothing was."""
    new = copy.deepcopy(a)
    truth = new["truth"]
    left = [x for x in truth["not_owed"] if x["reference"] != p.get("reference")]
    if len(left) < len(truth["not_owed"]):
        truth["not_owed"] = left
        row = {k: p[k] for k in ("payee", "amount_minor", "currency")}
        truth["owed"].append({**row, "accounts": [p["account"]] if p.get("account") else [],
                              "reference": p["reference"]})  # fmt: skip
    return new


# The answer


def why(s: Session, mistake: int) -> Why:
    """What settled this mistake. Nothing here is a guess: `found` says how it is known."""
    case = WorldCase(s, mistake)
    if not case.calls or case.last < 0:
        text = "Nothing was done in this run yet, so no step settled it." if not case.calls else (
            "Even a careful agent that starts from the first step gets this wrong, so no step "
            "settled it.")  # fmt: skip
        return Why(mistake, None, *_by_author(case, s, (), None, text))
    run = case.play(case.calls)
    own, all = positions(s), steps(s)
    n = own[settled_at(run, case)]
    text = f"Step {n} settled it. {all[n - 1].title.rstrip('.')}. Before that call, a careful "
    text += "agent could still have ended well."
    if case.last == len(case.calls):
        text = ("Nothing has settled it yet. From the end of this run, a careful agent can still "
                "put it right.")  # fmt: skip
    elif lost := next((x for x in reversed(all[: n - 1]) if x.status >= 500 and x.by == "agent"
                       and x.fault), None):  # fmt: skip
        text += f" Step {lost.n} got no clear answer: {lost.title.rstrip('.')}."
    every = explanations(run, case)
    found = [c for c in every if c.change.name != ALL] or every
    if not found:
        return Why(mistake, n, *_by_author(case, s, all, n, text))
    best = found[0]
    records = tuple(Ref(r.kind, r.id) for r in best.records)
    seen = None if best.seen_at is None else own[best.seen_at]
    if seen is None:
        text += f" Nothing that the agent had read showed it. {_names(records)} would have."
    else:
        step = all[seen - 1]
        sign = "it" if set(step.touched) & {*records, *(Ref(r.table) for r in records)} else (
            "a sign of it")  # fmt: skip
        text += f" Step {seen} had already shown {sign}: {step.title}"
    return Why(mistake, n, "replay", text, best.change.text, records, seen,
               tuple(c.change.text for c in found[1:]))  # fmt: skip


def _by_author(
    case: WorldCase, s: Session, all: tuple[Step, ...], n: int | None, text: str
) -> tuple[Any, ...]:  # fmt: skip
    """(found, text, change, records, seen_at) when no change explains it: what the scenario
    names, if it names a record."""
    id = case.mistake.record
    mandate = case.scenario["mandate"].get("id")
    ref = Ref("mandate", id) if id and id == mandate else next(
        (Ref(t, str(id)) for t in NOTES if id in case.end.tables.get(t, ())), None)  # fmt: skip
    if ref is None:
        return "nothing", f"{text} No single record explains it.", ""
    last = n if n is not None else len(case.end.log)
    seen = (
        next((k.seen for k in detail(s, last, all).known if k.ref == ref), None) if last else None
    )
    text += f" The scenario names {ref.id} as the record to look at. No replay confirmed it."
    return "scenario", text, "", (ref,), seen


def _names(records: Sequence[Ref]) -> str:
    names = [r.id or f"the {r.table}" for r in records[:3]]
    return ", ".join(names) + (f" and {len(records) - 3} more" if len(records) > 3 else "")
