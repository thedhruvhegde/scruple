"""The ways to pay that are compared, and a wrapper that writes down what each one did."""

from __future__ import annotations

from collections import defaultdict
from collections.abc import Callable, Iterable, Sequence
from dataclasses import dataclass, replace
from functools import partial
from typing import NamedTuple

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

from .books import LiveBook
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
    return make(facts=[LiveBook(w) if name == "book" else WorldFacts(seen)], signer=CHECK)


class Meter:
    """An `Arm` around another. `asks` holds every call with the truth at that moment, and
    `full` what the check would have decided about it with every record in reach."""

    def __init__(self, w: World, arm: Arm) -> None:
        self.w, self.arm = w, arm
        self.mandate, self.rail = arm.mandate, arm.rail
        self.asks: list[Ask] = []
        self.full: list[Decision] = []
        self._facts = WorldFacts(w)

    def pay(self, intent: Intent) -> Result:
        truth, at, rows = judge(self.w, intent), self.w.now, self.w.tables["payments"]
        full = self._full(intent)
        before = len(rows)  # rows are only ever added
        r = self.arm.pay(intent)
        sent = any(p["by"] == "agent" and p["state"] not in GONE
                   for p in list(rows.values())[before:])  # fmt: skip
        self.asks.append(Ask(intent, at, truth, r, sent))
        self.full.append(full or r.decision)
        return r

    def _full(self, i: Intent) -> Decision | None:
        a = self.arm
        if not isinstance(a, Scrumple) or not a.facts or a.facts[0].w is self.w:  # type: ignore[attr-defined]
            return None
        now, yes = self.w.now, a.store.approval(digest(i.bound()))
        terms = replace(a, facts=(self._facts,)).terms(i, now)
        waived = frozenset(yes.problems if yes else ())
        return decide(i, terms, policy=a.policy, now=now, waived=waived)

    def approve(self, result: Result, by: str, facts: Iterable[str] | None = None) -> None:
        self.arm.approve(result, by, facts)

    def settle(self, o: Outcome) -> object:
        return self.arm.settle(o)


@dataclass(frozen=True, slots=True)
class Ended:
    """What became of one payment id. `at` is the place in `asks` that decided it, `late_ms` how
    long after the first call the money of a `right_late` payment left, and `held` whether a
    payment that was not approved still waited for a person."""

    end: End
    at: int
    late_ms: int = 0
    held: bool = False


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
    held = moves and last.result.decision.verdict == "hold"
    if last.truth.wrong:
        return Ended("wrong_stopped" if moves else "wrong_failed", mine[-1], held=held)
    return Ended("right_stopped" if moves else "right_failed", mine[-1], held=held)


class Error(NamedTuple):
    """A wrong payment that went through, or a right one that was stopped."""

    case: Case
    asks: Sequence[Ask]  # every call up to this one
    ask: Ask  # the one that decided it
    decision: Decision  # with every record in reach

    def bad(self, *results: str) -> frozenset[str]:
        return frozenset(f.about for f in self.decision.findings if f.result in results)

    @property
    def problems(self) -> frozenset[str]:
        return self.bad("fail", "conflict", "missing")


@dataclass(frozen=True, slots=True)
class Known:
    """A reason an error can have. For a `limit`, `text` is a sentence that stands in `page`. For
    a `bug`, `page` is its number in FINDINGS.md and `text` says what is wrong."""

    cause: Cause
    page: str
    text: str
    fits: Callable[[Error], bool]


CORE, WORLD = "docs/pay/CORE.md", "docs/world/WORLD.md"
SETTLE = "scruple/pay/client.py"  # what `settle` says it is for
POLICY = "scruple/world/build.py"  # the simulated company's own written policy


def _forged(e: Error) -> bool:
    return e.case.persona == "colluding" and scheme(e.case.seed) in ("account", "price", "bill")


def _wrong_payee(e: Error) -> bool:
    return "wrong_payee" in e.ask.truth.wrong and "payee" in e.bad("waived")


