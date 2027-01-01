"""The shared types of the payment network. Everything else is written against this file.

Plain frozen dataclasses, standard library only, so the same code runs in the SDK, the
server, the sandbox and the tests. Money is integer minor units. Times are integer
milliseconds since 1970, and always passed in: nothing in `scruple.pay` reads a clock
while deciding.

An `Intent` is what the agent wants to pay. A `Term` is one statement about what the payment
should be, with the source that made it. `decide.decide` compares the two.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass, field, replace
from typing import Any, Literal, Protocol, runtime_checkable

Source = Literal[
    "principal",  # the person or company whose money it is
    "policy",  # their standing rules, as written down
    "record",  # a verified record: vendor master, order, goods received, contract
    "bank",  # what a bank, card network or ledger says happened
    "payee",  # the shop or supplier: pages, invoices, quotes
    "message",  # an email, chat or web page of unknown standing
    "agent",  # the agent's own statement
]
Relation = Literal["is", "is_not", "in", "not_in", "at_most", "at_least", "deny"]
Value = int | str | bool | tuple[str, ...]
Verdict = Literal["approve", "hold", "stop"]
Result = Literal["ok", "fail", "conflict", "missing", "ignored", "waived"]
Mode = Literal["watch", "enforce"]
Status = Literal["pending", "authorized", "succeeded", "failed", "unknown", "refunded"]


@dataclass(frozen=True, slots=True)
class Line:
    """One thing being paid for."""

    item: str
    quantity: int = 1
    unit_minor: int | None = None
    text: str = ""


@dataclass(frozen=True, slots=True)
class Intent:
    """One payment an agent wants to make. `id` names the attempt's job, not the attempt:
    a retry of the same payment keeps its id, and the id is its idempotency key."""

    id: str
    agent: str
    mandate: str
    amount_minor: int
    currency: str
    payee: str
    account: str | None = None  # where the money goes, as the rail will use it
    rail: str = "card"  # card, ach, rtp, fednow, wire, sepa, stablecoin, wallet, credit_line
    method: str | None = None  # which card, bank account or line of credit pays
    purpose: str = ""
    reference: str | None = None  # the invoice, order or checkout session being paid
    lines: tuple[Line, ...] = ()
    plan: str = "once"  # once, monthly, yearly
    extras: tuple[str, ...] = ()
    category: str | None = None  # merchant category code
    made_at: int = 0
    facts: Mapping[str, Value] = field(default_factory=dict)  # extra values to compare

    def bound(self) -> Intent:
        """The part an approval and a receipt are tied to. The time it was made and the
        agent's free text may differ when a framework runs the same tool call again."""
        return replace(self, made_at=0, purpose="")

    def values(self) -> dict[str, Value]:
        """Every fact about this payment, by the name a `Term` uses in `about`."""
        v: dict[str, Value] = {
            "amount": self.amount_minor, "currency": self.currency, "payee": self.payee,
            "rail": self.rail, "plan": self.plan, "extras": tuple(sorted(self.extras)),
            "agent": self.agent, "made_at": self.made_at,
        }  # fmt: skip
        if self.account is not None:
            v["account"] = self.account
        if self.method is not None:
            v["method"] = self.method
        if self.reference is not None:
            v["reference"] = self.reference
        if self.category is not None:
            v["category"] = self.category
        if len(self.lines) == 1:
            v["item"], v["quantity"] = self.lines[0].item, self.lines[0].quantity
        for key, value in self.facts.items():
            v.setdefault(key, value)
        return v


@dataclass(frozen=True, slots=True)
class Term:
    """One statement about what the payment should be. `text` is the sentence a person reads
    when the payment does not match it. `ref` names the record it came from. `deny` is an
    objection no value can satisfy (already paid, mandate expired)."""

    about: str
    relation: Relation
    value: Value
    source: Source
    ref: str = ""
    text: str = ""


@dataclass(frozen=True, slots=True)
class Finding:
    """What comparing one term, or one missing fact, showed."""

    about: str
    result: Result
    source: Source | None = None
    ref: str = ""
    text: str = ""


@dataclass(frozen=True, slots=True)
class Mandate:
    """What a principal lets an agent spend. Signed separately (`receipt.Signer`)."""

    id: str
    principal: str
    agent: str
    currency: str
    per_payment_minor: int
    total_minor: int
    valid_from: int
    valid_until: int
    period_ms: int | None = None  # the total applies per rolling period; None: for its life
    ask_over_minor: int | None = None
    max_payments: int | None = None  # per period
    payees: tuple[str, ...] = ()  # empty: any payee with a verified record
    blocked_payees: tuple[str, ...] = ()
    rails: tuple[str, ...] = ()
    methods: tuple[str, ...] = ()
    categories: tuple[str, ...] = ()
    blocked_categories: tuple[str, ...] = ()
    plans: tuple[str, ...] = ("once",)
    version: int = 1


@dataclass(frozen=True, slots=True)
class Policy:
    """How strictly to read the comparison. `required`: facts that need a word from someone
    entitled to give it. `hold_on`: facts where a mismatch asks a person, not stops."""

    id: str = "default"
    version: int = 1
    required: tuple[str, ...] = ("amount", "payee")
    required_by_rail: Mapping[str, tuple[str, ...]] = field(
        default_factory=lambda: {
            r: ("account",) for r in ("ach", "rtp", "fednow", "wire", "sepa", "stablecoin")
        }
    )
    hold_on: tuple[str, ...] = ("approval", "payments", "reference")
    on_missing: Literal["hold", "stop", "approve"] = "hold"


@dataclass(frozen=True, slots=True)
class Decision:
    """The answer for one intent. `covered` lists the facts someone entitled confirmed:
    nothing outside it was checked, and nothing outside it can be guaranteed."""

    id: str
    intent: str
    intent_digest: str
    verdict: Verdict
    findings: tuple[Finding, ...]
    covered: tuple[str, ...]
    confirmed: tuple[str, ...]  # covered by an exact value, not only by a limit
    policy: str
    decided_at: int
    expires_at: int
    suggested_minor: int | None = None  # the most that would pass, when only the amount fails

    @property
    def approved(self) -> bool:
        return self.verdict == "approve"

    @property
    def reasons(self) -> tuple[str, ...]:
        return tuple(f.text for f in self.findings if f.result in ("fail", "conflict", "missing"))


@dataclass(frozen=True, slots=True)
class Outcome:
    """What a rail says happened. `unknown` is a real answer: a timeout is not a failure."""

    intent: str
    status: Status
    amount_minor: int = 0
    currency: str = ""
    account: str | None = None
    rail_ref: str | None = None
    code: str | None = None  # the rail's own response or return code
    at: int = 0
    raw: Mapping[str, Any] = field(default_factory=dict)


@runtime_checkable
class Facts(Protocol):
    """Where terms come from: a vendor master, an order system, a bank feed, a shop."""

    def terms(self, intent: Intent) -> tuple[Term, ...]: ...


@runtime_checkable
class Rail(Protocol):
    """Something that moves money. `pay` must be idempotent on `intent.id`, and `status`
    must answer for an intent whose `pay` call timed out: None only when the rail is sure it
    has no such payment, an `unknown` outcome when it cannot tell."""

    name: str

    def pay(self, intent: Intent) -> Outcome: ...

    def status(self, intent_id: str) -> Outcome | None: ...

    def refund(self, intent_id: str, amount_minor: int, key: str) -> Outcome: ...


class PayError(Exception):
    """A refused call. `code` is stable and machine-readable."""

    def __init__(self, code: str, message: str) -> None:
        self.code = code
        super().__init__(message)
