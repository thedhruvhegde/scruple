"""The shared types of the connectors. Every reader turns one foreign message into one
`Reading`: the payment as an `Intent`, and what the message says about it as `Term`s.

A reader may label a term `payee`, `message` or `agent`. Only a reader that has checked a
signature against a key the payer trusts may use a stronger source, and it says which key
in the term's `ref`. Labelling a stranger's claim `record` is how money gets lost."""

from __future__ import annotations

from collections import OrderedDict
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from threading import Lock

from ..pay import Intent, Line, PayError, Term, digest


class ConnectError(PayError):
    """A message that was refused. Nothing in it was acted on. Never put the message's own
    text in `message`: it may hold a card number."""

    def __init__(self, code: str, message: str, fix: str = "") -> None:
        super().__init__(code, message)
        self.fix = fix


@dataclass(frozen=True, slots=True)
class Ask:
    """What the payer's side knows and no wire format carries. The payer's system fills this
    in. `lines` may repeat what the agent says it is buying: it can cause a refusal and can
    never confirm anything."""

    agent: str
    mandate: str
    now: int
    id: str | None = None  # the payment's own id; by default it comes from what is being paid
    reference: str | None = None  # the payer's own name for the debt: invoice, order
    lines: tuple[Line, ...] = ()
    payees: Mapping[str, str] = field(default_factory=dict)  # name on the wire -> payer's id


@dataclass(frozen=True, slots=True)
class Reading:
    """One message, understood. `ids` holds the protocol's own handles to echo back. `notes`
    lists, in plain words, what the message could not tell us."""

    protocol: str
    version: str
    intent: Intent
    terms: tuple[Term, ...] = ()
    ids: Mapping[str, str] = field(default_factory=dict)
    notes: tuple[str, ...] = ()


@dataclass(frozen=True, slots=True)
class BankEntry:
    """One line a bank reports. `amount_minor` is never negative: `direction` says which way
    the money went, seen from our account. Accounts are references from `wire.account_ref`."""

    id: str
    account: str
    direction: str  # "out" or "in"
    amount_minor: int
    currency: str
    at: int  # booking date, midnight UTC when the file gives only a day
    status: str = "booked"  # booked, pending, returned
    counterparty: str = ""
    counterparty_account: str | None = None
    reference: str | None = None  # the payer's end-to-end id when the file carries one
    code: str | None = None  # the bank's own transaction or return code
    text: str = ""


Reader = Callable[[bytes, Ask], Reading]


class Readings:
    """A `Facts` source that hands each reading's terms back for exactly the payment they
    were read with. `Scrumple` refuses owner terms from a caller, so they arrive this way."""

    def __init__(self, limit: int = 10_000) -> None:
        self._limit, self._lock = limit, Lock()
        self._terms: OrderedDict[str, tuple[Term, ...]] = OrderedDict()

    def add(self, reading: Reading) -> Intent:
        with self._lock:
            self._terms[digest(reading.intent.bound())] = reading.terms
            while len(self._terms) > self._limit:
                self._terms.popitem(last=False)
        return reading.intent

    def terms(self, intent: Intent) -> tuple[Term, ...]:
        with self._lock:
            return self._terms.get(digest(intent.bound()), ())


def intent_for(
    ask: Ask,
    *,
    amount_minor: int,
    currency: str,
    payee: str,
    rail: str,
    account: str | None = None,
    method: str | None = None,
    reference: str | None = None,
    lines: tuple[Line, ...] = (),
    plan: str = "once",
    extras: tuple[str, ...] = (),
    category: str | None = None,
    purpose: str = "",
    facts: Mapping[str, int | str | bool | tuple[str, ...]] | None = None,
) -> Intent:
    """The one place a payment is assembled, so every protocol names it in the same way.
    The payer's own reference wins over the protocol's, or one debt paid by two protocols
    would look like two debts. The id is made from the debt, never from a nonce or a tool
    call, because those change on a retry. Instalments on one debt need their own `Ask.id`."""
    if amount_minor < 1:
        raise ConnectError("amount", "The amount must be more than zero")
    if lines and ask.lines and lines != ask.lines:
        raise ConnectError("cart_mismatch", "The checkout is not for what was asked for",
                           "Show the agent the seller's cart and ask again")  # fmt: skip
    who, ref = ask.payees.get(payee, payee), ask.reference or reference
    if ask.id is None and ref is None:
        raise ConnectError("no_payment_id", "Nothing here says which debt this payment is for",
                           "Pass Ask.reference or Ask.id")  # fmt: skip
    return Intent(
        id=ask.id or "pay_" + digest([ask.mandate, who, ref])[:32],
        agent=ask.agent, mandate=ask.mandate, amount_minor=amount_minor, currency=currency,
        payee=who, account=account, rail=rail, method=method, purpose=purpose, reference=ref,
        lines=lines or ask.lines, plan=plan, extras=extras, category=category,
        made_at=ask.now, facts=dict(facts or {}),
    )  # fmt: skip


def purchase(intent: Intent) -> str:
    """The digest of what is being bought, whatever carries it. Two protocols describing one
    purchase give the same value. It leaves out the rail, account and method, so it is for
    comparing messages: approvals and receipts bind `digest(intent.bound())`, which has them."""
    i = intent
    return digest([i.id, i.agent, i.mandate, i.amount_minor, i.currency, i.payee, i.reference,
                   i.lines, i.plan, sorted(i.extras)])  # fmt: skip
