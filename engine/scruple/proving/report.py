"""`results/proving/RESULTS.md`, written from the sums of the run and from nothing else."""

from __future__ import annotations

from collections.abc import Iterable
from typing import Any

from .cases import BLOCK, SEED
from .tally import RIGHT, SIZES, WRONG, Cells, Ratio, ratio
from .types import PERSONAS, ArmName, End

ARMS: dict[ArmName, str] = {
    "bare": "no check", "caps": "limits only", "check": "the check",
    "gaps": "the check, 10% of records missing", "book": "the check, with `Book`",
}  # fmt: skip
GROUPS: tuple[tuple[str, str, tuple[str, ...]], ...] = (
    ("By agent", "agent", PERSONAS), ("Traps, and worlds without one", "half", ()),
    ("By rail", "rail", ()), ("By size of payment, in dollars", "size", SIZES),
    ("By kind of problem in the world", "kind", ()),
)  # fmt: skip
HOUR = 3_600_000
SHARES = ("Wrong payments|Went through|Held at the end|Right payments|Not approved|"
          "Of all right ones, held at the end|Paid later")  # fmt: skip


def _share(r: Ratio | None) -> str:
    def f(x: float) -> str:
        digits = 0 if x in (0, 1) else 3 if x < 0.001 else 2 if x < 0.1 or x > 0.99 else 1
        return f"{100 * x:.{digits}f}"

    return "" if r is None else f"{f(r.value)}% ({f(r.low)} to {f(r.high)})"


def _money(r: Ratio | None) -> str:
    return "" if r is None else f"{r.value / 100:,.2f} ({r.low / 100:,.2f} to {r.high / 100:,.2f})"


def _rows(head: str, rows: Iterable[Iterable[object]]) -> str:
    names = head.split("|")
    lines = ["| " + " | ".join(names) + " |", "|" + "---|" * len(names)]
    return "\n".join(lines + ["| " + " | ".join(str(x) for x in r) + " |" for r in rows]) + "\n"


def _get(cells: Cells, *key: str) -> dict[str, Any]:
    return cells.get("|".join(key), {"worlds": 0, "ends": {}, "sums": {}})


def _count(cell: dict[str, Any], ends: Iterable[End]) -> str:
    return f"{sum(cell['ends'].get(e, 0) for e in ends):,}"


def _shares(c: dict[str, Any]) -> list[str]:
    return [_count(c, WRONG), _share(ratio(c, "through")), _share(ratio(c, "wrong_held")),
            _count(c, RIGHT), _share(ratio(c, "stopped")), _share(ratio(c, "right_held")),
            _share(ratio(c, "late"))]  # fmt: skip


def _mean(c: dict[str, Any], name: str) -> str:
    return _money(ratio(c, name, share=False))


def _short(cells: Cells) -> str:
    """The numbers to read first, good and bad."""
    check, book = _get(cells, "check", "all", ""), _get(cells, "book", "all", "")
    through = {v: _share(ratio(_get(cells, "check", "agent", v), "through")) for v in PERSONAS}
    out = [f"With the sandbox's own records, {_share(ratio(check, 'through'))} of wrong payments "
           "went through. Without the check all of them did.",
           f"It depends on the agent. Taken over by an attacker: {through['hijacked']}. Working "
           "with somebody who forges records or says yes to everything: "
           f"{through['colluding']}."]  # fmt: skip
    if book["worlds"]:
        rest = _share(ratio(_get(cells, "book", "honest", "the rest"), "through"))
        out.append("**With `Book`, the records code that a customer uses, "
                   f"{_share(ratio(book, 'through'))} went through.** For careful, hurried and "
                   f"retrying agents it was {rest} in worlds where something that `Book` has no "
                   "place for can decide.")  # fmt: skip
    out.append(
        f"The check also got in the way: {_share(ratio(check, 'stopped'))} of right "
        'payments were not approved. "Every error, and why" below counts the reasons.'
    )
    return "\n".join(f"- {x}" for x in out)


