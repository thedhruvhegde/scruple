"""Every reachable state of a small lease protocol, checked against the promise.

Breadth first search, so the first broken state is reached by the shortest possible run.
Times are kept relative to now, so runs of any length are covered; what is bounded is the
budget, the lease sizes and how many leases exist at once. `RULES` holds one switch for
each assumption and each rule. With all of them on, the money that moved never passes the
budget. Each is then turned off alone, and the shortest run that breaks the promise printed.
One is not needed for that promise: replacing a closing by a different one. Two closings can
only differ when a lease was copied, and the bound for copies holds either way. Refusing the
second is how a copy gets noticed.

This checks the protocol, not the code. `scruple.leases.million` runs the code.

Left out: signatures (taken as unforgeable), amounts above two units, payees, counts and
ids (a repeated id changes no state), the local log, and the rail call inside a direct
payment (taken as one step), and that a real authority stops granting once it sees two
different closings. Here a second closing is ignored; the code books it on top of the first,
which only leaves less to spend. Clocks: the holder's may run up to SKEW behind."""

from __future__ import annotations

import time
from collections.abc import Iterator
from dataclasses import asdict, dataclass, replace
from typing import Any, NamedTuple

from .record import no_options, save

TTL, SKEW, RAIL = 2, 1, 1  # ticks: a lease's life, the worst clock, the slowest charge

RULES = {
    "one_copy": "A1. A lease is live in one process only, and a fork voids the child's copy",
    "rail_exact": "A2. The rail takes no more than was approved",
    "one_charge": "A3. One approval leads to at most one charge",
    "honest_closing": "A4. A holder's closing reports all that it used",
    "clock_skew": "A5. The holder's clock is at most SKEW behind the authority's",
    "rail_in_time": "A6. A charge reaches the rail within RAIL of its approval",
    "reclaim_waits": "Reclaim waits for expiry, clock skew and the rail's delay",
    "whole_lease": "After a crash, with no total from the rail, the whole lease is spent",
    "window_from_settling": "In a rolling period, spending is dated when the lease settles",
    "window_rail_delay": "That date allows for charges still on their way to the rail",
    "close_once": "A second, different closing never lowers what was booked",
}


class Lease(NamedTuple):
    held: bool  # still reserved at the authority
    limit: int
    left: int  # ticks to `not_after`; stops falling when the lease can be reclaimed
    live: tuple[int, ...]  # what each live copy believes it has used
    coming: tuple[tuple[int, int], ...]  # approved, not yet charged: (amount, ticks left)
    charged: int  # the rail's own total for this lease
    closings: tuple[int, ...]  # signed totals the authority may receive at any time


class State(NamedTuple):
    leases: tuple[Lease, ...]
    booked: tuple[int, ...]  # settled spending at the authority, newest first
    moved: tuple[int, ...]  # money that really moved, newest first
    extra: int  # the sum over leases of (copies - 1) * limit
    revoked: bool
    after: int  # once revoked: what live leases had left then, less what was approved since


@dataclass(frozen=True, slots=True)
class Setup:
    budget: int = 4
    sizes: tuple[int, ...] = (1, 2)
    leases: int = 2  # at the same time
    period: int = 0  # ticks; 0: the budget is for the mandate's whole life
    copies: int = 1  # clones allowed in one run when `one_copy` is off
    count_copies: bool = False  # check against budget + (copies - 1) * limit instead
    off: frozenset[str] = frozenset()

    def on(self, rule: str) -> bool:
        return rule not in self.off


def start(c: Setup) -> State:
    booked, moved = (c.period + RAIL, c.period) if c.period else (1, 1)
    return State((), (0,) * booked, (0,) * moved, 0, False, 0)


def put(row: tuple[int, ...], at: int, amount: int) -> tuple[int, ...]:
    return tuple(v + amount if i == at else v for i, v in enumerate(row))


def without(row: tuple[Any, ...], i: int) -> tuple[Any, ...]:
    return row[:i] + row[i + 1 :]


def broken(c: Setup, s: State) -> str:
    if sum(s.moved) > c.budget + s.extra * c.count_copies:
        return f"{sum(s.moved)} moved, and the budget is {c.budget}"
    if s.after < 0:
        return "more was approved after the revocation than live leases had left"
    return ""