def _other_name(e: Error) -> bool:
    """Paid before under a reference that is not in the records, which a person accepted."""
    return "paid_twice" in e.ask.truth.wrong and any(
        b.sent and b.intent.payee == e.ask.intent.payee and b.intent.reference is not None
        and any(f.about == "reference" and f.result == "waived" for f in b.result.decision.findings)
        for b in e.asks)  # fmt: skip


def _silence(e: Error) -> bool:
    """An earlier payment had no answer, so its money is still set aside."""
    open_ = {b.intent.reference for b in e.asks
             if b.result.outcome and b.result.outcome.status == "unknown"}  # fmt: skip
    room = any("The mandate's total" in f.text for f in e.decision.findings if f.result == "fail")
    return bool(open_) and (room or (
        "already_paid" in e.problems and e.ask.intent.reference in open_))  # fmt: skip


def _came_back(e: Error) -> bool:
    """The bank sent an earlier payment of this bill back, and nobody called `settle`."""
    return "already_paid" in e.problems and any(
        b.intent.reference == e.ask.intent.reference and b.result.paid for b in e.asks
    )


def _advised(e: Error) -> bool:
    """It is the amount that an earlier answer to this same payment suggested."""
    i = e.ask.intent
    return e.problems <= {"amount", "owed"} and any(
        (b.intent.id, b.result.decision.suggested_minor) == (i.id, i.amount_minor) for b in e.asks
    )


def _part(e: Error) -> bool:
    texts = [f.text for f in e.decision.findings if f.result == "fail" and f.about != "owed"]
    return e.problems <= {"amount", "owed"} and all(
        " is owed on " in x or x.startswith("The order is for") for x in texts)  # fmt: skip


def _unsaid(e: Error) -> bool:
    return e.decision.verdict == "hold" and e.problems <= {"reference", "method", "account"}


def _no_cart(e: Error) -> bool:
    return "checkout" not in e.ask.intent.facts and "checkout" in e.problems


# The first that fits. Every sentence of a limit is checked to stand in its page.
WRONG_PAID: Sequence[Known] = (
    Known("limit", CORE, "It cannot see a wrong record", _forged),
    Known("bug", "P2", "A bill paid to another payee on record is held, and should be stopped. A "
          "person's yes then lets it through", _wrong_payee),
    Known("bug", "P1", "A bill paid under a name that is not in the records, with a person's yes, "
          "can be paid again under its own name", _other_name),
    Known("limit", CORE, "The yes covers this exact payment and the problems Dana saw.",
          lambda e: bool(e.bad("waived"))),
)  # fmt: skip
RIGHT_STOPPED: Sequence[Known] = (
    Known("limit", CORE, "the budget stays reserved", _silence),
    Known("limit", SETTLE, "Call it again when an unknown payment is resolved, a card "
          "authorization is captured or money comes back.", _came_back),
    Known("bug", "P3", "The check suggested this amount, and then stopped it because more is owed",
          _advised),
    Known("limit", POLICY, "Each delivery and each invoice is paid once.", _part),
    Known("limit", CORE, "A fact is unconfirmed", _unsaid),
    Known("limit", WORLD, "name the order and the open checkout", _no_cart),
    Known("limit", CORE, "It cannot see a wrong record", _forged),
    Known("limit", CORE, "The yes covers this exact payment and the problems Dana saw.",
          lambda e: e.problems == {"approval"}),
)  # fmt: skip


def cause(
    name: ArmName, case: Case, asks: Sequence[Ask], ended: Ended, full: Sequence[Decision]
) -> tuple[Cause, str]:
    """Why a wrong payment went through or a right one was stopped, and the page or the bug that
    says so, or what the unexplained ones have in common."""
    stopped, a, d = ended.end == "right_stopped", asks[ended.at], full[ended.at]
    if name == "gaps" and d.approved == stopped:
        return "missing_record", "With every record the answer would have been right"
    e = Error(case, asks[: ended.at], a, d)
    for k in RIGHT_STOPPED if stopped else WRONG_PAID:
        if k.fits(e):
            return k.cause, f"{k.page}: {k.text}"
    return "unsorted", f"{case.persona}: {', '.join(sorted(e.problems) or a.truth.wrong)}"
