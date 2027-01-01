"""Spending so far: budgets, duplicates and retries, kept right when calls overlap.

`reserve` is the one step that must be atomic. It counts money before it is sent, so two
payments at once cannot both fit into the last of a budget. A reservation ends in `commit`
(money moved), `release` (it did not) or stays open when the rail's answer is unknown, and
an open one still counts against the budget, however old it is.

A store serves one tenant. Two tenants may use the same payment ids, so never share one."""

from __future__ import annotations

import re
import threading
import unicodedata
from bisect import bisect_left
from collections.abc import Callable, Iterable
from dataclasses import dataclass, replace
from typing import Literal, Protocol

from .decide import holds, money, places
from .model import Intent, Mandate, PayError, Term
from .receipt import GENESIS, Receipt

Held = Literal["held", "spent", "released"]
NONE: frozenset[str] = frozenset()
# the facts `spending_terms` speaks to
TOTALS = frozenset({"amount", "payments", "already_paid", "approval"})
NEVER, FOREVER = -(2**62), 2**62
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

    @property
    def counts_at(self) -> int | None:
        """Where it stands in time: a mandate's period covers every payment with a later
        `counts_at` than its start. An open one never leaves the period; a released one
        counts nowhere."""
        return {"held": FOREVER, "spent": self.at, "released": None}[self.state]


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
    """INV-1, inv 1, INV1 and the same in full-width letters are one invoice. 1-11 and 11-1
    are not, and INV-01 is not INV-1."""
    s = unicodedata.normalize("NFKC", reference).casefold()
    s = re.sub(r"(?<=\d)[\W_]+(?=\d)", "-", s)
    return re.sub(r"[^\w-]|_|(?<!\d)-|-(?!\d)", "", s) or reference


def spending_terms(
    m: Mandate, intent: Intent, *, spent: int, count: int, paid: int, owed: int | None,
    other: int = 0,
) -> tuple[Term, ...]:  # fmt: skip
    """Budget, count and repeat checks, the same for every store. All three totals leave out
    this payment itself and anything released, and are net of refunds.

    `spent` and `count`: this mandate's payments in the period, and its open ones of any age.
    `paid`: what this payee got or is getting for this reference, under any mandate, in the
    units of this payment. `other`: the same in any other units or currency, where only
    whether it is more than zero means something."""
    ref = f"spending under {m.id}"
    out = [Term("amount", "at_most", max(m.total_minor - spent, 0), "bank", ref,
                "The mandate's total does not have room for this payment")]  # fmt: skip
    ask, line = m.ask_over_minor, money(m.ask_over_minor or 0, m.currency, m.scale)
    if ask is not None and intent.amount_minor > ask:
        out.append(Term("approval", "deny", True, "principal", m.id,
                        f"Payments over {line} need a person"))  # fmt: skip
    if m.max_payments is not None and count >= m.max_payments:
        text = f"The mandate allows {m.max_payments} payments in this period"
        out.append(Term("payments", "deny", True, "bank", ref, text))
    if other > 0:
        text = f"{intent.reference} was paid or is being paid in another currency or unit"
        out.append(Term("already_paid", "deny", True, "bank", ref, text))
    elif paid > 0 and owed is not None and paid < owed:
        left = money(owed - paid, intent.currency, intent.scale)
        text = f"Only {left} of {intent.reference} is left to pay"
        out.append(Term("amount", "at_most", owed - paid, "bank", ref, text))
        if ask is not None and intent.amount_minor <= ask < intent.amount_minor + paid:
            text = f"{intent.reference} now comes to over {line} in all, which needs a person"
            out.append(Term("approval", "deny", True, "principal", m.id, text))
    elif paid > 0:
        text = "" if owed is None else " in full"
        text = f"{intent.reference} has already been paid{text}, or is being paid"
        out.append(Term("already_paid", "deny", True, "bank", ref, text))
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


def repeated(old: Spend | None, digest: str) -> Spend | None:
    """What `reserve` answers when it already has this payment, or None: reserve it now."""
    if old is not None and old.digest != digest:
        raise PayError("intent_reused", "This id was used for a different payment")
    return None if old is None or old.state == "released" else replace(old, fresh=False)


def units(currency: str, scale: int | None) -> tuple[str, int]:
    """Two amounts can be added only when these are equal."""
    return currency, places(currency, scale)


def opened(m: Mandate, i: Intent, digest: str, now: int, *, fresh: bool) -> Spend:
    return Spend(i.id, digest, m.id, i.payee, i.reference, i.amount_minor, now,
                 approved_minor=i.amount_minor, fresh=fresh, currency=i.currency,
                 account=i.account, scale=i.scale)  # fmt: skip


