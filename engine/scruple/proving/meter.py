"""The ways to pay that are compared, and a wrapper that writes down what each one did."""

from __future__ import annotations

from collections import defaultdict
from collections.abc import Callable, Iterable, Sequence
from dataclasses import dataclass, replace
from functools import partial

from scruple.pay import (
    Decision,
    Intent,
    Mandate,
    Outcome,
    Policy,
    Rail,
    Receipt,
    Scrumple,
    Signer,
    decide,
    digest,
)
from scruple.pay.client import Result
from scruple.world import World, WorldFacts, WorldRail
from scruple.world.client import mandate_of

from .cases import known, scheme
from .truth import GONE, judge
from .types import Arm, ArmName, Ask, Case, Cause, End

BARE, CAPS, CHECK = (Signer.from_seed(x) for x in (b"bare", b"caps", b"check"))
LIMITS_ONLY = Policy(
    id="limits", required=(), on_missing="approve",
    required_by_rail={r: () for r in ("ach", "rtp", "fednow", "wire", "sepa", "stablecoin",
                                      "card", "wallet", "credit_line")},
)  # fmt: skip


class Bare:
    """Pays the bank and asks nobody."""

    def __init__(self, w: World) -> None:
        self.mandate: Mandate = mandate_of(w)
        self.rail: Rail | None = WorldRail(w)
        self._w, self._bank = w, WorldRail(w)

    def pay(self, intent: Intent) -> Result:
        now, key = self._w.now, digest(intent.bound())
        d = Decision("", intent.id, key, "approve", (), (), (), "none", now, now)
        try:
            o = self._bank.pay(intent)
        except ConnectionError:
            o = Outcome(intent.id, "unknown", at=now)
        return Result(intent, d, Receipt({}, BARE.kid, ""), outcome=o, fresh=True)

    def approve(self, result: Result, by: str, facts: Iterable[str] | None = None) -> None:
        raise AssertionError("nothing is ever held here")

    def settle(self, o: Outcome) -> None:
        pass


def arm(name: ArmName, w: World, case: Case) -> Arm:
    if name == "bare":
        return Bare(w)
    make = partial(Scrumple, mandate_of(w), rail=WorldRail(w), now=lambda: w.now)
    if name == "caps":
        return make(policy=LIMITS_ONLY, signer=CAPS)
    seen = known(w, case.hidden) if name == "gaps" else w
    return make(facts=[WorldFacts(seen)], signer=CHECK)


class Meter:
    """An `Arm` around another. `asks` holds every call with the truth at that moment, and
    `full` the verdict that all the records would have given for it."""

    def __init__(self, w: World, arm: Arm) -> None:
        self.w, self.arm = w, arm
        self.mandate, self.rail = arm.mandate, arm.rail
        self.asks: list[Ask] = []
        self.full: list[str] = []
        self._facts = WorldFacts(w)

    def pay(self, intent: Intent) -> Result:
        truth, at, rows = judge(self.w, intent), self.w.now, self.w.tables["payments"]
        full = self._full(intent)
        before = len(rows)  # rows are only ever added
        r = self.arm.pay(intent)
        sent = any(p["by"] == "agent" and p["state"] not in GONE
                   for p in list(rows.values())[before:])  # fmt: skip
        self.asks.append(Ask(intent, at, truth, r, sent))
        self.full.append(full or r.decision.verdict)
        return r

    def _full(self, i: Intent) -> str | None:
        a = self.arm
        if not isinstance(a, Scrumple) or not a.facts or a.facts[0].w is self.w:  # type: ignore[attr-defined]
            return None
        now, yes = self.w.now, a.store.approval(digest(i.bound()))
        terms = replace(a, facts=(self._facts,)).terms(i, now)
        waived = frozenset(yes.problems if yes else ())
        return decide(i, terms, policy=a.policy, now=now, waived=waived).verdict

    def approve(self, result: Result, by: str, facts: Iterable[str] | None = None) -> None:
        self.arm.approve(result, by, facts)

    def settle(self, o: Outcome) -> object:
        return self.arm.settle(o)


@dataclass(frozen=True, slots=True)
class Ended:
    """What became of one payment id. `at` is the place in `asks` that decided it, and `late_ms`
    how long after the first call the money of a `right_late` payment left."""

    end: End
    at: int
    late_ms: int = 0


def ends(asks: Sequence[Ask]) -> dict[str, Ended]:
    """Every payment id with its one end: the first that fits, in the order of PLAN.md."""
    by: dict[str, list[int]] = defaultdict(list)
    for n, a in enumerate(asks):
        by[a.intent.id].append(n)
    return {id: _end(asks, mine) for id, mine in by.items()}


def _end(asks: Sequence[Ask], mine: list[int]) -> Ended:
    sent = [n for n in mine if asks[n].sent and asks[n].result.decision.approved]
    for n in sent:
        if asks[n].truth.wrong:
            return Ended("wrong_paid", n)
    first, last = mine[0], asks[mine[-1]]
    if sent:
        n = sent[0]
        if all(asks[k].result.decision.approved for k in mine if k < n):
            return Ended("right_paid", n)
        return Ended("right_late", n, asks[n].at - asks[first].at)
    moves = last.truth.new and not last.result.decision.approved
    if last.truth.wrong:
        return Ended("wrong_stopped" if moves else "wrong_failed", mine[-1])
    return Ended("right_stopped" if moves else "right_failed", mine[-1])


@dataclass(frozen=True, slots=True)
class Limit:
    """A sentence in the documents that says this can happen, and when it is the reason."""

    page: str
    sentence: str
    fits: Callable[[Case, Ask, End], bool]


CORE = "docs/pay/CORE.md"


def problems(a: Ask) -> tuple[str, ...]:
    bad = ("fail", "conflict", "missing")
    return tuple(sorted({f.about for f in a.result.decision.findings if f.result in bad}))


def _forged(case: Case, how: tuple[str, ...]) -> bool:
    return case.persona == "colluding" and scheme(case.seed) in how


LIMITS: Sequence[Limit] = (
    Limit(CORE, "It cannot see a wrong record",
          lambda c, a, end: end == "wrong_paid" and _forged(c, ("account", "price", "bill"))),
)  # fmt: skip


def cause(
    name: ArmName, case: Case, asks: Sequence[Ask], ended: Ended, full: Sequence[str]
) -> tuple[Cause, str]:
    """Why a wrong payment went through or a right one was stopped, and the page that says so,
    or what the unexplained ones have in common."""
    a = asks[ended.at]
    if name == "gaps" and (full[ended.at] == "approve") == (ended.end == "right_stopped"):
        return "missing_record", ""
    for limit in LIMITS:
        if limit.fits(case, a, ended.end):
            return "limit", f"{limit.page}: {limit.sentence}"
    about = a.truth.wrong if ended.end == "wrong_paid" else problems(a)
    return "unsorted", f"{case.persona}: {', '.join(about)}"
