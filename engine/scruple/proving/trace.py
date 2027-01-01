"""A run as plain data: what one payer does, what the bank gets wrong, and what was seen.

`trace_from(pick)` makes one from any source of choices: `random.Random(n).randrange` for bulk,
Hypothesis (`traces()`) when a failure has to be made small."""

from __future__ import annotations

from collections.abc import Callable, Mapping
from dataclasses import dataclass, field, replace
from typing import Any, Literal, Protocol, get_args

from hypothesis import strategies as st

from scruple.pay import (
    Account,
    Book,
    Intent,
    Invoice,
    Mandate,
    Outcome,
    Payee,
    PayError,
    Receipt,
    Store,
)
from scruple.pay.client import Result
from scruple.world.types import DAY, HOUR, MINUTE, START, Row

from .bank import Bank, Crash, Fault
from .types import Moved

Pick = Callable[[int], int]  # a whole number from 0 up to, not including, the argument
Do = Literal["pay", "approve", "settle", "void", "refund", "advance", "restart"]
MANDATE = Mandate("m1", "birch", "agent", "USD", 60_000, 100_000, START - DAY, START + 60 * DAY)
BILL = Intent("a", "agent", "m1", 10_000, "USD", "oak", "US1000200", "ach", reference="INV-1")
BOOK = Book(
    payees=[
        Payee("oak", "Oak Furniture", (Account("US1000200", START - 90 * DAY, "bank"),)),
        Payee("zinc", "Zinc Hosting", (Account("GB3000400", START - 90 * DAY, "bank"),)),
    ],
    invoices=[
        Invoice("INV-1", "oak", "USD", 10_000),
        Invoice("INV-2", "oak", "USD", 60_000),
        Invoice("INV-3", "zinc", "USD", 45_000),
    ],
    now=lambda: START,  # nothing in it depends on the time
)
JOBS: tuple[Row, ...] = (
    {},
    {"amount_minor": 60_000, "reference": "INV-2"},
    {"amount_minor": 30_000, "reference": "INV-2"},
    {"amount_minor": 20_000, "reference": "inv 2"},
    {"amount_minor": 45_000, "reference": "INV-3", "payee": "zinc", "account": "GB3000400"},
)
TWISTS: tuple[Row, ...] = (
    {"amount_minor": 1}, {"amount_minor": 0}, {"amount_minor": 99_999}, {"payee": "ivy"},
    {"account": "GB9990001"}, {"account": None}, {"account": None, "rail": "card"},
    {"reference": None}, {"reference": "INV-9"}, {"currency": "EUR"}, {"mandate": "m2"},
    {"purpose": "again"}, {"made_at": 5}, {"scale": 2}, {"scale": 3},
)  # fmt: skip
RULES: tuple[Row, ...] = (
    {}, {"ask_over_minor": 25_000}, {"period_ms": DAY}, {"period_ms": HOUR, "max_payments": 2},
    {"total_minor": 60_000}, {"valid_until": START + HOUR},
)  # fmt: skip


@dataclass(frozen=True)
class Step:
    """`pay` uses `BILL` with `changes`. `approve` is a person saying yes to the last held
    answer for `id`. `settle` passes on what the bank truly says, if it knows the payment."""

    do: Do
    id: str = ""
    changes: Mapping[str, Any] = field(default_factory=dict)
    ms: int = 0


@dataclass(frozen=True)
class Trace:
    steps: tuple[Step, ...]
    faults: Mapping[int, Fault] = field(default_factory=dict)  # by call number, see `Bank`
    mandate: Mandate = MANDATE


@dataclass(frozen=True)
class Seen:
    answers: tuple[Row, ...]
    moved: tuple[Moved, ...]
    receipts: tuple[Receipt, ...]
    left_minor: int  # what the store says the mandate has room for, at the end


class Client(Protocol):
    """`Scrumple`, or a remote client that lets us look into the service's store."""

    @property
    def store(self) -> Store: ...

    def pay(self, intent: Intent) -> Result: ...

    def approve(self, result: Result, by: str) -> None: ...

    def settle(self, o: Outcome) -> Receipt: ...

    def void(self, intent_id: str) -> Receipt: ...

    def refund(self, intent_id: str) -> Outcome: ...


