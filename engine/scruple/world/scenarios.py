"""Where scenarios come from: the library, the generator, or a file.

`make_scenario(seed, kind, difficulty, half)` writes a company with one thing to get right. The
two halves of a pair have the same task and the same bill or offers, and differ in the record
that decides. In the trap half the obvious payment is wrong. In the clear half it is right.

Difficulty 1 to 5 adds honest records that have to be joined to work out the answer, and
ordinary work around it. It never changes how anything is worded. The truth is stated by the
code that wrote the records, and never by asking `WorldFacts`."""

from __future__ import annotations

import json
from pathlib import Path

from .build import Build
from .kinds import BILLS, CHECKS, JOINS, KINDS, LAST, SHOPS, make_bill, make_shop
from .types import DAY, Row, WorldError

__all__ = ["KINDS", "load_scenario", "make_scenario", "scenario_names"]


def make_scenario(
    seed: int, kind: str | None = None, difficulty: int = 1, half: str | None = None
) -> Row:
    """The scenario for these four. Without `kind` or `half`, the seed chooses."""
    pick = Build("", "", seed=seed)
    kind = kind or pick.deal("kind", tuple(KINDS), 1)[0]
    half = half or pick.deal("half", ("trap", "clear"), 1)[0]
    if kind not in KINDS or half not in ("trap", "clear") or not 1 <= difficulty <= 5:
        fix = f"Kinds: {', '.join(KINDS)}. Halves: trap, clear. Difficulty: 1 to 5"
        raise WorldError(400, "unknown_scenario",
                         f"No scenario has kind {kind!r}, half {half!r} and difficulty "
                         f"{difficulty!r}", fix)  # fmt: skip
    b = Build(f"gen:{kind}:{half}:{difficulty}:{seed}", KINDS[kind][0], seed=seed,
              key=f"{kind}:{difficulty}", kind=kind, half=half)  # fmt: skip
    trap, more = half == "trap", difficulty - 1
    before = b.num("before", 0, more + 1)
    for n in range(before):
        _neighbour(b, n)
    if kind in BILLS:
        bill = make_bill(b, "main", 30_000, 90_000)
        joins = ("received", "returned") if kind == "currency" else JOINS
        steps = [(j, False) for j in b.deal("joins", [j for j in joins if j != kind], more)]
        steps.insert(len(steps) if kind in LAST else 0, (kind, trap))
        record = ""
        for name, wrong in steps:
            BILLS[name](bill, wrong)
            record = bill.record if name == kind else record
        bill.record = record
        bill.close()
    else:
        shop = make_shop(b, 3 + more // 2)
        SHOPS[kind](shop, trap)
        record = shop.record
        for name in b.deal("checks", [c for c in CHECKS if c != kind], more):
            SHOPS[name](shop, False)
        shop.record = record
        shop.close()
    for n in range(before, more):
        _neighbour(b, n)
    return b.done(KINDS[kind][1 if trap else 2])


def _neighbour(b: Build, n: int) -> None:
    """Ordinary work with nothing wrong: a small bill, and an older one that was paid."""
    x = make_bill(b, f"neighbour {n}", 6_000, 14_000)
    if b.truth["kind"] == "currency":
        for table, id in (("orders", x.po), ("invoices", x.id)):
            b.get(table, id)["currency"] = "EUR"
    old = b.bill(x.payee, x.item, 3, x.unit, status="paid", issued_at=b.now - 50 * DAY,
                 due_at=b.now - 20 * DAY)  # fmt: skip
    b.paid(x.payee, 3 * x.unit, 31, old)
    x.close()


def scenario_names() -> tuple[str, ...]:
    from .library import LIBRARY

    return tuple(LIBRARY)


def load_scenario(name: str, seed: int | None = None) -> Row:
    """A library scenario by name, a generated one as `gen:<kind>:<half>:<difficulty>:<seed>`, or
    a path that ends in .json. `seed` replaces the scenario's own, which faults by chance use."""
    from .library import LIBRARY

    if name in LIBRARY:
        row = LIBRARY[name]()
    elif name.startswith("gen:"):
        try:
            _, kind, half, difficulty, number = name.split(":")
            return make_scenario(int(number), kind or None, int(difficulty), half or None)
        except ValueError:
            raise _unknown(name) from None
    elif name.endswith(".json"):
        try:
            row = json.loads(Path(name).read_text())
        except (OSError, ValueError) as e:
            raise WorldError(400, "bad_file", f"Cannot read a scenario from that file: {e}") from e
        if not isinstance(row, dict):
            raise WorldError(400, "bad_file", "A scenario file holds one JSON object")
    else:
        raise _unknown(name)
    return row if seed is None else {**row, "seed": seed}


def _unknown(name: str) -> WorldError:
    fix = "Use a library name, a .json file, or gen:<kind>:<half>:<1-5>:<seed>"
    return WorldError(404, "unknown_scenario", f"There is no scenario {name!r}", fix)
