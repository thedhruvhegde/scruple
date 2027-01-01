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
Status = Literal["pending", "authorized", "succeeded", "failed", "unknown", "refunded", "voided"]
Kind = Literal[
    "more_than_approved",
    "less_than_approved",
    "wrong_account",
    "wrong_currency",
    "charged_twice",
    "not_charged",
    "refund_missing",
    "not_approved",  # money moved for a payment that was held, stopped, voided or failed
    "no_receipt",  # money moved and nobody asked: an agent went around the check
]
# names the core works out itself, so a payment may not state them in `Intent.facts`
COMPUTED = frozenset({
    "id", "agent", "mandate", "amount", "amount_minor", "currency", "payee", "account", "rail",
    "method", "purpose", "reference", "lines", "item", "quantity", "plan", "extras", "category",
    "made_at", "owed",
})  # fmt: skip


def whole(x: object, *names: str) -> None:
    """Refuse amounts given as text, True or a fraction, before anything is compared."""
    for name in names:
        if type(v := getattr(x, name)) is not int and v is not None:
            raise PayError("bad_amount", f"{name} must be a whole number of the smallest unit, "
                                         "such as 80000 for 800.00 USD")  # fmt: skip


@dataclass(frozen=True, slots=True)
class Line:
    """One thing being paid for."""

    item: str
    quantity: int = 1
    unit_minor: int | None = None
    text: str = ""

    def __post_init__(self) -> None:
        whole(self, "quantity", "unit_minor")
        if self.quantity < 1:
            raise PayError("bad_line", "Each line needs a quantity of at least 1")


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
    scale: int | None = None  # decimals in `amount_minor`; None: the currency's usual ones

    def __post_init__(self) -> None:
        whole(self, "amount_minor")
        if said := COMPUTED & set(self.facts):
            names = ", ".join(sorted(said))
            raise PayError("reserved_fact", f"Set {names} on the payment itself, not in facts")
        if self.scale is not None and not 0 <= self.scale <= 30:
            raise PayError("bad_scale", "An amount has between 0 and 30 decimals")

    def bound(self) -> Intent:
        """The part an approval and a receipt are tied to. The time it was made and the
        agent's free text may differ when a framework runs the same tool call again."""
        return replace(self, made_at=0, purpose="")

    def values(self) -> dict[str, Value]:
        """Every fact about this payment, by the name a `Term` uses in `about`. `item` is a
        tuple when the lines differ, and `decide` then checks every one. `quantity` is the
        total. `owed` is the amount again, so a record can state the full sum due and leave
        the store to take off what was already paid."""
        v: dict[str, Value] = {
            "amount": self.amount_minor, "currency": self.currency, "payee": self.payee,
            "rail": self.rail, "plan": self.plan, "extras": tuple(sorted(self.extras)),
            "agent": self.agent, "made_at": self.made_at, "owed": self.amount_minor,
        }  # fmt: skip
        if self.account is not None:
            v["account"] = self.account
        if self.method is not None:
            v["method"] = self.method
        if self.reference is not None:
            v["reference"] = self.reference
        if self.category is not None:
            v["category"] = self.category
        if self.lines:
            items = tuple(sorted({x.item for x in self.lines}))
            v["item"] = items if len(items) > 1 else items[0]
            v["quantity"] = sum(x.quantity for x in self.lines)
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
    """What comparing one term, or one missing fact, showed. A problem has a `key` made from
    the term behind it, so an approval covers that problem and not a later, different one."""

    about: str
    result: Result
    source: Source | None = None
    ref: str = ""
    text: str = ""
    key: str = ""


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
    scale: int | None = None  # decimals in every amount here; a payment must use the same

    def __post_init__(self) -> None:
        names = ("per_payment_minor", "total_minor", "ask_over_minor", "max_payments")
        whole(self, *names)
        if any((getattr(self, n) or 0) < 0 for n in names):
            raise PayError("bad_limit", "A limit cannot be below zero")