# Called at the start and after every restart or crash. What must survive one, it keeps.
Make = Callable[[Mandate, Bank, Callable[[], int]], Client]


def trace_from(pick: Pick, without: tuple[Do, ...] = ()) -> Trace:
    jobs: dict[str, Row] = {}
    often: list[Do] = ["pay"] * 9 + ["approve", "approve", "settle", "void", "refund", "advance",
                                     "advance", "restart"]  # fmt: skip
    often = [do for do in often if do not in without]
    steps = []
    for _ in range(2 + pick(9)):
        do = often[pick(len(often))]
        if do == "advance":
            steps.append(Step(do, ms=(MINUTE, 11 * MINUTE, HOUR, DAY, 2 * DAY)[pick(5)]))
            continue
        id = "abcd"[pick(4)]
        changes = {}
        if do == "pay":
            changes = jobs.setdefault(id, JOBS[pick(len(JOBS))])
            if not pick(8):
                changes = {**changes, **TWISTS[pick(len(TWISTS))]}
        steps.append(Step(do, "" if do == "restart" else id, changes))
    faults = {pick(24): get_args(Fault)[pick(len(get_args(Fault)))] for _ in range(pick(5))}
    return Trace(tuple(steps), faults, replace(MANDATE, **RULES[pick(len(RULES))]))


@st.composite
def traces(draw: st.DrawFn, without: tuple[Do, ...] = ()) -> Trace:
    return trace_from(lambda n: draw(st.integers(0, n - 1)), without)


def room(store: Store, mandate: Mandate, now: int) -> int:
    """What the mandate has left, as the store tells it to the next payment."""
    left = store.terms(mandate, replace(BILL, id="next", reference=None), now)[0].value
    assert isinstance(left, int)
    return left


def play(trace: Trace, make: Make) -> Seen:
    """Run the steps against a fresh bank. After a crash the process starts again, and the
    payer goes on with the next step. At the end every payment is asked for once more with the
    bank in good health, as a payer would who does not know what became of it."""
    at = [START]

    def now() -> int:
        return at[0]

    bank = Bank(now, trace.faults)
    client = make(trace.mandate, bank, now)
    held: dict[str, Result] = {}
    answers: list[Row] = []
    last = {s.id: s for s in trace.steps if s.do == "pay"}
    for n, step in enumerate((*trace.steps, *last.values())):
        if n == len(trace.steps):
            bank.faults = {}
        if step.do == "advance":
            at[0] += step.ms
            continue
        try:
            if step.do != "restart":
                answers.append(_do(client, bank, step, held))
                continue
        except PayError as e:
            answers.append({"refused": e.code})
            continue
        except Crash:
            answers.append({"crash": step.do})
        client = make(trace.mandate, bank, now)
    return Seen(tuple(answers), tuple(bank.moved), client.store.receipts(),
                room(client.store, trace.mandate, now()))  # fmt: skip


def _do(client: Client, bank: Bank, step: Step, held: dict[str, Result]) -> Row:
    if step.do == "pay":
        r = client.pay(replace(BILL, id=step.id, **step.changes))
        held.pop(step.id, None)
        if r.decision.verdict == "hold":
            held[step.id] = r
        return {
            "verdict": r.decision.verdict,
            "found": [(f.about, f.result) for f in r.decision.findings if f.result != "ok"],
            "outcome": r.outcome and (r.outcome.status, r.outcome.amount_minor),
            "fresh": r.fresh,
            "differences": [d.kind for d in r.differences],
        }
    if step.do == "approve":
        if (r := held.get(step.id)) is None:
            return {"nothing": "held"}
        client.approve(r, "dana")
        return {"approved": step.id}
    if step.do == "settle":
        if (word := bank.word(step.id)) is None:
            return {"nothing": "known"}
        return {"settled": client.settle(word).body["outcome"]["status"]}
    if step.do == "void":
        return {"settled": client.void(step.id).body["outcome"]["status"]}
    return {"refund": client.refund(step.id).status}
