"""The shared types of the connectors. Every reader turns one foreign message into one
`Reading`: the payment as an `Intent`, and what the message says about it as `Term`s.

A reader may label a term `payee`, `message` or `agent`. Only a reader that has checked a
signature against a key the payer trusts may use a stronger source, and it says which key
in the term's `ref`. Labelling a stranger's claim `record` is how money gets lost."""

from __future__ import annotations

from collections import OrderedDict
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field, replace
from threading import Lock

from ..pay import Intent, Line, PayError, Store, Term, digest
from ..pay.decide import places

MAX_MINOR = 10**15  # ten trillion dollars: above this it is an attack or a unit mistake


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
    host: str | None = None  # the host the agent was really talking to, from our own client
    scale: int | None = None  # the mandate's `scale`, for amounts smaller than a cent


@dataclass(frozen=True, slots=True)
class Reading:
    """One message, understood. `ids` holds the protocol's own handles to echo back. `notes`
    lists, in plain words, what the message could not tell us.

    When the message set limits or raised an objection, the intent carries the fact `reading`,
    so that `Readings` can tell a payment whose terms were lost from one that had none."""

    protocol: str
    version: str
    intent: Intent
    terms: tuple[Term, ...] = ()
    ids: Mapping[str, str] = field(default_factory=dict)
    notes: tuple[str, ...] = ()

    def __post_init__(self) -> None:
        if self.terms:
            facts = {**self.intent.facts, "reading": self.protocol}
            object.__setattr__(self, "intent", replace(self.intent, facts=facts))


def rescale(n: int, have: int, want: int) -> int:
    """An amount with `have` decimals, rewritten with `want`. Exact or refused."""
    up, down = int(10 ** max(want - have, 0)), int(10 ** max(have - want, 0))
    whole, rest = divmod(n * up, down)
    if rest:
        raise ConnectError("inexact_amount", "The amount is finer than your mandate can count",
                           "Set scale on the mandate and in Ask")  # fmt: skip
    if whole > MAX_MINOR:
        raise ConnectError("amount", "The amount is too large to be real")
    return whole


Reader = Callable[[bytes, Ask], Reading]


class Readings:
    """A `Facts` source that hands each reading's terms back for exactly the payment they
    were read with. `Scrumple` refuses owner terms from a caller, so they arrive this way.

    It remembers the last `limit` readings, in this process only. A payment whose terms it no
    longer has is held: read the message again and `add` it."""

    def __init__(self, limit: int = 10_000) -> None:
        self._limit, self._lock = limit, Lock()
        self._terms: OrderedDict[str, tuple[Term, ...]] = OrderedDict()

    def add(self, reading: Reading) -> Intent:
        with self._lock:
            key = digest(reading.intent.bound())
            self._terms[key] = reading.terms
            self._terms.move_to_end(key)
            while len(self._terms) > self._limit:
                self._terms.popitem(last=False)
        return reading.intent

    def terms(self, intent: Intent) -> tuple[Term, ...]:
        with self._lock:
            found = self._terms.get(digest(intent.bound()))
        if found is None and "reading" in intent.facts:
            return (Term("records", "deny", True, "record", "readings",
                         "We no longer have the limits this payment's message set"),)  # fmt: skip
        return found or ()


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
    scale: int | None = None,
) -> Intent:
    """The one place a payment is assembled, so every protocol names it in the same way.
    The payer's own reference wins over the protocol's, or one debt paid by two protocols
    would look like two debts. The id is made from the debt, never from a nonce or a tool
    call, because those change on a retry. Instalments on one debt need their own `Ask.id`.

    `scale` is how many decimals the amounts passed in have. They are rewritten, exactly, with
    the decimals the mandate counts in, which `ask.scale` says. `ask.lines` already are."""
    have, want = places(currency, scale), places(currency, ask.scale)
    amount_minor = rescale(amount_minor, have, want)
    if have != want:
        lines = tuple(replace(x, unit_minor=rescale(x.unit_minor or 0, have, want)) for x in lines)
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
        made_at=ask.now, facts=dict(facts or {}), scale=ask.scale,
    )  # fmt: skip


def heard_from(ask: Ask, claimed: str) -> tuple[Term, ...]:
    """Is the seller a message names the one we were talking to? Any site can send a message
    with someone else's name in it, so an unconfirmed name is a hold and a wrong one is
    refused. Otherwise an impostor could borrow a name the mandate allows."""
    if ask.host is None:
        return (Term("approval", "deny", True, "principal", "seller name",
                     "The message names a seller, and nobody confirmed who sent it"),)  # fmt: skip
    if ask.host.lower() != claimed.lower():
        raise ConnectError("wrong_seller", "Another site sent this message in the seller's name",
                           "Do not pay. Check the address the agent used")  # fmt: skip
    return ()


def next_try(store: Store, intent: Intent) -> Intent:
    """An id stays tied to the details it was first used with, because the rail remembers it
    too. When that payment failed or was voided, one with other details (another card, a new
    authorization) takes the next id, `pay_x.2`. Once any of them is paid or open, that is the
    one you get, so none can pay a second time."""
    first, n, same = intent, 1, None
    while (old := store.get(intent.id)) is not None:
        if old.state != "released":
            return intent  # paid, or not known yet: with other details the store refuses it
        if same is None and old.digest == digest(intent.bound()):
            same = intent
        n += 1
        intent = replace(first, id=f"{first.id}.{n}")
    return same or intent