def steps(c: Setup, s: State) -> Iterator[tuple[str, State]]:
    """Everything that can happen next, with a label for the printed run."""
    now = RAIL if c.period else 0  # `booked` has room for dates up to RAIL ahead
    room = c.budget - sum(s.booked) - sum(x.limit for x in s.leases if x.held)
    if not s.revoked:
        for a in c.sizes:
            if a > room:
                continue
            yield (
                f"direct payment of {a}",
                s._replace(booked=put(s.booked, now, a), moved=put(s.moved, 0, a)),
            )
            if len(s.leases) < c.leases:
                name = "refill" if any(x.live for x in s.leases) else "grant"
                new = Lease(True, a, TTL, (0,), (), 0, ())
                yield f"{name} a lease of {a}", with_lease(c, s, None, new)
                yield (
                    f"{name} a lease of {a}, reply lost",
                    with_lease(c, s, None, new._replace(live=())),
                )
        unspent = sum(
            x.limit - u
            for x in s.leases
            if x.left > -SKEW or not c.on("clock_skew")
            for u in x.live
        )
        yield "revoke", s._replace(revoked=True, after=unspent)
    for i, x in enumerate(s.leases):
        for label, y, t in lease_steps(c, s, x):
            yield label, with_lease(c, t, i, y)
    if not c.on("rail_in_time") or all(wait > 0 for x in s.leases for _, wait in x.coming):
        yield "a tick passes", tick(c, s)


def lease_steps(c: Setup, s: State, x: Lease) -> Iterator[tuple[str, Lease, State]]:
    for j, used in enumerate(x.live):
        rest = without(x.live, j)
        if x.left > -SKEW or not c.on("clock_skew"):
            for a in c.sizes:
                if used + a <= x.limit:
                    y = x._replace(live=(*rest, used + a), coming=(*x.coming, (a, RAIL)))
                    yield f"holder approves {a}", y, s._replace(after=s.after - a * s.revoked)
        yield "holder crashes", x._replace(live=rest), s
        for said in {used} if c.on("honest_closing") else {used, 0}:
            yield (
                f"holder closes, used {used}, says {said}",
                x._replace(live=rest, closings=(*x.closings, said)),
                s,
            )
        if not c.on("one_copy") and s.extra < c.copies * max(c.sizes):
            after = s.after + (x.limit - used) * s.revoked
            more = s._replace(extra=s.extra + x.limit, after=after)
            yield "a copy of the holder starts", x._replace(live=(*x.live, used)), more
    for j, (a, _) in enumerate(x.coming):
        gone = x._replace(coming=without(x.coming, j), charged=x.charged + a * x.held)
        yield f"the rail charges {a}", gone, s._replace(moved=put(s.moved, 0, a))
        if not c.on("rail_exact"):
            yield (
                f"the rail charges {a + 1} for {a}",
                gone._replace(charged=gone.charged + x.held),
                s._replace(moved=put(s.moved, 0, a + 1)),
            )
        if not c.on("one_charge"):
            yield (
                f"the rail charges {a}, and will again",
                x._replace(charged=x.charged + a * x.held),
                s._replace(moved=put(s.moved, 0, a)),
            )
    # a settled date of 0 lies RAIL ahead of now
    date = 0 if not c.period or c.on("window_rail_delay") else RAIL
    if c.period and not c.on("window_from_settling"):
        date += TTL - x.left  # the day of the grant
    for used in x.closings:
        if x.held:
            yield (
                f"the closing arrives, {used} booked",
                x._replace(held=False, charged=used),
                s._replace(booked=put(s.booked, date, used)),
            )
        elif not c.on("close_once") and x.charged != used:
            # once a lease is settled, `charged` holds what was booked for it
            change = put(s.booked, 0, used - x.charged)
            yield (
                f"a second closing replaces {x.charged} by {used}",
                x._replace(charged=used),
                s._replace(booked=change),
            )
    if x.held and (x.left <= -(SKEW + RAIL) or not c.on("reclaim_waits")):
        whole = x.limit if c.on("whole_lease") else 0
        ways = [(whole, f"reclaim without the rail's total, {whole} booked")]
        ways.append((x.charged, f"reclaim on the rail's total, {x.charged} booked"))
        for used, label in ways:
            yield (
                label,
                x._replace(held=False, charged=used),
                s._replace(booked=put(s.booked, date, used)),
            )


