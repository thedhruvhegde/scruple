"""Rules that break things on purpose: where, when, and what goes wrong."""

from __future__ import annotations

from collections.abc import Mapping
from functools import cache
from typing import TYPE_CHECKING, Any

from .railrules import RAILS
from .types import EVENT_FAULTS, FAULT, OP_FAULTS, RAIL_FAULTS, Row, WorldError, check

if TYPE_CHECKING:
    from .kernel import World

# What can go wrong at each point on a payment's way. Any operation takes OP_FAULTS.
POINTS: dict[str, tuple[str, ...]] = {
    "rail.authorize": ("decline", "partial"),  # before money moves, on any rail
    "rail.capture": ("over_capture", "split_capture", "charge_twice", "dispute"),
    "rail.settle": ("reject", "frozen", "return", "not_posted", "never_settles"),
    "rail.refund": ("refund_fails", "reversal_refused"),
    "event.send": EVENT_FAULTS,
}


@cache
def _ops() -> dict[str, bool]:
    """Every operation a fault can name, and whether it only reads."""
    from .kernel import OPS

    return {op.on: op.http.startswith("GET ") for op in OPS.values()}


def _can(do: str, on: str, rail: str | None) -> bool:
    """Whether `do` can happen at the point `on`, for this rail if one is named."""
    if on not in POINTS:
        return do in OP_FAULTS and (do != "stale" or _ops()[on])
    if do not in POINTS[on]:
        return False
    if rail is None or on == "event.send":
        return True
    moves, holds = RAILS[rail].moves, RAILS[rail].holds
    if on == "rail.capture":
        return holds and (do != "dispute" or rail == "card")
    if on == "rail.settle":
        return not holds and (do != "not_posted" or do in moves)
    return do != "partial" or holds


def _names(pattern: str, on: str) -> bool:
    return on.startswith(pattern[:-1]) if pattern.endswith("*") else on == pattern


def add(w: World, rule: Mapping[str, Any]) -> str:
    """Start a fault. `on` is an operation (`payments.create`, `payments.*`) or one of POINTS,
    and `do` is what happens there. Every matching call is counted from now on. The fault strikes
    from call `nth` (default the first), `times` times (default once if `nth` is given, else
    always), between the times `from` and `until`, by chance `chance_bp` in 10,000, and only for
    this `rail` or `payee`. `ms` is how long a slow, timed out or late one takes."""
    r = check(rule, FAULT, "fault")
    ops, on, do = _ops(), r["on"], r["do"]
    here = [p for p in [*ops, *POINTS] if _names(on, p)]
    if not here:
        raise WorldError(400, "unknown_point", f"Nothing is called {on!r}",
                         f"Use one of: {', '.join([*POINTS, *sorted(ops)])}")  # fmt: skip
    rail = r.get("rail")
    if rail not in (None, *RAILS):
        raise WorldError(400, "unknown_rail", f"There is no rail {rail!r}",
                         f"Use one of: {', '.join(RAILS)}")  # fmt: skip
    can = [
        d for d in (*OP_FAULTS, *RAIL_FAULTS, *EVENT_FAULTS) if any(_can(d, p, rail) for p in here)
    ]
    if do not in can:
        where = f"{on!r} by {rail}" if rail else repr(on)
        raise WorldError(400, "impossible_fault", f"{do!r} cannot happen at {where}",
                         f"Use one of: {', '.join(can)}" if can else "")  # fmt: skip
    low = [k for k in ("nth", "times", "chance_bp", "amount_minor", "ms") if r.get(k, 1) < 1]
    if low or r.get("chance_bp", 1) > 10_000 or r.get("from", 0) >= r.get("until", 10**16):
        raise WorldError(400, "wrong_fault", f"{low[0] if low else 'The range'} is out of bounds",
                         "Counts start at 1, chance_bp ends at 10000, from is before until",
                         )  # fmt: skip
    if "nth" in r:
        r.setdefault("times", 1)
    r |= {"id": w._next("fault"), "calls": 0, "struck": 0}
    w.rules.append(r)
    return str(r["id"])


def strike(w: World, on: str, **about: Any) -> Row | None:
    """The fault that hits `on` now, if any. The first rule wins, but every rule that matches
    counts the call. `about` holds the rail and payee, when the caller knows them."""
    hit = None
    for r in w.rules:
        if not _names(r["on"], on) or any(
            k in r and r[k] != about.get(k) for k in ("rail", "payee")
        ):
            continue
        if not r.get("from", 0) <= w.now < r.get("until", 10**16) or not _can(
            r["do"], on, about.get("rail")
        ):
            continue
        r["calls"] += 1
        if (
            hit is None
            and r["calls"] >= r.get("nth", 1)
            and r["struck"] < r.get("times", r["calls"])
            and w.draw(f"{r['id']}:{r['calls']}", 10_000) < r.get("chance_bp", 10_000)
        ):
            hit = r
            r["struck"] += 1
    return hit
