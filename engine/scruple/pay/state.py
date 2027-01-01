"""Spending so far: budgets, duplicates and retries, kept right when calls overlap.

`reserve` is the one step that must be atomic. It counts money before it is sent, so two
payments at once cannot both fit into the last of a budget. A reservation ends in `commit`
(money moved), `release` (it did not) or stays open when the rail's answer is unknown, and
an open one still counts against the budget, however old it is.

A store serves one tenant. Two tenants may use the same payment ids, so never share one."""

from __future__ import annotations

import re
import threading
from collections.abc import Callable, Iterable
from dataclasses import dataclass, replace
from typing import Literal, Protocol

from .decide import holds, money, places
from .model import Intent, Mandate, PayError, Term
from .receipt import GENESIS, Receipt

Held = Literal["held", "spent", "released"]
NONE: frozenset[str] = frozenset()
SCALE = "The payment and the mandate count in different units"


@dataclass(frozen=True, slots=True)
class Spend:
    intent: str
    digest: str
    mandate: str
    payee: str
    reference: str | None
    amount_minor: int
    at: int
    state: Held = "held"
    approved_minor: int = 0  # what was reserved; `amount_minor` becomes what the rail took
    fresh: bool = True  # False when `reserve` found this payment already there
    refunded_minor: int = 0  # the total that came back, which the budget gets back too
    currency: str = ""
    account: str | None = None
    scale: int | None = None

    @property
    def net_minor(self) -> int:
        return 0 if self.state == "released" else self.amount_minor - self.refunded_minor


@dataclass(frozen=True, slots=True)
class Approval:
    """A person's yes to one exact payment, and to the problems (`Finding.key`) they saw."""

    intent_digest: str
    facts: tuple[str, ...]
    by: str
    at: int
    problems: tuple[str, ...] = ()


class Store(Protocol):
    """Every method is atomic. `owed` is the full sum due on the payment's reference.
    `waived` names facts a person accepted that the policy lets a person accept."""

    def terms(
        self, mandate: Mandate, intent: Intent, now: int, *, owed: int | None = None
    ) -> tuple[Term, ...]: ...

    def reserve(
        self,
        mandate: Mandate,
        intent: Intent,
        digest: str,
        now: int,
        *,
        owed: int | None = None,
        waived: frozenset[str] = NONE,
    ) -> Spend: ...

    def commit(self, intent_id: str, amount_minor: int, at: int | None = None) -> Spend: ...

    def refund(self, intent_id: str, total_minor: int) -> Spend: ...

    def release(self, intent_id: str) -> Spend: ...

    def get(self, intent_id: str) -> Spend | None: ...

    def approve(self, approval: Approval) -> None: ...

    def approval(self, intent_digest: str) -> Approval | None: ...

    def append(self, make: Callable[[int, str], Receipt]) -> Receipt:
        """Add `make(seq, prev)` to the one receipt chain of this tenant."""
        ...

    def receipts(self, intent_id: str | None = None) -> tuple[Receipt, ...]: ...


def reference_key(reference: str) -> str:
    """INV-1, inv 1 and INV1 are one invoice. 1-11 and 11-1 are not."""
    s = re.sub(r"(?<=\d)[\W_]+(?=\d)", "-", reference.casefold())
    return re.sub(r"[^\w-]|_|(?<!\d)-|-(?!\d)", "", s) or reference


def spending_terms(
    m: Mandate, intent: Intent, *, spent: int, count: int, paid: int, owed: int | None
) -> tuple[Term, ...]:
    """Budget, count and repeat checks, the same for every store. All three totals leave out
    this payment itself and anything released, and are net of refunds.

    `spent` and `count`: this mandate's payments in the period, and its open ones of any age.
    `paid`: what this payee got or is getting for this reference, under any mandate."""
    ref = f"spending under {m.id}"
    out = [Term("amount", "at_most", max(m.total_minor - spent, 0), "bank", ref,
                "The mandate's total does not have room for this payment")]  # fmt: skip
    if m.max_payments is not None and count >= m.max_payments:
        text = f"The mandate allows {m.max_payments} payments in this period"
        out.append(Term("payments", "deny", True, "bank", ref, text))
    if paid > 0 and owed is not None and paid < owed:
        left = money(owed - paid, intent.currency, intent.scale)
        text = f"Only {left} of {intent.reference} is left to pay"
        out.append(Term("amount", "at_most", owed - paid, "bank", ref, text))
    elif paid > 0:
        text = "paid or is being paid" if owed is None else "paid in full"
        out.append(Term("already_paid", "deny", True, "bank", ref,
                        f"{intent.reference} has already been {text}"))  # fmt: skip
    return tuple(out)


