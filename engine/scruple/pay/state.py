"""Spending so far: budgets, duplicates and retries, kept right when calls overlap.

`reserve` is the one step that must be atomic. It counts money before it is sent, so two
payments at once cannot both fit into the last of a budget. A reservation ends in `commit`
(money moved), `release` (it did not) or stays open when the rail's answer is unknown, and
an open one still counts against the budget, however old it is.

A store serves one tenant. Two tenants may use the same payment ids, so never share one."""

from __future__ import annotations

import threading
from dataclasses import dataclass, replace
from typing import Literal, Protocol

from .model import Intent, Mandate, PayError, Term

Held = Literal["held", "spent", "released"]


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


@dataclass(frozen=True, slots=True)
class Approval:
    """A person's yes to one exact payment."""

    intent_digest: str
    facts: tuple[str, ...]
    by: str
    at: int


class Store(Protocol):
    def terms(self, mandate: Mandate, intent: Intent, now: int) -> tuple[Term, ...]: ...

    def reserve(self, mandate: Mandate, intent: Intent, digest: str, now: int) -> Spend: ...

    def commit(self, intent_id: str, amount_minor: int) -> Spend: ...

    def release(self, intent_id: str) -> Spend: ...

    def get(self, intent_id: str) -> Spend | None: ...

    def approve(self, approval: Approval) -> None: ...

    def approval(self, intent_digest: str) -> Approval | None: ...


def spending_terms(m: Mandate, intent: Intent, spends: list[Spend], now: int) -> tuple[Term, ...]:
    """Budget, count and repeat checks, from the spends that still count."""
    since = now - m.period_ms if m.period_ms is not None else None
    live = [s for s in spends if s.state != "released" and s.intent != intent.id]
    inside = [s for s in live if since is None or s.state == "held" or s.at > since]
    left = m.total_minor - sum(s.amount_minor for s in inside)
    ref = f"spending under {m.id}"
    out = [Term("amount", "at_most", max(left, 0), "bank", ref,
                "The mandate's total does not have room for this payment")]  # fmt: skip
    if m.max_payments is not None and len(inside) >= m.max_payments:
        out.append(
            Term(
                "payments",
                "deny",
                True,
                "bank",
                ref,
                f"The mandate allows {m.max_payments} payments in this period",
            )
        )
    if intent.reference is not None and any(
        s.payee == intent.payee and s.reference == intent.reference for s in live
    ):
        out.append(Term("already_paid", "deny", True, "bank", ref,
                        f"{intent.reference} has already been paid or is being paid"))  # fmt: skip
    return tuple(out)


class MemoryStore:
    """In-process state. `SqliteStore` and the Postgres store keep the same promises."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._by: dict[str, Spend] = {}
        self._yes: dict[str, Approval] = {}

    def _of(self, mandate: str) -> list[Spend]:
        return [s for s in self._by.values() if s.mandate == mandate]

    def terms(self, mandate: Mandate, intent: Intent, now: int) -> tuple[Term, ...]:
        with self._lock:
            return spending_terms(mandate, intent, self._of(mandate.id), now)

    def reserve(self, mandate: Mandate, intent: Intent, digest: str, now: int) -> Spend:
        from .decide import holds

        with self._lock:
            old = self._by.get(intent.id)
            if old is not None:
                if old.digest != digest:
                    raise PayError("intent_reused", "This id was used for a different payment")
                if old.state != "released":
                    return replace(old, fresh=False)
            values = intent.values()
            for t in spending_terms(mandate, intent, self._of(mandate.id), now):
                if t.relation == "deny" or not holds(t, values[t.about]):
                    raise PayError(f"state_{t.about}", t.text)
            new = Spend(intent.id, digest, mandate.id, intent.payee, intent.reference,
                        intent.amount_minor, now, approved_minor=intent.amount_minor)  # fmt: skip
            self._by[intent.id] = new
            return new

    def _move(self, intent_id: str, to: Held, amount: int | None = None) -> Spend:
        with self._lock:
            s = self._by.get(intent_id)
            if s is None:
                raise PayError("unknown_intent", "Nothing was reserved for this payment")
            if s.state not in ("held", to):
                raise PayError("already_settled", f"This payment is already {s.state}")
            s = replace(s, state=to, amount_minor=s.amount_minor if amount is None else amount)
            self._by[intent_id] = s
            return s

    def commit(self, intent_id: str, amount_minor: int) -> Spend:
        return self._move(intent_id, "spent", amount_minor)

    def release(self, intent_id: str) -> Spend:
        return self._move(intent_id, "released")

    def get(self, intent_id: str) -> Spend | None:
        with self._lock:
            return self._by.get(intent_id)

    def approve(self, approval: Approval) -> None:
        with self._lock:
            self._yes[approval.intent_digest] = approval

    def approval(self, intent_digest: str) -> Approval | None:
        with self._lock:
            return self._yes.get(intent_digest)