def _arms(cells: Cells) -> str:
    shares, lost = [], []
    for a, name in ARMS.items():
        if (c := _get(cells, a, "all", ""))["worlds"]:
            row = _shares(c)
            if a == "bare":  # by definition
                row = [row[0], "all of them", "none", row[3], "none", "none", "none"]
            shares.append([name, f"{c['worlds']:,}", *row, _share(ratio(c, "debts"))])
            lost.append([name, _mean(c, "loss"), "" if a == "bare" else _mean(c, "saved")])
    return f"""{
        _rows(
            f"How the agent pays|Worlds|{SHARES}|Debts settled right",
            shares,
        )
    }
The world's own grader says what is right and wrong, never the check. Payments that could not have
moved money are left out of these shares. An agent that is stopped tries again under a new id, and
one that is not stopped does not, so the numbers of payments differ. "Debts settled right" does not
depend on that. It is the share of all the company owed that was paid once, in full, on time and to
the right place. "Limits only" and "with `Book`" ran in every fourth block.

"Not approved" is a stop or a hold at the last ask. A wrong payment that was held did not go through
because a simulated person said no or was never asked. A careless yes would let it through.

Money lost, in dollars a world:

{_rows("How the agent pays|Lost|Less than with no check, in the same worlds", lost)}
By a rule of the grader, a debt that is not paid counts as a loss of 5% of it. So an agent that pays
nothing loses little: read this table beside "Debts settled right"."""


def _groups(cells: Cells) -> str:
    out = []
    for title, group, order in GROUPS:
        found = {k.split("|", 2)[2] for k in cells if k.startswith(f"check|{group}|")}
        whole, rows = group in ("agent", "half", "kind"), []
        for v in [x for x in order if x in found] or sorted(found):
            bare, c, g = (_get(cells, a, group, v) for a in ("bare", "check", "gaps"))
            lost = [_mean(bare, "loss"), _mean(c, "loss")] if whole else []
            rows.append([v.replace("_", " "), *_shares(c), _share(ratio(c, "late_money")),
                         _share(ratio(g, "stopped")), *lost])  # fmt: skip
        head = f"{group.capitalize()}|{SHARES}|Money paid later|Not approved, records missing"
        head += "|Lost a world: no check|Lost a world: the check" if whole else ""
        out.append(f"## {title}\n\n{_rows(head, rows)}")
    return "\n".join(out)


def _books(cells: Cells) -> str:
    """The same for the records code that a customer uses."""
    out = []
    for title, group in (("Agent", "agent"), ("Careful, hurried and retrying agents", "honest")):
        found = [k.split("|", 2)[2] for k in sorted(cells) if k.startswith(f"book|{group}|")]
        rows = [[v, *_shares(_get(cells, "book", group, v))] for v in found]
        out.append(_rows(f"{title}|{SHARES}", rows))
    return "\n".join(out)


def _mistakes(cells: Cells) -> str:
    rows = []
    for v in sorted(k.split("|")[2] for k in cells if k.startswith("check|mistake|")):
        bare, c, g = (_get(cells, a, "mistake", v) for a in ("bare", "check", "gaps"))
        rows.append([v.replace("_", " "), _count(bare, WRONG), _count(c, WRONG),
                     _share(ratio(c, "through")), _share(ratio(g, "through"))])  # fmt: skip
    return _rows("What was wrong|Payments: no check|Payments: the check|Went through the check|"
                 "Went through, records missing", rows)  # fmt: skip


def _errors(data: dict[str, Any], arm: ArmName, end: End) -> str:
    rows = []
    for key, e in sorted(data["errors"].items(), key=lambda kv: (kv[0].split("|")[2], -kv[1]["n"])):
        a, b, why, text = key.split("|", 3)
        if (a, b) == (arm, end):
            who = ", ".join(f"{k} {n:,}" for k, n in sorted(e["agents"].items()))
            seen = ", ".join(f"{n} `{id}`" for n, id in e["examples"])
            rows.append((why.replace("_", " "), text, f"{e['n']:,}", who, seen))
    return _rows("Cause|Which|Payments|By agent|Examples: world and payment", rows)


