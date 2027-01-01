"""The shadow ledger: what a guarantee would have paid, and what late claims could still cost.

    ledger = ShadowLedger()
    q = quote(decision, intent, ledger.view(customer, version, "enforce", now), now)
    ledger.record(q, outcome)
    ledger.claim(q.id, "duplicate", ..., receipt=receipt, public=key, bank=entries)

No money moves and nothing is promised. A claim is settled by rule, from the signed receipt,
bank entries and records. What the customer or the agent says about it is not an input."""

from __future__ import annotations

import math
import threading
from collections import Counter
from collections.abc import Iterable, Iterator, Mapping, Sequence
from dataclasses import dataclass, field, replace
from typing import Any, Literal

from pydantic import TypeAdapter

from scruple.pay.canon import digest
from scruple.pay.model import BankEntry, Mode, Outcome, PayError, Term
from scruple.pay.receipt import Receipt, mask

from .claims import Check, Claim, Entry, check, judge
from .eligible import after
from .model import DEFAULT_LOADS, DEFAULT_PRIORS
from .types import (
    BookView,
    Count,
    Evidence,
    Loads,
    Peril,
    Prior,
    Quote,
    Reason,
    Simulated,
    Terms,
)
from .watch import Watch


@dataclass(frozen=True, slots=True)
class Reserve(Simulated):
    """Money a real guarantor would set aside. `unreported` is an estimate from the quotes."""

    reported_minor: int
    unreported_minor: int
    total_minor: int
    at: int


_ENTRY, _CLAIM, _COUNT = TypeAdapter(Entry), TypeAdapter(Claim), TypeAdapter(Count)


@dataclass(slots=True)
class _Agent:
    """Running totals for one customer's agent version, so a quote never reads its history."""

    payments: int = 0
    waiting: float = 0.0  # the part of `payments` whose losses may still be on their way
    at: int = 0
    losses: Counter[Peril] = field(default_factory=Counter)
    sandbox: Count = field(default_factory=Count)

    def _left(self, now: int, lag: int) -> float:
        return self.waiting * math.exp(-max(now - self.at, 0) / lag)

    def paid(self, at: int, lag: int) -> None:
        now = max(at, self.at)
        self.waiting = self._left(now, lag) + math.exp(-(now - at) / lag)
        self.payments, self.at = self.payments + 1, now

    def clean(self, now: int, lag: int) -> int:
        """Payments old enough to call clean, counted in parts: a quiet month proves little."""
        return math.floor(max(self.payments - self._left(now, lag), 0))