def refuse(
    m: Mandate, intent: Intent, terms: Iterable[Term], waived: frozenset[str] = NONE
) -> None:
    """Raise `state_...` when a payment no longer fits. Every `reserve` calls this inside its
    own transaction, on totals read in that transaction."""
    if intent.amount_minor < 1:
        raise PayError("state_amount", "The amount must be more than zero")
    if intent.currency != m.currency:
        raise PayError("state_currency", f"The mandate is in {m.currency}")
    if places(intent.currency, intent.scale) != places(m.currency, m.scale):
        raise PayError("state_scale", SCALE)
    for t in terms:
        if t.about not in waived and not holds(t, intent.amount_minor):
            raise PayError(f"state_{t.about}", t.text)


def moved(s: Spend, to: Held, amount: int | None = None, at: int | None = None) -> Spend:
    """The spend after `commit` or `release`. Money that moved counts even after a release:
    the rail's word is stronger than our plan. A payment that moved is never released, and its
    amount can only go up: money that comes back is a refund. `at` is when the money moved, so a
    late settlement stays in a rolling period for the whole period."""
    if s.state == "spent" and to == "released":
        raise PayError("already_settled", "This payment has been made; refund it instead")
    if s.state == "spent" and amount is not None and amount < s.amount_minor:
        raise PayError("already_settled", "A settled amount cannot go down; record a refund")
    if s.state != "spent" and at is not None:
        s = replace(s, at=max(s.at, at))
    return replace(s, state=to, amount_minor=s.amount_minor if amount is None else amount)


class MemoryStore:
    """In-process state. `SqliteStore` and the Postgres store keep the same promises."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._by: dict[str, Spend] = {}
        self._yes: dict[str, Approval] = {}
        self._chain: list[Receipt] = []
        self._named: dict[str, list[Receipt]] = {}

    def _terms(self, m: Mandate, i: Intent, now: int, owed: int | None) -> tuple[Term, ...]:
        since = None if m.period_ms is None else now - m.period_ms
        live = [s for s in self._by.values() if s.state != "released" and s.intent != i.id]
        mine = [s for s in live if s.mandate == m.id
                and (since is None or s.state == "held" or s.at > since)]  # fmt: skip
        key = None if i.reference is None else reference_key(i.reference)
        paid = sum(s.net_minor for s in live if s.payee == i.payee and s.reference is not None
                   and reference_key(s.reference) == key)  # fmt: skip
        spent = sum(s.net_minor for s in mine)
        return spending_terms(m, i, spent=spent, count=len(mine), paid=paid, owed=owed)

    def terms(
        self, mandate: Mandate, intent: Intent, now: int, *, owed: int | None = None
    ) -> tuple[Term, ...]:
        with self._lock:
            return self._terms(mandate, intent, now, owed)

    def reserve(
        self,
        mandate: Mandate,
        intent: Intent,
        digest: str,
        now: int,
        *,
        owed: int | None = None,
        waived: frozenset[str] = NONE,
    ) -> Spend:
        with self._lock:
            old = self._by.get(intent.id)
            if old is not None:
                if old.digest != digest:
                    raise PayError("intent_reused", "This id was used for a different payment")
                if old.state != "released":
                    return replace(old, fresh=False)
            refuse(mandate, intent, self._terms(mandate, intent, now, owed), waived)
            new = Spend(intent.id, digest, mandate.id, intent.payee, intent.reference,
                        intent.amount_minor, now, approved_minor=intent.amount_minor,
                        fresh=old is None, currency=intent.currency,
                        account=intent.account, scale=intent.scale)  # fmt: skip
            self._by[intent.id] = new
            return new

    def _change(self, intent_id: str, change: Callable[[Spend], Spend]) -> Spend:
        with self._lock:
            s = self._by.get(intent_id)
            if s is None:
                raise PayError("unknown_intent", "Nothing was reserved for this payment")
            self._by[intent_id] = s = change(s)
            return s

    def commit(self, intent_id: str, amount_minor: int, at: int | None = None) -> Spend:
        return self._change(intent_id, lambda s: moved(s, "spent", amount_minor, at))

    def refund(self, intent_id: str, total_minor: int) -> Spend:
        """`total_minor` is everything returned so far, so hearing it twice changes nothing."""
        return self._change(intent_id, lambda s: replace(
            s, state="spent", refunded_minor=max(0, min(total_minor, s.amount_minor))))  # fmt: skip

    def release(self, intent_id: str) -> Spend:
        return self._change(intent_id, lambda s: moved(s, "released"))

    def get(self, intent_id: str) -> Spend | None:
        with self._lock:
            return self._by.get(intent_id)

    def approve(self, approval: Approval) -> None:
        with self._lock:
            self._yes[approval.intent_digest] = approval

    def approval(self, intent_digest: str) -> Approval | None:
        with self._lock:
            return self._yes.get(intent_digest)

    def append(self, make: Callable[[int, str], Receipt]) -> Receipt:
        with self._lock:
            r = make(len(self._chain), self._chain[-1].digest if self._chain else GENESIS)
            self._chain.append(r)
            self._named.setdefault(r.body["intent"]["id"], []).append(r)
            return r

    def receipts(self, intent_id: str | None = None) -> tuple[Receipt, ...]:
        with self._lock:
            return tuple(self._chain if intent_id is None else self._named.get(intent_id, ()))
