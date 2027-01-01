"""`Scrumple`: the one call an agent makes instead of calling a payment provider.

    pay = Scrumple(mandate, rail=rail, facts=[vendor_master, orders])
    result = pay.pay(Intent(...))       # checks, pays once, reconciles, returns a receipt

Modes: `watch` records what it would have done and lets the payment through; `enforce`
acts on the verdict. The sandbox and production use the same class with a different rail.
"""

from __future__ import annotations

import logging
import threading
import time
from collections.abc import Callable, Iterable, Iterator, Sequence
from contextlib import contextmanager
from dataclasses import dataclass, field, replace
from typing import get_args

from .canon import BIG, card_number, digest, parse, plain
from .decide import OWNER, decide, mandate_terms, money, owed, places
from .model import (
    Decision,
    Difference,
    Facts,
    Intent,
    Kind,
    Mandate,
    Mode,
    Outcome,
    PayError,
    Policy,
    Rail,
    Term,
)
from .receipt import OUTCOME, SCHEMA, Receipt, Signer, body_for, mask, outcome_body
from .state import SCALE, TOTALS, Approval, Held, MemoryStore, Spend, Store, units

PROBLEMS = ("fail", "conflict", "missing")
log = logging.getLogger("scrumple")


def clock() -> int:
    return time.time_ns() // 1_000_000


@dataclass(frozen=True, slots=True)
class Result:
    """What happened to one payment: the decision, its receipt, and the rail's answer.

    `fresh`: this call set the money aside, so nobody has sent it yet. If you send money
    yourself after `authorize`, send it only when this is true. When it is false an earlier
    call had this payment first: ask your bank what became of it."""

    intent: Intent
    decision: Decision
    receipt: Receipt
    outcome: Outcome | None = None
    differences: tuple[Difference, ...] = ()  # what the rail did that was not decided
    settled: Receipt | None = None  # the second receipt, for the outcome
    fresh: bool = False

    @property
    def paid(self) -> bool:
        return self.outcome is not None and self.outcome.status in ("succeeded", "authorized")


class Turns:
    """One call at a time for each payment, within this process."""

    def __init__(self) -> None:
        self._busy, self._turn = set[str](), threading.Condition()

    @contextmanager
    def take(self, intent_id: str) -> Iterator[None]:
        with self._turn:
            self._turn.wait_for(lambda: intent_id not in self._busy)
            self._busy.add(intent_id)
        try:
            yield
        finally:
            with self._turn:
                self._busy.discard(intent_id)
                self._turn.notify_all()


