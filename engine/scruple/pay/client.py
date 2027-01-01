"""`Scrumple`: the one call an agent makes instead of calling a payment provider.

    pay = Scrumple(mandate, rail=rail, facts=[vendor_master, orders])
    result = pay.pay(Intent(...))       # checks, pays once, reconciles, returns a receipt

Modes: `watch` records what it would have done and lets the payment through; `enforce`
acts on the verdict. The sandbox and production use the same class with a different rail.
"""

from __future__ import annotations

import time
from collections.abc import Callable, Iterable, Sequence
from dataclasses import dataclass, field

from .canon import card_number, digest
from .decide import OWNER, decide, mandate_terms, money, owed, places
from .model import (
    Decision,
    Difference,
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
from .receipt import OUTCOME, SCHEMA, Receipt, Signer, body_for, outcome_body
from .state import SCALE, Approval, MemoryStore, Spend, Store

PROBLEMS = ("fail", "conflict", "missing")


def clock() -> int:
    return time.time_ns() // 1_000_000


@dataclass(frozen=True, slots=True)
class Result:
    """What happened to one payment: the decision, its receipt, and the rail's answer."""

    intent: Intent
    decision: Decision
    receipt: Receipt
    outcome: Outcome | None = None
    differences: tuple[Difference, ...] = ()  # what the rail did that was not decided
    settled: Receipt | None = None  # the second receipt, for the outcome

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

    @property
    def receipts(self) -> list[Receipt]:
        """The whole chain: one receipt per decision, one per outcome."""
        return list(self.store.receipts())

    def terms(self, intent: Intent, now: int, extra: Iterable[Term] = ()) -> tuple[Term, ...]:
        m, said = self.mandate, list(extra)
        for source in self.facts:
            try:
                said.extend(source.terms(intent))
            except Exception as e:
                name = type(source).__name__
                said.append(Term("records", "deny", True, "record", name,
                                 f"We could not read {name}: {type(e).__name__}"))  # fmt: skip
        out = [*mandate_terms(m, now), *self.store.terms(m, intent, now, owed=owed(said))]
        if intent.mandate != m.id:
            out.append(Term("mandate", "deny", True, "policy", m.id,
                            "The payment names a different mandate"))  # fmt: skip
        if places(intent.currency, intent.scale) != places(m.currency, m.scale):
            out.append(Term("scale", "deny", True, "policy", m.id, SCALE))
        if m.ask_over_minor is not None and intent.amount_minor > m.ask_over_minor:
            text = f"Payments over {money(m.ask_over_minor, m.currency, m.scale)} need a person"
            out.append(Term("approval", "deny", True, "principal", m.id, text))
        return (*out, *said)

    def authorize(self, intent: Intent, terms: Iterable[Term] = ()) -> Result:
        """Decide, set the money aside and sign, without paying. Afterwards call `settle` with
        what the rail said, or `void` if you never paid: until then the budget stays reserved.

        Extra `terms` may come from the caller's own records. They must not come from the
        agent: it has no say over its own limits."""
        return self._done(self._check(intent, tuple(terms))[0])

    def _check(self, intent: Intent, extra: tuple[Term, ...] = ()) -> tuple[Result, Spend | None]:
        if any(t.source in OWNER for t in extra):
            raise PayError("terms_source", "Pass the owner's rules in the mandate or a Facts")
        if card_number(intent):
            raise PayError("card_number", "Never send a card number; use the rail's reference")
        key, spend = digest(intent.bound()), None
        yes = self.store.approval(key)
        waived = frozenset(yes.problems if yes else ())
        for _ in range(5):
            now = self.now()
            terms = self.terms(intent, now, extra)
            d = decide(intent, terms, policy=self.policy, now=now, waived=waived)
            if not d.approved and self.mode == "enforce":
                break
            lifted = {f.about for f in d.findings if f.result == "waived"}
            lifted &= set(self.policy.hold_on)
            try:
                spend = self.store.reserve(
                    self.mandate, intent, key, now, owed=owed(terms), waived=frozenset(lifted)
                )
                break
            except PayError as e:
                if d.approved and e.code.startswith("state_"):
                    continue  # another payment took the room since we looked: decide again
                if self.mode == "enforce":
                    raise
                break
        else:
            if self.mode == "enforce":
                raise PayError("busy", "Other payments keep changing this budget; try again")
        by = yes.by if yes and any(f.result == "waived" for f in d.findings) else None
        receipt = self.store.append(lambda seq, prev: self.signer.sign(body_for(
            intent, d, tenant=self.tenant, seq=seq, prev=prev, mode=self.mode,
            approved_by=by)))  # fmt: skip
        return Result(intent, d, receipt), spend

    def approve(self, result: Result, by: str, facts: Iterable[str] | None = None) -> None:
        """A person has looked and accepted. Applies to this exact payment and these exact
        problems, and only to facts that hold a payment: a stopped payment needs a changed
        payment, not a yes. Pay again afterwards: every other check runs again then."""
        d = result.decision
        if d.verdict != "hold":
            raise PayError("not_held", "Only a held payment can be approved")
        if by == result.intent.agent:
            raise PayError("self_approval", "An agent cannot approve its own payment")
        chosen = {f.about for f in d.findings} if facts is None else set(facts)
        yes = [f for f in d.findings
               if f.result == "waived" or (f.result in PROBLEMS and f.about in chosen)]  # fmt: skip
        self.store.approve(
            Approval(d.intent_digest, tuple(sorted({f.about for f in yes})), by, self.now(),
                     tuple(sorted({f.key for f in yes}))))  # fmt: skip

    def pay(self, intent: Intent) -> Result:
        if self.rail is None:
            raise PayError("no_rail", "Give Scrumple a rail to pay with")
        r, spend = self._check(intent)
        if self.mode == "enforce" and not r.decision.approved:
            return self._done(r)
        # a rail forgets idempotency keys in time, so a retry asks before it pays
        o = self._status(intent.id) if spend is None or not spend.fresh else None
        if o is None or o.status == "failed":
            try:
                o = self.rail.pay(intent)
            except Exception as e:
                # the money may have moved: ask, and keep the reservation until someone knows
                o = self._status(intent.id) or Outcome(
                    intent.id, "unknown", code=type(e).__name__, at=self.now())  # fmt: skip
        found = differences(intent, o)
        if spend is not None:
            self._move(o, spend)
        return self._done(
            Result(intent, r.decision, r.receipt, o, found, self._record(o, found)), again=True
        )

    def settle(self, o: Outcome) -> Receipt:
        """Record the rail's word and sign it. Call it again when an unknown payment is
        resolved, a card authorization is captured or money comes back."""
        spend = self.store.get(o.intent)
        if spend is None:
            raise PayError("unknown_intent", "Nothing was reserved for this payment")
        self._move(o, spend)
        return self._record(o, differences(spend, o))

    def void(self, intent_id: str) -> Receipt:
        """Give back the budget of an approved payment that was never sent. With a rail, the
        rail is asked first. Without one this trusts the caller, and `reconcile` finds a lie."""
        seen = self._status(intent_id) if self.rail is not None else None
        if seen is not None and seen.status not in ("failed", "voided"):
            raise PayError("already_sent", f"The rail says {seen.status}, so it cannot be voided")
        return self.settle(Outcome(intent_id, "voided", at=self.now()))

    def refund(self, intent_id: str, amount_minor: int | None = None) -> Outcome:
        """Ask the rail to return money: all that is left, or part. The budget gets it back
        once the rail says `refunded`. Repeating a refund that timed out is safe."""
        s = self.store.get(intent_id)
        if self.rail is None or s is None or s.state != "spent":
            raise PayError("nothing_to_refund", "No money is known to have moved for this payment")
        amount = s.net_minor if amount_minor is None else amount_minor
        if not 1 <= amount <= s.net_minor:
            raise PayError("refund_amount", f"Between 1 and {s.net_minor} can still be refunded")
        try:
            # the key names this refund by what had come back before it, so a retry repeats it
            o = self.rail.refund(intent_id, amount, f"{intent_id}:refund:{s.refunded_minor}")
        except Exception as e:
            return Outcome(intent_id, "unknown", code=type(e).__name__, at=self.now())
        if o.status == "refunded":
            self.settle(o)
        return o

    def _status(self, intent_id: str) -> Outcome | None:
        assert self.rail is not None
        try:
            return self.rail.status(intent_id)
        except Exception as e:
            return Outcome(intent_id, "unknown", code=type(e).__name__, at=self.now())

    def _move(self, o: Outcome, s: Spend) -> None:
        if o.status == "succeeded":
            same = o.currency in ("", s.currency)
            # an amount in another currency cannot be counted here; `differences` reports it
            amount = o.amount_minor if same else s.approved_minor
            self.store.commit(o.intent, amount, self.now())
        elif o.status == "refunded":
            self.store.refund(o.intent, o.amount_minor)
        elif o.status in ("failed", "voided"):
            self.store.release(o.intent)

    def _record(self, o: Outcome, found: tuple[Difference, ...]) -> Receipt:
        """Sign an outcome, once: hearing the same thing again returns the same receipt."""
        past = self.store.receipts(o.intent)
        decision = next((r.digest for r in reversed(past) if r.body["schema"] == SCHEMA), None)
        last = next((r for r in reversed(past) if r.body["schema"] == OUTCOME), None)

        def make(seq: int, prev: str) -> Receipt:
            return self.signer.sign(outcome_body(
                o, found, decision=decision, tenant=self.tenant, seq=seq, prev=prev))  # fmt: skip

        if last is not None:
            shown = outcome_body(o, found, decision=None, tenant="", seq=0, prev="")
            if last.body["outcome"] == shown["outcome"]:
                return last
        return self.store.append(make)

    def _done(self, r: Result, again: bool = False) -> Result:
        if self.on_result is not None and (again or not r.decision.approved):
            self.on_result(r)
        return r


def differences(approved: Intent | Spend, o: Outcome) -> tuple[Difference, ...]:
    """Where what the rail did is not what was decided."""
    if o.status not in ("succeeded", "authorized"):
        return ()
    a = approved
    want, name = (a.approved_minor, a.intent) if isinstance(a, Spend) else (a.amount_minor, a.id)
    got, ref = o.currency or a.currency, o.rail_ref or ""
    out = []
    if got != a.currency:
        out.append(Difference("wrong_currency", f"The rail used {got}, not {a.currency}",
                              name, ref, o.amount_minor, got))  # fmt: skip
    elif o.amount_minor != want:
        out.append(Difference(
            "more_than_approved" if o.amount_minor > want else "less_than_approved",
            f"The rail took {money(o.amount_minor, got, a.scale)}; "
            f"the decision was for {money(want, a.currency, a.scale)}",
            name, ref, o.amount_minor - want, got))  # fmt: skip
    if o.account is not None and a.account is not None and o.account != a.account:
        out.append(Difference("wrong_account", "The money went to a different account",
                              name, ref, o.amount_minor, got))  # fmt: skip
    return tuple(out)