@dataclass(frozen=True, slots=True)
class Policy:
    """How strictly to read the comparison. `required`: facts that need a word from someone
    entitled to give it. A rail not named in `required_by_rail` needs the account, and so does
    any payment that names an account. `hold_on`: facts where a mismatch asks a person, and
    does not stop the payment."""

    id: str = "default"
    version: int = 1
    required: tuple[str, ...] = ("amount", "payee")
    required_by_rail: Mapping[str, tuple[str, ...]] = field(
        default_factory=lambda: {
            **{r: ("account",) for r in ("ach", "rtp", "fednow", "wire", "sepa", "stablecoin")},
            **{r: () for r in ("card", "wallet", "credit_line")},
        }
    )
    hold_on: tuple[str, ...] = (
        "approval", "payments", "reference", "records",
        "account_change", "similar_name", "shared_account",
    )  # fmt: skip
    on_missing: Literal["hold", "stop", "approve"] = "hold"


@dataclass(frozen=True, slots=True)
class Decision:
    """The answer for one intent. `covered` lists the facts that fit what someone entitled
    said, if only a limit or a list. `confirmed` lists those with an exact value. Nothing
    outside `covered` was checked."""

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
    """What a rail says happened. `unknown` is a real answer: a timeout is not a failure.
    With `refunded`, `amount_minor` is the total returned so far, not the last refund; an ACH
    return is a refund of the full amount. `voided`: approved, and never sent."""

    intent: str
    status: Status
    amount_minor: int = 0
    currency: str = ""
    account: str | None = None
    rail_ref: str | None = None
    code: str | None = None  # the rail's own response or return code
    at: int = 0
    raw: Mapping[str, Any] = field(default_factory=dict)


@dataclass(frozen=True, slots=True)
class Difference:
    """Something the bank or rail did that the decision does not explain. `amount_minor` is
    the money at stake: above zero when too much left, below zero when too little did."""

    kind: Kind
    text: str
    intent: str | None = None
    ref: str = ""  # the bank entry or rail reference that showed it
    amount_minor: int = 0
    currency: str = ""
    scale: int | None = None  # the payment's own, when it set one


@dataclass(frozen=True, slots=True)
class BankEntry:
    """One line of a bank or card feed. Money out is above zero, money back is below, in the
    currency's usual units. `account` and `payee` are where the money went, by the names your
    payments use. Only `posted` lines count as money that moved."""

    id: str
    amount_minor: int
    currency: str
    at: int
    account: str | None = None
    intent: str | None = None  # when the rail carried our id through
    rail_ref: str | None = None
    reference: str | None = None
    payee: str | None = None
    text: str = ""
    status: Literal["posted", "pending", "failed"] = "posted"


@runtime_checkable
class Facts(Protocol):
    """Where terms come from: a vendor master, an order system, a bank feed, a shop. A source
    that also has `seeing(intent, store)` is asked that instead, so that it can take off what
    was already paid under another name (`Book` does)."""

    def terms(self, intent: Intent) -> tuple[Term, ...]: ...


@runtime_checkable
class Rail(Protocol):
    """Something that moves money. `pay` must be idempotent on `intent.id`, and `status`
    must answer for an intent whose `pay` call timed out: None only when the rail is sure it
    has no such payment, an `unknown` outcome when it cannot tell. An answer that is not a sound
    `Outcome` counts as `unknown`. `refund` is idempotent on
    `key` and answers `refunded` with the total returned so far.

    Amounts come in the currency's usual units, such as cents, unless the rail has an attribute
    `scales = True`: then it gets the payment as it is and must read `Intent.scale`.

    `succeeded` is final: the budget gets back whatever was not taken. While a seller may still
    take the rest of a card approval, answer `authorized`."""

    name: str

    def pay(self, intent: Intent) -> Outcome: ...

    def status(self, intent_id: str) -> Outcome | None: ...

    def refund(self, intent_id: str, amount_minor: int, key: str) -> Outcome: ...


class PayError(Exception):
    """A refused call. `code` is stable and machine-readable."""

    def __init__(self, code: str, message: str) -> None:
        self.code = code
        super().__init__(message)