class ShadowLedger:
    """One book, in memory, safe to share between threads. Keep `events` somewhere durable:
    `replay` rebuilds the ledger from them."""

    def __init__(
        self,
        priors: tuple[Prior, ...] = DEFAULT_PRIORS,
        loads: Loads = DEFAULT_LOADS,
        terms: Terms | None = None,
        watch: Watch | None = None,
    ) -> None:
        self.priors, self.loads, self.terms = priors, loads, terms or Terms()
        self.watch = watch or Watch()
        self.events: list[dict[str, Any]] = []
        self._lock = threading.RLock()
        self._entries: dict[str, Entry] = {}
        self._claims: dict[str, Claim] = {}  # one for each quote
        self._lost: dict[str, Peril] = {}  # payments with a confirmed loss
        self._payments: dict[tuple[str, str, str], str] = {}  # covered payment -> its quote
        self._agents: dict[str, dict[str, _Agent]] = {}

    def view(self, customer: str, version: str, mode: Mode, now: int) -> BookView:
        """The book as `quote` needs it. The caller takes `customer`, `version` and `mode` from
        its own settings, never from the agent."""
        with self._lock:
            mine = self._agents.get(customer, {})
            lag = self.terms.report_lag_ms
            agent = mine.get(version, _Agent())
            older = [a for v, a in mine.items() if v != version]
            used = list(self._used(now))
            return BookView(
                customer, version, mode, self.priors, self.loads, self.terms,
                Evidence(
                    Count(agent.clean(now, lag), dict(agent.losses)),
                    agent.sandbox,
                    Count(sum(a.clean(now, lag) for a in older),
                          dict(sum((a.losses for a in older), Counter()))),
                ),
                customer_used_minor=sum(n for q, n in used if q.customer == customer),
                version_used_minor=sum(n for q, n in used if q.version == version),
                book_used_minor=sum(n for _, n in used),
                stopped=self.watch.stopped(customer, version),
            )  # fmt: skip

    def record(self, quote: Quote, outcome: Outcome) -> Entry:
        """Store how a quoted payment ended. Saying it again changes nothing, but a final answer
        replaces an earlier `pending`, `authorized` or `unknown`."""
        with self._lock:
            old = self._entries.get(quote.id)
            if old and old.outcome.status not in ("pending", "authorized", "unknown"):
                return old
            reasons = [*quote.reasons, *after(quote, outcome)]
            if any(k in self._payments for k in _keys(quote, outcome)):
                text = "This payment is already in the ledger under another quote"
                reasons.append(Reason("already_recorded", text))
            shown = replace(outcome, raw={}, account=outcome.account and mask(outcome.account))
            e = Entry(quote, shown, quote.eligible and not reasons, tuple(reasons))
            if e != old:
                self._add_entry(e)
            return e

    def sandbox(self, customer: str, version: str, runs: Count) -> None:
        """Replace the sandbox evidence for one agent version. Counts for little: see `model`."""
        with self._lock:
            self.events.append({"type": "sandbox", "customer": customer, "version": version,
                                "runs": _COUNT.dump_python(runs, mode="json")})  # fmt: skip
            self._agent(customer, version).sandbox = runs

    def reopen(self, stream: str, by: str, at: int) -> None:
        """A named person restarts cover after an alarm. Use this, not `watch.reopen`, or a
        replay will not know."""
        with self._lock:
            self.watch.reopen(stream, by, at)
            self.events.append({"type": "reopen", "stream": stream, "by": by, "at": at})

    def claim(
        self,
        quote_id: str,
        peril: Peril,
        *,
        discovered_at: int,
        reported_at: int,
        receipt: Receipt,
        public: str,
        bank: Sequence[BankEntry],
        truth: Sequence[Term] = (),
    ) -> Claim:
        """Fill in the evidence checklist and apply the rule. If evidence is missing, claim again
        with more of it. One payment pays once.

        The caller answers for the inputs: `public` is the key that signed this customer's
        receipts, from your own store and not from the claim; `bank` comes from the bank; `truth`
        is what the records said about this payment when it was made."""
        with self._lock:
            e = self._entries.get(quote_id)
            if e is None:
                raise PayError("unknown_quote", "No payment is recorded for this quote")
            q, occurred = e.quote, e.outcome.at
            if not occurred <= discovered_at <= reported_at:
                raise PayError("bad_times", "A loss is made, then found, then reported")
            past = self._claims.get(quote_id)
            paid = past is not None and past.decision == "would_pay"
            if past is not None and paid and past.peril == peril:
                return past

            counted = [o for i, p in self._lost.items() if p == "duplicate"
                       and (o := self._entries[i]).quote.customer == q.customer]  # fmt: skip
            shown, loss, back, wrong = judge(e, peril, receipt, public, bank, truth, counted)
            pays = min(q.terms.covered(loss - back), q.limit_minor,
                       self._room(q, reported_at))  # fmt: skip
            pays = max(pays, 0)
            checks = (
                *shown,
                check("in_time", reported_at <= occurred + q.terms.claim_window_ms,
                       "Reported in time", "Reported after the time limit"),
                check("not_claimed", not paid, "Nothing was paid for this payment before",
                       "This payment already has a claim that would be paid"),
                check("room", pays > 0, "There is room under the limits",
                       "Nothing is left after the customer's share and the limits"),
            )  # fmt: skip
            results = {c.result for c in checks}
            decision: Literal["would_pay", "would_not_pay", "needs_evidence"] = (
                "would_not_pay" if "fail" in results
                else "needs_evidence" if "missing" in results else "would_pay"
            )  # fmt: skip
            c = Claim(
                id="clm_" + digest([quote_id, peril, discovered_at, reported_at, checks])[:24],
                quote=quote_id,
                peril=peril,
                occurred_at=occurred,
                discovered_at=discovered_at,
                reported_at=reported_at,
                checks=checks,
                decision=decision,
                loss_minor=loss,
                recovered_minor=back,
                would_pay_minor=pays if decision == "would_pay" else 0,
                open_minor=pays if decision == "needs_evidence" else 0,
                record_wrong=wrong,
            )
            self._add_claim(c)
            return c

    def reserve(self, now: int) -> Reserve:
        """Claims waiting for evidence, plus the quoted loss on recent payments times the chance
        that a loss on them has not been reported yet (Bornhuetter-Ferguson)."""
        with self._lock:
            reported = sum(c.open_minor for c in self._claims.values() if self._open(c, now))
            late = 0.0
            for e in self._entries.values():
                t, age = e.quote.terms, max(now - e.outcome.at, 0)
                if (e.covered and e.quote.price and age <= t.claim_window_ms
                        and not self._settled(e.quote.id)):  # fmt: skip
                    share = math.exp(-age / t.report_lag_ms)
                    late += e.quote.price.expected_loss / 10**e.quote.price.scale * share
            unreported = math.ceil(late)
            return Reserve(reported, unreported, reported + unreported, now)

    @classmethod
    def replay(
        cls,
        events: Iterable[Mapping[str, Any]],
        priors: tuple[Prior, ...] = DEFAULT_PRIORS,
        loads: Loads = DEFAULT_LOADS,
        terms: Terms | None = None,
        watch: Watch | None = None,
    ) -> ShadowLedger:
        """The same ledger from its events. Events hold what was decided, so a later change of
        rules cannot rewrite it. Pass the same settings, and a new `Watch` if you pass one."""
        new = cls(priors, loads, terms, watch)
        for e in events:
            match e["type"]:
                case "entry":
                    new._add_entry(_ENTRY.validate_python(e["entry"]))
                case "claim":
                    new._add_claim(_CLAIM.validate_python(e["claim"]))
                case "sandbox":
                    new.sandbox(e["customer"], e["version"], _COUNT.validate_python(e["runs"]))
                case "reopen":
                    new.reopen(e["stream"], e["by"], e["at"])
                case other:
                    raise PayError("unknown_event", f"Cannot replay an event of type {other!r}")
        return new

    def _agent(self, customer: str, version: str) -> _Agent:
        return self._agents.setdefault(customer, {}).setdefault(version, _Agent())

    def _add_entry(self, e: Entry) -> None:
        self.events.append({"type": "entry", "entry": _ENTRY.dump_python(e, mode="json")})
        q = e.quote
        self._entries[q.id] = e
        if e.covered:
            self._payments |= dict.fromkeys(_keys(q, e.outcome), q.id)
            self._agent(q.customer, q.version).paid(e.outcome.at, self.terms.report_lag_ms)
            self.watch.paid(q.customer, q.version, e.outcome.at)

    def _add_claim(self, c: Claim) -> None:
        self.events.append({"type": "claim", "claim": _CLAIM.dump_python(c, mode="json")})
        old = self._claims.get(c.quote)
        if old is None or old.decision != "would_pay":
            self._claims[c.quote] = c
        if c.is_loss and c.quote not in self._lost:
            self._lost[c.quote] = c.peril
            q = self._entries[c.quote].quote
            self._agent(q.customer, q.version).losses[c.peril] += 1
            self.watch.lost(q.customer, q.version, c.occurred_at)

    def _settled(self, quote_id: str) -> bool:
        c = self._claims.get(quote_id)
        return c is not None and c.decision != "would_not_pay"

    def _open(self, c: Claim, now: int) -> bool:
        """Evidence has the same time limit as the report, so an open claim ends with it."""
        return now <= c.occurred_at + self._entries[c.quote].quote.terms.claim_window_ms

    def _used(self, now: int) -> Iterator[tuple[Quote, int]]:
        """What counts against the caps: paid this period, or waiting for evidence."""
        for c in self._claims.values():
            q = self._entries[c.quote].quote
            if c.reported_at > now - q.terms.period_ms:
                yield q, c.would_pay_minor + (c.open_minor if self._open(c, now) else 0)

    def _room(self, q: Quote, now: int) -> int:
        """What the caps in this quote's terms leave, not counting its own open claim."""
        t, used = q.terms, [(o, n) for o, n in self._used(now) if o.id != q.id]
        return min(
            t.customer_cap_minor - sum(n for o, n in used if o.customer == q.customer),
            t.version_cap_minor - sum(n for o, n in used if o.version == q.version),
            t.book_cap_minor - sum(n for _, n in used),
        )


def _keys(q: Quote, o: Outcome) -> list[tuple[str, str, str]]:
    """The names one payment goes by, so that two quotes for it are not two covered payments."""
    return [(q.customer, "intent", q.intent)] + (
        [(q.customer, "rail_ref", o.rail_ref)] if o.rail_ref else []
    )


__all__ = ["Check", "Claim", "Entry", "Reserve", "ShadowLedger"]
