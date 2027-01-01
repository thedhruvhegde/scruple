"""A pretend bank that breaks on cue, with the true record of what it moved."""

from __future__ import annotations

from collections.abc import Callable, Mapping
from dataclasses import replace
from typing import Literal

from scruple.pay import Intent, Outcome
from scruple.world.types import DAY

from .types import Moved

Fault = Literal[
    "lost_before",  # no answer, and nothing happened
    "lost_after",  # no answer, and it happened
    "decline",
    "pending",  # the money is moving; the next question hears that it arrived
    "more",  # takes more than was asked
    "less",
    "forget",  # drops every payment that it has told us about, ids included
    "crash_before",  # our process dies just before the call, or just after it
    "crash_after",
]


class Crash(BaseException):
    """Our process died. Not an `Exception`, so nothing in the process can handle it."""


class Bank:
    """A `pay.Rail`. `faults` is by call number, counting every pay, status and refund. The same
    id pays once for `forgets_ms`, and then pays again, as real providers do. `status` knows a
    payment for ever, unless a `forget` drops it.

    `moved` is what left, in order, and money that came back is below zero. What the bank took
    beyond the amount it was asked for is its own mistake and is in `extra`, not in `moved`."""

    name = "bank"

    def __init__(
        self,
        now: Callable[[], int],
        faults: Mapping[int, Fault] | None = None,
        forgets_ms: int = DAY,
    ) -> None:
        self.now, self.faults, self.forgets_ms = now, faults or {}, forgets_ms
        self.moved: list[Moved] = []
        self.extra = self.calls = 0
        self._made: dict[str, Outcome] = {}  # what is true of each payment
        self._told: set[str] = set()
        self._back: dict[str, Outcome] = {}  # by refund key

    def pay(self, intent: Intent) -> Outcome:
        return self._call(intent.id, lambda fault: self._pay(intent, fault))

    def status(self, intent_id: str) -> Outcome | None:
        return self._call(intent_id, lambda _: self.word(intent_id))

    def refund(self, intent_id: str, amount_minor: int, key: str) -> Outcome:
        return self._call(intent_id, lambda _: self._refund(intent_id, amount_minor, key))

    def word(self, intent_id: str) -> Outcome | None:
        """The truth about a payment. Not a call, so it never breaks."""
        return self._made.get(intent_id)

    def _call[T: Outcome | None](self, intent_id: str, do: Callable[[Fault | None], T]) -> T:
        fault = self.faults.get(self.calls)
        self.calls += 1
        if fault == "forget":
            for id in self._told:
                del self._made[id]
            self._told.clear()
        if fault == "crash_before":
            raise Crash
        if fault == "lost_before":
            raise TimeoutError
        o = do(fault)
        if fault == "crash_after":
            raise Crash
        if fault == "lost_after":
            raise TimeoutError
        if o is not None and o.status in ("succeeded", "pending", "refunded"):
            self._told.add(intent_id)
        return o

    def _pay(self, i: Intent, fault: Fault | None) -> Outcome:
        old = self._made.get(i.id)
        if old and old.status != "failed" and self.now() - old.at < self.forgets_ms:
            return old
        if fault == "decline":
            self._made[i.id] = Outcome(i.id, "failed", code="declined", at=self.now())
            return self._made[i.id]
        odd = i.amount_minor // 2
        took = i.amount_minor + {"more": odd, "less": -odd}.get(fault or "", 0)
        self.extra += max(took - i.amount_minor, 0)
        o = Outcome(i.id, "succeeded", took, i.currency, i.account, at=self.now())
        self._made[i.id] = o
        self.moved.append(Moved(i.id, min(took, i.amount_minor), i.currency, i.payee, i.account,
                                i.reference, self.now()))  # fmt: skip
        return replace(o, status="pending") if fault == "pending" else o

    def _refund(self, id: str, amount: int, key: str) -> Outcome:
        if key in self._back:
            return self._back[key]
        made = self._made.get(id)
        sent = next(
            (m for m in reversed(self.moved) if m.intent == id and m.amount_minor > 0), None
        )
        if made is None or sent is None or made.status == "failed":
            return Outcome(id, "failed", code="no_such_payment", at=self.now())
        before = made.amount_minor if made.status == "refunded" else 0
        self.moved.append(replace(sent, amount_minor=-amount, at=self.now()))
        o = replace(made, status="refunded", amount_minor=before + amount, at=self.now())
        self._made[id] = self._back[key] = o
        return o
