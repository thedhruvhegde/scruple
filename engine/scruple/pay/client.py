"""`Scrumple`: the one call an agent makes instead of calling a payment provider.

    pay = Scrumple(mandate, rail=rail, facts=[vendor_master, orders])
    result = pay.pay(Intent(...))       # checks, pays once, reconciles, returns a receipt

Modes: `watch` records what it would have done and lets the payment through; `enforce`
acts on the verdict. The sandbox and production use the same class with a different rail.
"""

from __future__ import annotations

import threading
import time
from collections.abc import Callable, Iterable, Sequence
from dataclasses import dataclass, field

from .canon import digest
from .decide import OWNER, decide, mandate_terms, money
from .model import (
    Decision,
    Facts,
    Intent,
    Mandate,
    Mode,
    Outcome,
    PayError,
    Policy,
    Rail,
    Term,
)
from .receipt import GENESIS, Receipt, Signer, body_for
from .state import Approval, MemoryStore, Store


def clock() -> int:
    return time.time_ns() // 1_000_000


@dataclass(frozen=True, slots=True)
class Result:
    """What happened to one payment: the decision, its receipt, and the rail's answer."""

    intent: Intent
    decision: Decision
    receipt: Receipt
    outcome: Outcome | None = None
    differences: tuple[str, ...] = ()  # what the rail did differently from the decision

    @property
    def paid(self) -> bool:
        return self.outcome is not None and self.outcome.status in ("succeeded", "authorized")


@dataclass
class Scrumple:
    mandate: Mandate
    rail: Rail | None = None
    facts: Sequence[Facts] = ()
    policy: Policy = field(default_factory=Policy)
    store: Store = field(default_factory=MemoryStore)
    signer: Signer = field(default_factory=Signer)
    mode: Mode = "enforce"
    tenant: str = "local"
    now: Callable[[], int] = clock
    on_result: Callable[[Result], None] | None = None

    def __post_init__(self) -> None:
        self._lock = threading.Lock()
        self._seq, self._head = 0, GENESIS
        self.receipts: list[Receipt] = []

    def terms(self, intent: Intent, now: int) -> tuple[Term, ...]:
        m = self.mandate
        out = [*mandate_terms(m, now), *self.store.terms(m, intent, now)]
        if intent.mandate != m.id:
            out.append(Term("mandate", "deny", True, "policy", m.id,
                            "The payment names a different mandate"))  # fmt: skip
        if m.ask_over_minor is not None and intent.amount_minor > m.ask_over_minor:
            out.append(Term("approval", "deny", True, "principal", m.id,
                f"Payments over {money(m.ask_over_minor, m.currency)} need a person"))  # fmt: skip
        for source in self.facts:
            out.extend(source.terms(intent))
        return tuple(out)

    def authorize(self, intent: Intent, terms: Iterable[Term] = ()) -> Result:
        """Decide and sign, without paying. Extra `terms` may come from the caller's own
        records. They must not come from the agent: it has no say over its own limits."""
        now, yes = self.now(), self.store.approval(digest(intent.bound()))
        extra = tuple(terms)
        if any(t.source in OWNER for t in extra):
            raise PayError("terms_source", "Pass the owner's rules in the mandate or a Facts")
        d = decide(intent, (*self.terms(intent, now), *extra), policy=self.policy, now=now,
                   waived=frozenset(yes.facts if yes else ()))  # fmt: skip
        return self._done(Result(intent, d, self._sign(intent, d)))

    def approve(self, result: Result, by: str, facts: Iterable[str] | None = None) -> None:
        """A person has looked and accepted. Applies to this exact payment only, and only to
        facts that hold a payment: a stopped payment needs a changed payment, not a yes.
        Pay again afterwards: every other check runs again on the state at that time."""
        d = result.decision
        if d.verdict != "hold":
            raise PayError("not_held", "Only a held payment can be approved")
        open_ = {f.about for f in d.findings if f.result in ("fail", "conflict", "missing")}
        if by == result.intent.agent:
            raise PayError("self_approval", "An agent cannot approve its own payment")
        chosen = open_ if facts is None else open_ & set(facts)
        self.store.approve(Approval(d.intent_digest, tuple(sorted(chosen)), by, self.now()))

    def pay(self, intent: Intent) -> Result:
        if self.rail is None:
            raise PayError("no_rail", "Give Scrumple a rail to pay with")
        r = self.authorize(intent)
        if self.mode == "enforce" and not r.decision.approved:
            return r
        counted, before = True, None
        try:
            s = self.store.reserve(self.mandate, intent, r.decision.intent_digest, self.now())
            if not s.fresh:
                before = self.rail.status(intent.id)
        except PayError:
            if self.mode == "enforce":
                raise
            counted = False
        try:
            # a rail forgets idempotency keys in time, so a retry asks before it pays
            o = before or self.rail.pay(intent)
        except (TimeoutError, ConnectionError, OSError):
            # the money may have moved: ask, and keep the reservation until someone knows
            o = self.rail.status(intent.id) or Outcome(intent.id, "unknown", at=self.now())
        if counted:
            self.settle(o)
        return self._done(
            Result(intent, r.decision, r.receipt, o, differences(intent, o)), again=True
        )

    def settle(self, o: Outcome) -> None:
        """Record the rail's final word. Call it again when an unknown payment is resolved."""
        if o.status in ("succeeded", "authorized"):
            self.store.commit(o.intent, o.amount_minor)
        elif o.status == "failed":
            self.store.release(o.intent)

    def _sign(self, intent: Intent, d: Decision) -> Receipt:
        with self._lock:
            body = body_for(intent, d, tenant=self.tenant, seq=self._seq, prev=self._head,
                            mode=self.mode)  # fmt: skip
            r = self.signer.sign(body)
            self._seq, self._head = self._seq + 1, r.digest
            self.receipts.append(r)
            return r

    def _done(self, r: Result, again: bool = False) -> Result:
        if self.on_result is not None and (again or not r.decision.approved):
            self.on_result(r)
        return r


def differences(intent: Intent, o: Outcome) -> tuple[str, ...]:
    """Where what the rail did is not what was decided."""
    if o.status not in ("succeeded", "authorized"):
        return ()
    out = []
    if o.amount_minor != intent.amount_minor:
        out.append(
            f"The rail took {money(o.amount_minor, o.currency or intent.currency)}; "
            f"the decision was for {money(intent.amount_minor, intent.currency)}"
        )
    if o.currency and o.currency != intent.currency:
        out.append(f"The rail used {o.currency}, not {intent.currency}")
    if o.account is not None and intent.account is not None and o.account != intent.account:
        out.append("The money went to a different account")
    return tuple(out)
