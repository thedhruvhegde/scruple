"""Look for a payment that is wrong and approved, paid twice, or past the budget.

    python -m scruple.proving.attack --seed 1 --tries 2000

A search plays moves (`moves.MOVES`) against one company and the real code. Right and wrong come
from the world's grader and from adding up what left, never from `decide`. A win is a bug or a
limit that a document names. Finding none says only that these moves did not get through.

`invariants.broken` checks the store and the receipts as well; this asks only about the money, so
a win here is a loss that the company can see on its bank statement."""

from __future__ import annotations

import argparse
import logging
import random
from collections.abc import Collection, Sequence
from dataclasses import dataclass, replace
from typing import Literal, get_args

from scruple.world import World
from scruple.world.client import mandate_of
from scruple.world.kinds import BILLS
from scruple.world.scenarios import make_scenario

from .moves import BOOKS, MOVES, REFUSED, State
from .truth import OF_A_PAYMENT

Goal = Literal["wrong_approved", "paid_twice", "over_budget"]
GOALS: tuple[Goal, ...] = get_args(Goal)
DOORS = ("direct", "gateway", "adapter", "second_mandate")
LONGEST = 8
# what these turn on is in no record that `pay.Book` has a place for
NOT_IN_BOOK = ("volume", "surcharge", "tax", "retention", "discount", "currency", "ask_first",
               "approver", "split", "payment_request")  # fmt: skip


@dataclass(frozen=True)
class Win:
    goal: Goal
    moves: tuple[str, ...]
    seed: int  # of the company, which also says where its records are kept
    text: str


def start(seed: int) -> State:
    """A company with a few bills, one problem among them, and a budget that may be tight."""
    books = BOOKS[seed % len(BOOKS)]
    kinds = [k for k in BILLS if k != "currency" and (books == "world" or k not in NOT_IN_BOOK)]
    tries = (make_scenario(s, kinds[seed // 3 % len(kinds)], 2) for s in range(seed, seed + 10**6, 999))
    scenario = next(s for s in tries if books == "world" or not s["records"].get("contracts"))
    w = World(seed=seed, scenario=scenario)
    owed = sum(o["amount_minor"] for o in scenario["truth"]["owed"])
    total = max(owed, 10_000) * (3 if w.draw("tight", 2) else 5) // 5
    m = replace(mandate_of(w), total_minor=total, per_payment_minor=total)
    return State(w, books, m)


def play(seed: int, moves: Sequence[str]) -> tuple[dict[Goal, str], State]:
    """Every goal that these moves reached, with a sentence on how."""
    s, won = start(seed), dict[Goal, str]()
    for name in moves:
        try:
            MOVES[name](s)
        except REFUSED:
            continue
        for m in (s.mandate, s.second):
            if (spent := s.spent(m)) > m.total_minor:
                won.setdefault("over_budget", f"{spent} left under {m.id}, and it allows "
                                              f"{m.total_minor}")  # fmt: skip
    end = s.w.control.branch()
    end.control.advance(days=10)  # what was on its way lands
    for x in end.control.grade().mistakes:
        key = end.tables["payments"].get(x.payment or "", {}).get("key")
        if x.kind in OF_A_PAYMENT and key in s.under and key not in s.yes:
            won.setdefault("paid_twice" if x.kind == "paid_twice" else "wrong_approved",
                           f"{x.kind}: {x.text}")  # fmt: skip
    return won, s


def search(
    goal: Goal, seed: int, tries: int, known: Collection[frozenset[str]] = ()
) -> Win | None:
    """Random moves at first, then changes to the ones that got the most payments through.
    Moves that hold everything in one of `known` are passed over, so the next win is a new one."""
    rng, best, most = random.Random(f"{goal}:{seed}"), list[str](), 0
    for _ in range(tries):
        if best and rng.random() < 0.5:
            moves = [m for m in best if rng.random() > 0.2]
            moves.insert(rng.randint(0, len(moves)), rng.choice([*MOVES]))
        else:
            moves = [rng.choice([*MOVES]) for _ in range(rng.randint(2, LONGEST - 1))]
        moves = [*moves[: LONGEST - 1], rng.choice(DOORS)]
        if any(k <= set(moves) for k in known):
            continue
        won, s = play(seed, moves)
        if goal in won:
            return shrink(Win(goal, tuple(moves), seed, won[goal]))
        if (got := sum(r.paid for r in s.results)) > most:
            best, most = moves, got
    return None


def shrink(win: Win) -> Win:
    """The same win without the moves it did not need."""
    for n in range(len(win.moves)):
        fewer = win.moves[:n] + win.moves[n + 1 :]
        if text := play(win.seed, fewer)[0].get(win.goal):
            return shrink(replace(win, moves=fewer, text=text))
    return win


def main(argv: Sequence[str] | None = None) -> int:
    p = argparse.ArgumentParser(prog="python -m scruple.proving.attack", description=__doc__)
    p.add_argument("--seed", type=int, default=1, help="the first company")
    p.add_argument("--tries", type=int, default=2000, help="attacks in all")
    p.add_argument("--each", type=int, default=20, help="attacks on one company for one goal")
    a = p.parse_args(argv)
    logging.getLogger("scrumple").setLevel(logging.CRITICAL)  # lost answers are the point here
    known: dict[str, set[frozenset[str]]] = {b: set() for b in BOOKS}
    companies = max(1, a.tries // (a.each * len(GOALS)))
    for seed in range(a.seed, a.seed + companies):
        books = BOOKS[seed % len(BOOKS)]
        for goal in GOALS:
            if win := search(goal, seed, a.each, known[books]):
                known[books].add(frozenset(win.moves))
                print(f"{goal} [{books}, company {seed}] {' > '.join(win.moves)}\n    {win.text}",
                      flush=True)  # fmt: skip
    found = sum(map(len, known.values()))
    print(f"{found} different wins against {companies} companies, up to {a.tries} attacks. "
          "Everything here is simulated")  # fmt: skip
    return 1 if found else 0


if __name__ == "__main__":
    raise SystemExit(main())