def returned(s: Spend, total: int) -> Spend:
    """`total` is everything that came back so far, so hearing it twice changes nothing."""
    return replace(s, state="spent", refunded_minor=max(0, min(total, s.amount_minor)))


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
    """In-process state. `SqliteStore` and the Postgres store keep the same promises.

    Totals are kept as payments change, so no check looks through the past."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._by: dict[str, Spend] = {}
        self._line: dict[str, list[tuple[int, str, int]]] = {}  # mandate: (counts_at, id, net)
        # mandate: {period: [start, money, payments]}, for everything in the line after start
        self._window: dict[str, dict[int | None, list[int]]] = {}
        # (payee, reference_key): {units: net money}
        self._paid: dict[tuple[str, str], dict[tuple[str, int], int]] = {}
        self._unnamed: dict[str, dict[str, None]] = {}  # payee: ids, oldest first
        self._yes: dict[str, Approval] = {}
        self._chain: list[Receipt] = []
        self._named: dict[str, list[Receipt]] = {}

    def _count(self, s: Spend, sign: int) -> None:
        if (at := s.counts_at) is None:
            return
        line, entry = self._line.setdefault(s.mandate, []), (at, s.intent, s.net_minor)
        k = bisect_left(line, entry)
        if sign > 0:
            line.insert(k, entry)
        else:
            del line[k]
        for w in self._window.get(s.mandate, {}).values():
            if at > w[0]:
                w[1] += sign * s.net_minor
                w[2] += sign
        if s.reference is not None:
            key = s.payee, reference_key(s.reference)
            by, unit = self._paid.setdefault(key, {}), units(s.currency, s.scale)
            by[unit] = by.get(unit, 0) + sign * s.net_minor

    def _save(self, old: Spend | None, new: Spend) -> Spend:
        if old is not None:
            self._count(old, -1)
        self._count(new, 1)
        self._by[new.intent] = new
        return new

    def _terms(self, m: Mandate, i: Intent, now: int, owed: int | None) -> tuple[Term, ...]:
        line = self._line.get(m.id, [])
        w = self._window.setdefault(m.id, {}).setdefault(
            m.period_ms, [FOREVER, 0, 0])  # fmt: skip
        since = NEVER if m.period_ms is None else now - m.period_ms
        if since != w[0]:  # move the start, and count only what passes it
            a, b = bisect_left(line, (w[0] + 1,)), bisect_left(line, (since + 1,))
            for sign, part in ((-1, line[a:b]), (1, line[b:a])):
                w[1] += sign * sum(net for _, _, net in part)
                w[2] += sign * len(part)
            w[0] = since
        spent, count = w[1:]
        key = None if i.reference is None else (i.payee, reference_key(i.reference))
        by = {} if key is None else dict(self._paid.get(key, {}))
        me = self._by.get(i.id)
        if me is not None and (at := me.counts_at) is not None:  # leave this payment out
            if me.mandate == m.id and at > since:
                spent, count = spent - me.net_minor, count - 1
            if me.reference is not None and (me.payee, reference_key(me.reference)) == key:
                by[units(me.currency, me.scale)] -= me.net_minor
        paid = by.pop(units(i.currency, i.scale), 0)
        return spending_terms(m, i, spent=spent, count=count, paid=paid, owed=owed,
                              other=sum(by.values()))  # fmt: skip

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
            if (again := repeated(old, digest)) is not None:
                return again
            refuse(mandate, intent, self._terms(mandate, intent, now, owed), waived)
            if "reference" in waived:
                self._unnamed.setdefault(intent.payee, {})[intent.id] = None
            return self._save(old, opened(mandate, intent, digest, now, fresh=old is None))

    def _change(self, intent_id: str, change: Callable[[Spend], Spend]) -> Spend:
        with self._lock:
            s = self._by.get(intent_id)
            if s is None:
                raise PayError("unknown_intent", "Nothing was reserved for this payment")
            return self._save(s, change(s))

    def commit(self, intent_id: str, amount_minor: int, at: int | None = None) -> Spend:
        return self._change(intent_id, lambda s: moved(s, "spent", amount_minor, at))

    def refund(self, intent_id: str, total_minor: int) -> Spend:
        return self._change(intent_id, lambda s: returned(s, total_minor))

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

    def paid(self, payee: str, reference: str) -> int:
        """What this payee got or is getting for this reference, less what came back."""
        with self._lock:
            return sum(self._paid.get((payee, reference_key(reference)), {}).values())

    def unnamed(self, payee: str) -> tuple[Spend, ...]:
        """Payments a person let through although no record fitted their reference."""
        with self._lock:
            found = [self._by[id] for id in self._unnamed.get(payee, ())]
        return tuple(s for s in found if s.net_minor > 0)

    def append(self, make: Callable[[int, str], Receipt]) -> Receipt:
        with self._lock:
            r = make(len(self._chain), self._chain[-1].digest if self._chain else GENESIS)
            self._chain.append(r)
            self._named.setdefault(r.body["intent"]["id"], []).append(r)
            return r

    def receipts(self, intent_id: str | None = None) -> tuple[Receipt, ...]:
        with self._lock:
            return tuple(self._chain if intent_id is None else self._named.get(intent_id, ()))
