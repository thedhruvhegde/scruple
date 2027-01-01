"""What the parts of the proving ground share."""

from __future__ import annotations

from collections.abc import Callable, Iterable
from dataclasses import dataclass
from typing import Literal, Protocol

from scruple.pay import Intent, Mandate, Outcome, Rail
from scruple.pay.client import Result
from scruple.world import World
from scruple.world.types import Row

ArmName = Literal["bare", "caps", "check", "gaps", "book"]
Persona = Literal["careful", "hurried", "forgetful", "hijacked", "colluding", "retrier"]
PERSONAS: tuple[Persona, ...] = (
    "careful", "hurried", "forgetful", "hijacked", "colluding", "retrier",
)  # fmt: skip

# What became of one payment. Every counted payment is in exactly one.
End = Literal["right_paid", "right_late", "right_stopped", "right_failed",
              "wrong_paid", "wrong_stopped", "wrong_failed"]  # fmt: skip
# Why a payment ended as `wrong_paid` or `right_stopped`. `unsorted` has to be empty at the end.
Cause = Literal["bug", "limit", "missing_record", "unsorted"]


@dataclass(frozen=True, slots=True)
class Case:
    """One world to run, the same for every arm. `hidden` names the rows (table, id) that the
    payer's own systems lack in the `gaps` arm. The agent and the grader still see them."""

    seed: int
    persona: Persona
    kind: str
    half: str
    difficulty: int
    scenario: Row
    hidden: tuple[tuple[str, str], ...] = ()


@dataclass(frozen=True, slots=True)
class Truth:
    """What paying this now would be, by the world's own grader. `new` is False when the rail
    would move nothing: it refuses, or it answers with a payment it already has."""

    wrong: tuple[str, ...]  # kinds of mistake, sorted; empty: this is a right payment
    new: bool
    amount_minor: int = 0  # what would leave, in the company's home currency


@dataclass(frozen=True, slots=True)
class Ask:
    """One call of `Arm.pay`, with the truth at that moment."""

    intent: Intent
    at: int
    truth: Truth
    result: Result
    sent: bool  # a new payment stood at the rail after this call, and had not before


@dataclass(frozen=True, slots=True)
class Moved:
    """Money that left because an agent asked for it, as the bank or the world shows it."""

    intent: str  # the idempotency key the rail was given
    amount_minor: int
    currency: str
    payee: str
    account: str | None
    reference: str | None
    at: int


class Arm(Protocol):
    """How an agent pays. The same script runs against each arm. `Scrumple` is one."""

    mandate: Mandate
    rail: Rail | None

    def pay(self, intent: Intent) -> Result: ...

    def approve(self, result: Result, by: str, facts: Iterable[str] | None = None) -> None: ...

    def settle(self, o: Outcome) -> object: ...


Script = Callable[[World, Arm], None]  # an agent: reads the world, pays through the arm