class AtRail:
    """Paying through a rail at most once. `Scrumple` and `RemoteScrumple` share it."""

    rail: Rail | None
    mode: Mode
    now: Callable[[], int]
    on_result: Callable[[Result], None] | None

    def __post_init__(self) -> None:
        if self.mode not in get_args(Mode):
            raise PayError("bad_mode", "The mode is watch or enforce")

    def _at_most_once(
        self, i: Intent, *, allowed: bool, fresh: bool, state: Held | None,
        told: Callable[[], Outcome | None],
    ) -> Outcome | None:  # fmt: skip
        """What became of this payment, sent now if it is `allowed` and nobody has sent it.
        `state` is what the budget holds for it, and `told` gives the last word we have."""
        assert self.rail is not None
        rail, o, sent = self.rail, None, self._usual(i)
        if (allowed or state) and not fresh:
            # a rail forgets idempotency keys in time, so a retry asks before it pays
            o = self._status(i.id, i)
            lost = o is None or o.status in ("failed", "voided", "unknown")
            if state and (o is None or (lost and state == "spent")):
                o = told() or o  # the rail has forgotten it, and we have not
        if allowed and (o is None or o.status == "failed"):
            o = self._hear(i.id, lambda: rail.pay(sent), i)
            o = o or Outcome(i.id, "unknown", at=self.now())
            if o.status == "unknown":
                # the money may have moved: ask, and keep the budget until someone knows
                later = self._status(i.id, i)
                o = later if later is not None and later.status != "unknown" else o
        return o

    def _finer(self, i: Intent | Spend | None) -> int:
        """How many more decimals this payment counts in than the rail does. A rail that reads
        `Intent.scale` says so with `scales = True`. Any other gets the currency's usual units:
        it would read 0.5000 as 50.00."""
        if i is None or i.scale is None or getattr(self.rail, "scales", False):
            return 0
        return i.scale - places(i.currency)

    def _usual(self, i: Intent) -> Intent:
        """The payment as the rail reads it. Refused before any budget is set aside when it
        has a part too small for the rail."""
        if (n := self._finer(i)) == 0:
            return i
        amount, rest = divmod(i.amount_minor * 10 ** max(-n, 0), 10 ** max(n, 0))
        if rest:
            raise PayError("amount_too_fine", "This rail does not say that it reads `scale`, and "
                           "the amount is finer than its currency's smallest unit")  # fmt: skip
        lines = tuple(replace(x, unit_minor=None) for x in i.lines)  # a price may not fit
        return replace(i, amount_minor=amount, scale=None, lines=lines)

    def _hear(self, intent_id: str, ask: Callable[[], Outcome | None],
              like: Intent | Spend | None = None) -> Outcome | None:  # fmt: skip
        """The rail's answer, under our id and in the units of the payment it is `like`. After
        any exception, or an answer that is not a sound `Outcome`, we do not know."""
        try:
            if (o := ask()) is None:
                return None
            o = replace(o, intent=intent_id)
            parse(Outcome, plain(replace(o, raw={})))
            n = self._finer(like)
            if n and like is not None and o.currency in ("", like.currency):
                up, down = 10 ** max(n, 0), 10 ** max(-n, 0)
                o = replace(o, amount_minor=-(-o.amount_minor * up // down))
            return o
        except Exception as e:
            return Outcome(intent_id, "unknown", code=type(e).__name__, at=self.now())

    def _status(self, intent_id: str, like: Intent | None = None) -> Outcome | None:
        assert self.rail is not None
        rail = self.rail
        return self._hear(intent_id, lambda: rail.status(intent_id), like)

    def _done(self, r: Result, again: bool = False) -> Result:
        if self.on_result is not None and (again or not r.decision.approved):
            try:
                self.on_result(r)
            except Exception:  # the money may have moved, and the caller has to hear that
                log.exception("on_result failed for payment %s", r.intent.id)
        return r


@dataclass
class Scrumple(AtRail):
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
    _turns: Turns = field(default_factory=Turns, init=False, repr=False, compare=False)

    @property
    def receipts(self) -> list[Receipt]:
        """The whole chain: one receipt per decision, one per outcome."""
        return list(self.store.receipts())

    def terms(self, intent: Intent, now: int, extra: Iterable[Term] = ()) -> tuple[Term, ...]:
        m, said = self.mandate, list(extra)
        for source in self.facts:
            try:
                see = getattr(source, "seeing", None)
                said.extend(see(intent, self.store) if see else source.terms(intent))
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
        return (*out, *said)

    def authorize(self, intent: Intent, terms: Iterable[Term] = ()) -> Result:
        """Decide, set the money aside and sign, without paying. Send the money only if the
        result is approved and `fresh`. Afterwards call `settle` with what the rail said, or
        `void` if you never paid: until then the budget stays reserved.

        Extra `terms` may come from the caller's own records. They must not come from the
        agent: it has no say over its own limits."""
        return self._done(self._check(intent, tuple(terms))[0])

    def _check(self, intent: Intent, extra: tuple[Term, ...] = ()) -> tuple[Result, Spend | None]:
        if any(t.source in OWNER for t in extra):
            raise PayError("terms_source", "Pass the owner's rules in the mandate or a Facts")
        if card_number((intent, extra)):
            raise PayError("card_number", "Never send a card number; use the rail's reference")
        if intent.amount_minor > BIG:
            raise PayError("bad_amount", "The amount is too large; use a scale with fewer decimals")
        try:
            key, spend = digest(intent.bound()), None
            intent.purpose.encode()  # the one text the receipt holds and the digest does not
        except (TypeError, ValueError):
            text = "The payment holds a fraction or broken text, which cannot be signed"
            raise PayError("bad_input", text) from None
        yes = self.store.approval(key)
        waived = frozenset(yes.problems if yes else ())
        for _ in range(5):
            now = self.now()
            terms = self.terms(intent, now, extra)
            d = decide(intent, terms, policy=self.policy, now=now, waived=waived)
            if not d.approved and self.mode == "enforce":
                break
            # watch mode counts what it lets through, room or no room
            lifted = TOTALS | {f.about for f in d.findings if f.result in PROBLEMS}
            if self.mode == "enforce":
                lifted = frozenset(f.about for f in d.findings if f.result == "waived")
                lifted &= frozenset(self.policy.hold_on)
            try:
                spend = self.store.reserve(
                    self._counting(intent), intent, key, now, owed=owed(terms), waived=lifted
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
        return Result(intent, d, receipt, fresh=spend is not None and spend.fresh), spend

    def _counting(self, i: Intent) -> Mandate:
        """The mandate to count a payment under. Watch mode may let one through in a currency
        or unit the mandate cannot add up. It is kept apart, so its bill is known as paid."""
        m = self.mandate
        if self.mode == "enforce" or units(i.currency, i.scale) == units(m.currency, m.scale):
            return m
        name = f"{m.id} in {i.currency} {places(i.currency, i.scale)}"
        return replace(m, id=name, currency=i.currency, scale=i.scale)

    def approve(self, result: Result, by: str, facts: Iterable[str] | None = None) -> None:
        """A person has looked and accepted. Applies to this exact payment and these exact
        problems, and only to facts that hold a payment: a stopped payment needs a changed
        payment, not a yes. Pay again afterwards: every other check runs again then."""
        d = result.decision
        if d.verdict != "hold":
            raise PayError("not_held", "Only a held payment can be approved")
        if not by.strip():
            raise PayError("no_approver", "Say who approves this payment")
        if by.strip().casefold() == result.intent.agent.strip().casefold():
            raise PayError("self_approval", "An agent cannot approve its own payment")
        chosen = {f.about for f in d.findings} if facts is None else set(facts)
        yes = [f for f in d.findings
               if f.result == "waived" or (f.result in PROBLEMS and f.about in chosen)]  # fmt: skip
        if not yes:
            raise PayError("nothing_approved", "None of these facts is holding the payment")
        self.store.approve(
            Approval(d.intent_digest, tuple(sorted({f.about for f in yes})), by, self.now(),
                     tuple(sorted({f.key for f in yes}))))  # fmt: skip

    def pay(self, intent: Intent) -> Result:
        """Check, pay at most once, and record what the rail said. Safe to call again with the
        same payment: a retry asks the rail first."""
        if self.rail is None:
            raise PayError("no_rail", "Give Scrumple a rail to pay with")
        self._usual(intent)
        with self._turns.take(intent.id):
            r, spend = self._check(intent)
            allowed = r.decision.approved or self.mode == "watch"
            if not allowed:  # an earlier try may have paid, and the caller has to know
                old = self.store.get(intent.id)
                if old and old.digest == r.decision.intent_digest:
                    spend = old  # also when it was voided: that may have raced the sending
            o = self._at_most_once(intent, allowed=allowed, fresh=r.fresh,
                           state=spend.state if spend else None,
                           told=lambda: self._told(spend) if spend else None)  # fmt: skip
            late = spend is not None and spend.state == "released" and not allowed
            if late and o is not None and o.status in ("failed", "voided", "unknown"):
                o = None  # it was voided and never left, so there is nothing to tell
            if o is not None:
                found = differences(spend if late and spend else intent, o)
                if spend is not None:
                    try:
                        self._move(o, spend)
                    except PayError as e:  # the rail went back on its word: `found` shows it
                        if e.code != "already_settled":
                            raise
                r = replace(r, outcome=o, differences=found, settled=self._record(o, found))
        return self._done(r, again=r.outcome is not None)

    def settle(self, o: Outcome) -> Receipt:
        """Record the rail's word and sign it. Call it again when an unknown payment is
        resolved, a card authorization is captured or money comes back."""
        spend = self.store.get(o.intent)
        if spend is not None:
            self._move(o, spend)
            return self._record(o, differences(spend, o))
        for r in reversed(self.store.receipts(o.intent)):
            if r.body.get("mode") == "watch":  # let through without room in the budget
                return self._record(o, differences(parse(Intent, r.body["intent"]), o))
        raise PayError("unknown_intent", "Nothing was reserved for this payment")

    def void(self, intent_id: str) -> Receipt:
        """Give back the budget of an approved payment that was never sent. With a rail, the
        rail is asked first, and a `pay` running in this process is waited for. Another process
        that is sending it right now cannot be seen: its budget is free until that `pay`
        returns. Without a rail this trusts the caller, and `reconcile` finds a lie. A lease
        is given back by its own authority: what its holder spent is not known here."""
        with self._turns.take(intent_id):
            held = self.store.get(intent_id)
            if held is not None and held.payee.startswith("lease:"):
                raise PayError("is_a_lease", "Close or reclaim the lease at its LeaseAuthority")
            seen = self._status(intent_id) if self.rail is not None else None
            if seen is not None and seen.status not in ("failed", "voided"):
                text = f"The rail says {seen.status}, so it cannot be voided"
                if seen.status == "unknown":
                    text = "The rail cannot say whether it was sent, so it cannot be voided yet"
                raise PayError("already_sent", text)
            if seen is None and held is not None and self.rail is not None and self._told(held):
                raise PayError("already_sent", "The rail had this payment before and now does not "
                               "know it. Settle it when you know what became of it")  # fmt: skip
            return self.settle(Outcome(intent_id, "voided", at=self.now()))

    def refund(self, intent_id: str, amount_minor: int | None = None) -> Outcome:
        """Ask the rail to return money: all that is left, or part. The budget gets it back
        once the rail says `refunded`. Repeating a refund that timed out is safe."""
        with self._turns.take(intent_id):
            s, rail = self.store.get(intent_id), self.rail
            if rail is None or s is None or s.state != "spent":
                raise PayError("nothing_to_refund", "We know of no money sent for this payment")
            left = s.net_minor
            amount = left if amount_minor is None else amount_minor
            if not 1 <= amount <= left:
                most = money(left, s.currency, s.scale)
                raise PayError("refund_amount", f"At most {most} can still be refunded")
            # the key names this refund by what had come back before it, so a retry repeats it
            key = f"{intent_id}:refund:{s.refunded_minor}"
            n = self._finer(s)
            asked, rest = divmod(amount * 10 ** max(-n, 0), 10 ** max(n, 0))
            if rest:
                raise PayError("amount_too_fine", "The rail cannot refund a part this small")
            o = self._hear(intent_id, lambda: rail.refund(intent_id, asked, key), s)
            if o is not None and o.status == "refunded":
                if o.amount_minor < s.refunded_minor + amount:  # not the total: see `Rail`
                    return Outcome(intent_id, "unknown", code="refund_total", at=self.now())
                self.settle(o)
            return o or Outcome(intent_id, "unknown", at=self.now())

    def _told(self, s: Spend) -> Outcome | None:
        """What we last heard, if it was that the payment had reached the rail."""
        spent = s.state == "spent"
        for r in reversed(self.store.receipts(s.intent)):
            if r.body["schema"] != OUTCOME:
                continue
            o = parse(Outcome, r.body["outcome"])
            if o.status in (("succeeded", "refunded") if spent else ("authorized", "pending")):
                return o
            if not spent:
                return None
        if not spent:
            return None
        return Outcome(s.intent, "succeeded", s.amount_minor, s.currency, s.account, at=s.at)

    def _move(self, o: Outcome, s: Spend) -> None:
        if o.status == "succeeded":
            # without an amount we can count, what was set aside stays counted; `differences`
            # reports it
            told = o.amount_minor > 0 and o.currency in ("", s.currency)
            self.store.commit(o.intent, o.amount_minor if told else s.amount_minor, self.now())
        elif o.status == "refunded":
            self.store.refund(o.intent, o.amount_minor)
        elif o.status in ("failed", "voided"):
            self.store.release(o.intent)

    def _record(self, o: Outcome, found: tuple[Difference, ...]) -> Receipt:
        """Sign an outcome, once: hearing the same thing again, at whatever time, returns the
        same receipt. A rail that gives no time gets ours: `reconcile` counts from it."""
        o = o if o.at else replace(o, at=self.now())
        past = self.store.receipts(o.intent)
        decision = next((r.digest for r in reversed(past) if r.body["schema"] == SCHEMA), None)
        last = next((r for r in reversed(past) if r.body["schema"] == OUTCOME), None)

        def make(seq: int, prev: str) -> Receipt:
            return self.signer.sign(outcome_body(
                o, found, decision=decision, tenant=self.tenant, seq=seq, prev=prev))  # fmt: skip

        if last is not None:
            shown = outcome_body(o, found, decision=None, tenant="", seq=0, prev="")
            if {**last.body["outcome"], "at": o.at} == shown["outcome"]:
                return last
        return self.store.append(make)


def differences(approved: Intent | Spend, o: Outcome) -> tuple[Difference, ...]:
    """Where what the rail did is not what was decided."""
    if o.status not in ("succeeded", "authorized"):
        return ()
    a = approved
    want, name = (a.approved_minor, a.intent) if isinstance(a, Spend) else (a.amount_minor, a.id)
    got, took = o.currency or a.currency, o.amount_minor
    out = []

    def add(kind: Kind, text: str, amount: int = took) -> None:
        # the scale is the payment's: it says nothing about another currency
        scale = a.scale if got == a.currency else None
        out.append(Difference(kind, text, name, o.rail_ref or "", amount, got, scale))

    if isinstance(a, Spend) and a.state == "released" and o.status == "succeeded":
        add("not_approved", "This payment was recorded as voided or failed, and then money moved")
    if got != a.currency:
        add("wrong_currency", f"The rail used {got}, not {a.currency}")
    elif took != want:
        kind: Kind = "more_than_approved" if took > want else "less_than_approved"
        add(kind, f"The rail took {money(took, got, a.scale)}; "
                  f"the decision was for {money(want, got, a.scale)}", took - want)  # fmt: skip
    if o.account and a.account and not same_account(o.account, a.account):
        add("wrong_account", "The money went to a different account")
    return tuple(out)


def same_account(a: str, b: str) -> bool:
    """Whether two references can be one account when either may be masked."""
    return a == b or mask(a) == b or a == mask(b)