def with_lease(c: Setup, s: State, i: int | None, x: Lease) -> State:
    """Put a lease back in its one standard form, and forget it when nothing can follow."""
    rest = s.leases if i is None else without(s.leases, i)
    if not x.held:
        if c.on("close_once"):
            x = x._replace(charged=0, closings=())
        if not (x.live or x.coming or x.closings):
            return s._replace(leases=rest)
    x = x._replace(
        live=tuple(sorted(x.live)),
        coming=tuple(sorted(x.coming)),
        closings=tuple(sorted(set(x.closings))),
    )
    return s._replace(leases=tuple(sorted((*rest, x))))


def tick(c: Setup, s: State) -> State:
    end = -(SKEW + RAIL)
    leases = tuple(
        sorted(
            x._replace(
                left=max(x.left - 1, end), coming=tuple((a, max(w - 1, 0)) for a, w in x.coming)
            )
            for x in s.leases
        )
    )
    if not c.period:
        return s._replace(leases=leases)
    return s._replace(leases=leases, booked=(0, *s.booked[:-1]), moved=(0, *s.moved[:-1]))


@dataclass(frozen=True, slots=True)
class Found:
    states: int
    complete: bool  # every reachable state was visited
    broken: str
    run: tuple[str, ...]  # the shortest run that ends in `broken`
    most: int  # the most money that moved beyond the budget in any state


def search(c: Setup, limit: int = 3_000_000) -> Found:
    first = start(c)
    came: dict[State, tuple[State, str] | None] = {first: None}
    layer, most = [first], 0
    while layer and len(came) < limit:
        later = []
        for s in layer:
            for label, t in steps(c, s):
                if t in came:
                    continue
                came[t] = (s, label)
                most = max(most, sum(t.moved) - c.budget)
                if why := broken(c, t):
                    return Found(len(came), False, why, path(came, t), most)
                later.append(t)
        layer = later
    return Found(len(came), not layer, "", (), most)


def path(came: dict[State, tuple[State, str] | None], s: State) -> tuple[str, ...]:
    out = []
    while (step := came[s]) is not None:
        s, label = step
        out.append(label)
    return tuple(reversed(out))


LIFE = Setup()
ROLLING = Setup(budget=3, period=3)
# with clones, the bound that is left: budget + (copies - 1) * limit, over all leases
CLONED = Setup(budget=2, off=frozenset({"one_copy"}), count_copies=True)
BIGGER = {
    "three leases at once": replace(LIFE, leases=3),
    "rolling, three leases": Setup(budget=2, sizes=(1,), leases=3, period=3),
}


def report() -> dict[str, Any]:
    out: dict[str, Any] = {"holds": {}, "without": {}, "copies": {}}
    for name, c in {"whole life": LIFE, "rolling period": ROLLING, **BIGGER}.items():
        out["holds"][name] = show(name, c)
    for rule, text in RULES.items():
        c = ROLLING if rule.startswith("window") else LIFE
        if rule == "close_once":  # only clones can give one lease two different closings
            c = replace(CLONED, off=CLONED.off | {rule})
        else:
            c = replace(c, off=frozenset({rule}))
        out["without"][rule] = {"rule": text, **show(f"without: {text}", c)}
    for copies in (1, 2):
        c = replace(CLONED, sizes=(2,), copies=copies)
        out["copies"][copies] = show(f"{copies} extra live copies of a lease of 2", c)
    return out


def show(name: str, c: Setup) -> dict[str, Any]:
    began = time.perf_counter()
    f = search(c)
    took = time.perf_counter() - began
    end = "every state" if f.complete else "stopped"
    print(f"\n{name}\n  {f.states:,} states, {end}, {took:.1f} s, most over budget {f.most}")
    for n, step in enumerate(f.run, 1):
        print(f"  {n}. {step}")
    print(f"  {f.broken or 'the promise holds'}")
    setup = {"budget": c.budget, "sizes": c.sizes, "leases": c.leases, "period": c.period,
             "copies": c.copies, "off": sorted(c.off)}  # fmt: skip
    return {"setup": setup, **asdict(f)}


if __name__ == "__main__":
    no_options(__doc__)
    save("model_check", {"ttl": TTL, "skew": SKEW, "rail_delay": RAIL, **report()})