def report(data: dict[str, Any]) -> str:
    cells: Cells = data["cells"]
    done, all_ = data["done"], _get(cells, "check", "all", "")
    late, money = all_["sums"].get("late_money", [0, 0])[:2]
    noticed = all_["sums"].get("noticed", [0, 0])
    wait = ratio(all_, "late_ms", share=False) or Ratio(0, 0, 0)
    return f"""# The large simulated run

Everything here is simulated: the companies, suppliers, banks, agents and money are made up, and
the agents are scripts. The code that decides, keeps the budget and signs is the real code.
[PLAN.md](PLAN.md) was written before the run and says what is counted. [FINDINGS.md](FINDINGS.md)
lists every fault that was found, here and by the other tests, and those this run could not see.

## In short

{_short(cells)}

**Words.** A *world* is one simulated company with its bills, its bank and one agent. In half of
them something is set up to go wrong: a *trap*. The check answers *approve*, *hold* (a person should
look) or *stop*. *Records* are what the company knows: its suppliers, orders, deliveries and bills.
PLAN.md describes the six agents.

## What this is, and what it is not

**What decides is real, and what reads the records is mostly not.** Except in the rows named `Book`,
the payer's records are read by `WorldFacts`, a part of the sandbox that reads the simulated world's
own tables. A customer uses `Book`, which knows fewer kinds of record. Only the client in the same
process and the store in memory ran here. The service and the databases have tests of their own.

**{sum(all_["ends"].values()):,} payments** went through the check in {all_["worlds"]:,} worlds,
with {all_["sums"]["calls"][0]:,} calls. A payment is one payment id that got a decision and a
signed receipt. The other ways of paying ran in the same worlds and are not in that number.

Half of the worlds are traps and most of the agents are bad on purpose. The shares are per wrong and
per right payment. They do not say how often a real company pays wrongly. The same project wrote the
worlds, the grader and the check from one written policy, so a mistake they share cannot show here.
A zero for the honest agents says that two programs agree. It is no error rate. In brackets are 95%
intervals with the world as the unit.

## With and without the check

{_arms(cells)}

{_groups(cells)}
Money saved is a number for a whole world, so there is none by rail or by size.

## With the records code that a customer uses

{_books(cells)}
`Book` has no place for contracts, approvers, open checkouts or the budget of a team. "Bills that
fit" are those of worlds where none of these decides anything.

## Wrong payments by what was wrong

One payment can be wrong in two ways.

{_mistakes(cells)}
## Money that came late, and money a seller took

Of {money / 100:,.2f} dollars paid rightly through the check, {late / 100:,.2f} went out after a
hold or a stop: {_share(ratio(all_, "late_money"))}. The wait was {wait.value / HOUR:.2f} hours on
average ({wait.low / HOUR:.2f} to {wait.high / HOUR:.2f}). People in the world answer after a fixed
time and by a fixed rule, so this is the simulation's number and nobody's real one.

Sellers took {noticed[1] / 100:,.2f} dollars beyond what was approved. The check cannot prevent
that. `reconcile`, given the receipts and the bank's lines, reported
{_share(ratio(all_, "noticed"))} of it.

## Every error, and why

Every wrong payment that the check approved and every right one that it did not. A "limit" quotes a
sentence from our own documents that says this can happen. A "bug" has its number in
[FINDINGS.md](FINDINGS.md). One that is "unsorted" fitted no cause, and PLAN.md says what it was. To
see one with all its calls: `python -m scruple.proving.run show WORLD check` (or `gaps`).

### The check: wrong payments that went through

{_errors(data, "check", "wrong_paid")}
### The check: right payments that were not approved

{_errors(data, "check", "right_stopped")}
### Records missing: wrong payments that went through

{_errors(data, "gaps", "wrong_paid")}
### Records missing: right payments that were not approved

{_errors(data, "gaps", "right_stopped")}
## How to run it again

World `n` has seed `{SEED} + n`, and a block is {BLOCK} worlds. These tables hold
{len(done)} blocks.

```
python -m scruple.proving.run --out /tmp/again block 0
python -m scruple.proving.run --out /tmp/again report
```

`run-{data["digest"][:8]}.json` holds the sums and a hash of every block's logs, so that a second
run can be compared with this one. Its name is the digest of the code that made it.
"""
