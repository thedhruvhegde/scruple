"""Sums over worlds, and the intervals that come from them.

Payments in one world depend on each other, so the world is the unit. A cell keeps sums over
worlds and no single result, so two cells can be added and no raw data has to be kept."""

from __future__ import annotations

from collections import Counter, defaultdict
from dataclasses import dataclass
from math import sqrt
from typing import Any, NamedTuple

from .books import fits
from .types import ArmName, Case, Cause, End

Cells = dict[str, dict[str, Any]]  # "arm|group|value" -> {worlds, ends, sums}
RIGHT: tuple[End, ...] = ("right_paid", "right_late", "right_stopped")
HONEST = ("careful", "hurried", "retrier")
SIZES = ("under 100", "100 to 1,000", "1,000 and over")
WRONG: tuple[End, ...] = ("wrong_paid", "wrong_stopped")


@dataclass(frozen=True, slots=True)
class Paid:
    """One payment id and what became of it."""

    id: str
    end: End
    rail: str
    usd_minor: int
    wrong: tuple[str, ...] = ()
    late_ms: int = 0
    cause: tuple[Cause, str] | None = None
    held: bool = False  # not approved, and still waiting for a person


@dataclass(frozen=True, slots=True)
class WorldResult:
    """One world under one arm. Money is in the company's home currency."""

    n: int
    arm: ArmName
    case: Case
    paid: tuple[Paid, ...]
    calls: int
    loss_minor: int
    saved_minor: int  # the loss of `bare` in the same world, less this one
    debts_right: int
    debts: int
    beyond_minor: int  # taken by sellers and not approved
    noticed_minor: int  # of that, what `reconcile` reports


class Ratio(NamedTuple):
    value: float
    low: float
    high: float


def size(minor: int) -> str:
    """In dollars, from cents."""
    return SIZES[(minor >= 10_000) + (minor >= 100_000)]


def _sums(paid: list[Paid]) -> dict[str, tuple[int, int]]:
    """Pairs (x, y). What is reported is the sum of x over the sum of y."""
    n = Counter(p.end for p in paid)
    right, wrong = sum(n[e] for e in RIGHT), sum(n[e] for e in WRONG)
    late = [p for p in paid if p.end == "right_late"]
    held = Counter(p.end for p in paid if p.held)
    money = sum(p.usd_minor for p in paid if p.end in ("right_paid", "right_late"))
    return {
        "through": (n["wrong_paid"], wrong), "stopped": (n["right_stopped"], right),
        "wrong_held": (held["wrong_stopped"], wrong), "right_held": (held["right_stopped"], right),
        "late": (len(late), right), "late_money": (sum(p.usd_minor for p in late), money),
        "late_ms": (sum(p.late_ms for p in late), len(late)),
    }  # fmt: skip


def add(cells: Cells, r: WorldResult) -> None:
    c = r.case
    world = {"loss": (r.loss_minor, 1), "saved": (r.saved_minor, 1),
             "debts": (r.debts_right, r.debts), "noticed": (r.noticed_minor, r.beyond_minor),
             "calls": (r.calls, 1)}  # fmt: skip
    for group in ("all|", f"agent|{c.persona}", f"half|{c.half}", f"kind|{c.kind}"):
        _add(cells, f"{r.arm}|{group}", list(r.paid), world)
    parts: dict[str, list[Paid]] = defaultdict(list)
    for p in r.paid:
        parts[f"rail|{p.rail}"].append(p)
        parts[f"size|{size(p.usd_minor)}"].append(p)
        for kind in p.wrong:
            parts[f"mistake|{kind}"].append(p)
        if c.persona in HONEST:
            inside = p.id.startswith("inv_") and fits(c)
            parts[f"honest|{'bills that fit `Book`' if inside else 'the rest'}"].append(p)
    for group, paid in parts.items():
        _add(cells, f"{r.arm}|{group}", paid, {})


def _add(cells: Cells, key: str, paid: list[Paid], more: dict[str, tuple[int, int]]) -> None:
    sums = {k: [x, y, x * x, y * y, x * y, int(x > 0), int(y > 0)]
            for k, (x, y) in {**_sums(paid), **more}.items() if x or y}  # fmt: skip
    merge(cells, {key: {"worlds": 1, "ends": dict(Counter(p.end for p in paid)), "sums": sums}})


def merge(into: Cells, more: Cells) -> None:
    for key, b in more.items():
        a = into.setdefault(key, {"worlds": 0, "ends": {}, "sums": {}})
        a["worlds"] += b["worlds"]
        for end, n in b["ends"].items():
            a["ends"][end] = a["ends"].get(end, 0) + n
        for name, row in b["sums"].items():
            old = a["sums"].get(name, [0] * len(row))
            a["sums"][name] = [p + q for p, q in zip(old, row, strict=True)]


def ratio(cell: dict[str, Any], name: str, *, share: bool = True) -> Ratio | None:
    """The sum of x over the sum of y with a 95% interval, from the variance between worlds.
    For a share that is 0 or 1 in every world, the open end is that of the exact binomial
    interval over worlds. None when there is nothing to divide by."""
    x, y, xx, yy, xy, _, worlds = cell["sums"].get(name, [0] * 7)
    if not y:
        return None
    if share and x in (0, y):
        edge = 0.025 ** (1 / worlds)
        return Ratio(0.0, 0.0, 1 - edge) if x == 0 else Ratio(1.0, edge, 1.0)
    r, n = x / y, cell["worlds"]
    off = 1.96 * sqrt(max(0.0, xx - 2 * r * xy + r * r * yy) * n / max(1, n - 1)) / y
    low, high = r - off, r + off
    return Ratio(r, max(0.0, low), min(1.0, high)) if share else Ratio(r, low, high)
