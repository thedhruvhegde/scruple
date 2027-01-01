"""After the decision: what the rail said, what the bank shows, and where they differ.

The agent reports outcomes, and an agent may be wrong or hostile. So its word can use up
budget and never return it: otherwise it could pay, say it failed, and pay again. Budget comes
back when the bank feed shows money coming back, or when a person releases it. The agent also
has a hand in what ties a bank line to a payment (our id, the reference, the rail's reference).
So a small line may not shrink a large payment, and money back needs a tie that the bank gave.
What does not fit is reported as a difference."""

from __future__ import annotations

from collections.abc import Iterable, Sequence
from dataclasses import replace
from fractions import Fraction
from math import ceil, floor
from typing import Any

from scruple.pay import (
    BankEntry,
    Difference,
    Intent,
    Outcome,
    PayError,
    Receipt,
    differences,
    digest,
    parse,
    plain,
    reconcile,
)
from scruple.pay.canon import BIG
from scruple.pay.decide import places
from scruple.pay.receipt import SCHEMA, outcome_body
from scruple.pay.reconcile import DAY_MS
from scruple.pay.state import TOTALS, Spend, reference_key

from .core import Core, emit, name, need, refuse_cards
from .facts import every, link, linked, unexplained
from .model import Body, Caller, Doc, Tx

MOVED = ("succeeded", "authorized")
REACHED = (*MOVED, "pending", "refunded")  # the bank had it, whatever it knows today
WAIT_MS = 5 * DAY_MS  # how long a bank may take to show a payment
PAGE = 100  # how much housekeeping one transaction does
SKEW_MS = 30_000  # how late a payment provider may still accept a receipt (`check.check`)


class Bank(Core):
    def outcome(self, who: Caller, id: str, o: Outcome, *, unsent: bool = False) -> dict[str, Any]:
        """What the rail said, as the agent tells it. Signed into the chain with `said_by`.
        `unsent`: the agent says so itself, and no rail did."""
        refuse_cards(o)
        if o.intent != id:
            raise PayError("id_mismatch", "The outcome names a different payment")
        if o.amount_minor < 0:
            raise PayError("bad_input", "amount_minor cannot be below zero")
        with self.db.begin(who.tenant) as tx:
            a = need(tx, "authorization", id)
            if a.body["by"] != who.subject:
                raise PayError("wrong_agent", "Another agent asked for this payment")
            if unsent and (a.body.get("outcome") or {}).get("status") in REACHED:
                raise PayError("already_sent", "We were told that the rail had this payment. Say "
                               "what became of it instead")  # fmt: skip
            return self._told(tx, a, replace(o, raw={}), "agent", who.subject)

    def void(self, who: Caller, id: str) -> dict[str, Any]:
        """The agent says it never sent the payment. The budget waits for a `release`."""
        return self.outcome(who, id, Outcome(id, "voided", at=self.now()), unsent=True)

    def release(self, who: Caller, id: str, note: str = "") -> dict[str, Any]:
        """A person has checked that no money moved, and gives the budget back. Refused while
        the approval could still be used."""
        refuse_cards(note)
        with self.db.begin(who.tenant) as tx:
            a, spend, now = need(tx, "authorization", id), tx.get(id), self.now()
            if name(who.subject) == name(a.body["by"]):
                raise PayError("self_approval", "Whoever asked for a payment cannot release it")
            if spend is None or spend.state == "released":
                raise PayError("nothing_held", "No budget is set aside for this payment")
            if a.state == "approved" and now < a.body["decision"]["expires_at"] + SKEW_MS:
                raise PayError("still_valid", "The approval can still be used. Release it after "
                               "it expires")  # fmt: skip
            tx.release(id)
            self._withdraw(tx, a.body["key"], who.subject, now)
            # `sent`: the agent was told yes once, so a client that can should ask the rail first
            body = {**a.body, "told": False, "sent": bool(a.body.get("told") or a.body.get("sent")),
                    "released": {"by": who.subject, "note": note}}  # fmt: skip
            a = self._keep(tx, a.state, body, now)
            return self._told(tx, a, Outcome(id, "voided", at=now), "principal", who.subject)

    def bank_entries(self, who: Caller, entries: Sequence[Body]) -> dict[str, Any]:
        """Lines of a bank or card feed. A line counts once, whatever is sent again."""
        # a charge before its refund, whatever order the page has them in
        lines = sorted((parse(BankEntry, e) for e in entries), key=lambda e: e.amount_minor < 0)
        refuse_cards(*lines)
        if early := next((e.id for e in lines if e.at < 0), None):
            raise PayError("bad_input", f"Bank entry {early} has a date before 1970")
        with self.db.begin(who.tenant) as tx:
            now, touched, new, alone = self.now(), dict[str, None](), 0, 0
            for e in lines:
                old = tx.doc("bank_entry", e.id)
                if old is not None:
                    if old.body != plain(e) and old.body["status"] != "pending":
                        text = f"Bank entry {e.id} was sent before with other contents"
                        raise PayError("entry_changed", text)
                    if old.body == plain(e):
                        continue
                new += 1
                payment = self._payment(tx, e)
                alone += self._file(tx, e, payment, who.subject, now)
                if payment:
                    touched[payment] = None
                    touched |= dict.fromkeys(self._late(tx, e.rail_ref, now))
            # a feed that stopped last month cannot show that yesterday's payment is missing,
            # and one line with a wrong date must not make it look complete
            last = max((e.at for e in lines if e.at <= now), default=0)
            if last > self._feed(tx):
                tx.put("cursor", "bank", {"at": last}, at=now, by=who.subject)
            found = [d for id in touched for d in self._compare(tx, id, now)]
            return {"new": new, "known": len(lines) - new, "payments": list(touched),
                    "differences": alone + len(found)}  # fmt: skip

    def differences(self, who: Caller, *, after: int = 0, limit: int = 100) -> dict[str, Any]:
        """What nobody has explained yet. One closes by itself when a later line explains it."""
        with self.db.begin(who.tenant, write=False) as tx:
            docs = tx.docs("difference", state="open", after=after, limit=limit)
            return {"items": [{"intent": None, **d.body, "id": d.id, "at": d.at} for d in docs],
                    "next": docs[-1].seq if len(docs) == limit else None}  # fmt: skip

    def tick(self, tenant: str) -> int:
        """Housekeeping: close holds nobody answered, and look for payments the agent
        reported that the bank never showed. Returns how many changed. It searches without the
        tenant's lock and writes a page at a time, so no payment waits for it for long."""
        now = self.now()
        with self.db.begin(tenant, write=False) as tx:
            seen = self._feed(tx) - WAIT_MS
            todo = [d for d in every(tx, "hold", state="open") if now >= d.body["expires_at"]]
            if seen >= 0:
                todo += [d for d in every(tx, "link", state="waits") if d.body["at"] <= seen]
        changed = 0
        for n in range(0, len(todo), PAGE):
            with self.db.begin(tenant) as tx:
                for d in todo[n : n + PAGE]:
                    if tx.doc(d.kind, d.id) != d:  # answered or explained in the meantime
                        continue
                    if d.kind == "hold":
                        self._close(tx, d, "expired", now)
                        changed += 1
                    else:
                        changed += bool(self._compare(tx, d.ref, now))
                        self._wait(tx, d.ref, None, now)
        return changed

    # --- inside a transaction ------------------------------------------------------

    @staticmethod
    def _feed(tx: Tx) -> int:
        """How far the bank feed has come."""
        seen = tx.doc("cursor", "bank")
        return int(seen.body["at"]) if seen else 0

    def _open(self, tx: Tx, a: Doc, now: int) -> Spend | None:
        """Money left that nobody had approved. The mandate counts it all the same, whether it
        has room or not. None: in a currency or unit that the mandate does not count in."""
        rules, intent = self._rules(tx, a.body["intent"]["mandate"]), a.body["intent"]
        try:
            return tx.reserve(rules.mandate, parse(Intent, intent), a.body["key"], now,
                              waived=TOTALS)  # fmt: skip
        except PayError:
            return None

    def _told(self, tx: Tx, a: Doc, o: Outcome, source: str, by: str) -> dict[str, Any]:
        now, spend = self.now(), tx.get(a.id)
        o = replace(o, at=min(o.at or now, now))  # a date in the future would hide a payment
        found = differences(spend, o) if spend is not None else ()
        if o.status in MOVED and not any(
            r.body["schema"] == SCHEMA and r.body["decision"]["verdict"] == "approve"
            for r in tx.receipts(a.id)
        ):
            text = f"Money moved for a payment that was {a.state}"
            found = (Difference("not_approved", text, a.id, o.rail_ref or "", o.amount_minor,
                                o.currency),)  # fmt: skip
            spend = spend or self._open(tx, a, now)

        def sign(seq: int, prev: str) -> Any:
            body = outcome_body(o, found, decision=a.body["receipt"], tenant=tx.tenant, seq=seq,
                                prev=prev)  # fmt: skip
            return self.keys.signer.sign({**body, "said_by": source})

        said = sign(0, "").body["outcome"]
        said["said_by"] = source
        if {**said, "at": 0} == {**a.body.get("outcome", {}), "at": 0}:
            return self._answer(tx, a, now)
        if spend is not None and o.status == "succeeded":
            same = o.currency in ("", spend.currency)
            tx.commit(a.id, max(spend.amount_minor, o.amount_minor if same else 0), now)
        r = tx.append(sign)
        a = self._keep(tx, a.state, {**a.body, "outcome": said, "settled": r.digest}, now)
        self._wait(tx, a.id, o.at if o.status in ("succeeded", "refunded") else None, now)
        self._differences(tx, a.id, found, now, close=False)
        if o.rail_ref:
            link(tx, f"rail:{o.rail_ref}", a.id, now)
            self._late(tx, o.rail_ref, now)
        if tx.docs("bank_entry", ref=a.id, limit=1):  # the bank spoke first
            self._compare(tx, a.id, now)
        answer = self._answer(tx, a, now)
        emit(tx, "outcome.recorded", r.digest, answer, now)
        return answer

    def _payment(self, tx: Tx, e: BankEntry) -> str | None:
        """The payment a bank line belongs to, by our id, the rail's reference, or the invoice.
        Money back is believed only from the bank: a rail reference that one of its own lines
        already tied to the payment, or the invoice and the payee's name. Otherwise a customer
        who pays our invoice 1001 would refund a supplier's invoice 1001."""
        back = e.amount_minor < 0
        if e.intent and tx.doc("authorization", e.intent):
            return e.intent
        if e.rail_ref and (known := linked(tx, f"{'sent' if back else 'rail'}:{e.rail_ref}")):
            return known[0]
        if not e.reference:
            return None

        def fit(a: Doc) -> tuple[bool, bool, bool]:
            same = back or a.body["intent"]["amount_minor"] == e.amount_minor
            return a.state == "approved", same, back == bool(
                tx.docs("bank_entry", ref=a.id, limit=1))  # fmt: skip

        anyone = e.payee is None and not back
        found = [a for a in every(tx, "authorization", ref=reference_key(e.reference))
                 if anyone or e.payee == a.body["intent"]["payee"]]  # fmt: skip
        return max(found, key=fit).id if found else None

    def _late(self, tx: Tx, rail_ref: str | None, now: int) -> list[str]:
        """Lines with this reference that nobody could explain when they came, and now we can.
        Returns their payments."""
        docs = [need(tx, "bank_entry", id) for id in linked(tx, f"line:{rail_ref}")]
        out = []
        for d in sorted(docs, key=lambda d: bool(d.body["amount_minor"] < 0)):
            e = parse(BankEntry, d.body)
            if payment := self._payment(tx, e):
                self._file(tx, e, payment, d.by, now)
                out.append(payment)
        return out

    def _file(self, tx: Tx, e: BankEntry, payment: str | None, by: str, now: int) -> int:
        """Keep a line under its payment. Returns 1 if nothing explains it."""
        tx.put("bank_entry", e.id, plain(e), at=now, by=by, ref=payment or unexplained(e))
        if e.rail_ref:  # the agent may still tell us which payment this reference belongs to
            link(tx, f"line:{e.rail_ref}", e.id, now, on=payment is None)
            if payment and e.amount_minor > 0:
                link(tx, f"sent:{e.rail_ref}", payment, now)
        alone = () if payment else self._reconcile(tx, (), [e])
        self._differences(tx, f"line:{e.id}", alone, now)
        return len(alone)

    def _wait(self, tx: Tx, id: str, since: int | None, now: int) -> None:
        """Wait for the bank to show what the agent reported `since`. None: no longer."""
        old, state = tx.doc("link", f"waits:{id}"), "done" if since is None else "waits"
        if (old.state if old else "done") != state or (
            old is not None and since is not None and old.body["at"] != since
        ):
            tx.put("link", f"waits:{id}", {"to": id, "at": since or 0}, at=now, by="service",
                   state=state, ref=id)  # fmt: skip

    def _compare(self, tx: Tx, id: str, now: int) -> tuple[Difference, ...]:
        """Set one payment against every bank line about it, and count what really moved."""
        lines = [parse(BankEntry, d.body) for d in every(tx, "bank_entry", ref=id)]
        entries = [replace(e, intent=id) for e in lines if e.status == "posted"]
        found = self._reconcile(tx, tx.receipts(id), entries)
        a, spend, least = need(tx, "authorization", id), tx.get(id), 0
        outcome, left = a.body.get("outcome") or {}, any(e.amount_minor > 0 for e in entries)
        if spend is None and left:
            spend = self._open(tx, a, now)
        elif spend is not None:  # it may still be on its way: a smaller charge frees nothing
            least = spend.amount_minor
        if spend is not None:
            # the bank counts in the currency's usual units, the payment perhaps in finer ones
            finer = places(spend.currency, spend.scale) - places(spend.currency)
            ours = [e.amount_minor * Fraction(10) ** finer for e in entries
                    if e.currency == spend.currency]  # fmt: skip
            # no mandate is larger than BIG, and no store has to hold more
            out = min(BIG, ceil(sum(n for n in ours if n > 0)))
            back = min(BIG, floor(-sum(n for n in ours if n < 0)))
            if out > spend.amount_minor or (left and spend.state != "spent"):
                tx.commit(id, max(out, least) or spend.amount_minor, now)
            # a return of money nobody saw leave would free budget that may still be used
            if back > spend.refunded_minor and (out or spend.state == "spent"):
                tx.refund(id, back)
            if out and a.state == "approved":  # a payee we refused to pay is not a known one
                link(tx, "paid", spend.payee, max(e.at for e in entries), latest=True)
        sign = -1 if outcome.get("status") == "refunded" else 1
        missing = {d.kind for d in found} & {"not_charged", "refund_missing"}
        if missing or any(e.amount_minor * sign > 0 for e in entries):
            self._wait(tx, id, None, now)
        self._differences(tx, id, found, now)
        return found

    def _reconcile(
        self, tx: Tx, receipts: Iterable[Receipt], entries: Sequence[BankEntry]
    ) -> tuple[Difference, ...]:
        """`now` is how far the bank feed has come, not what the clock says."""
        return reconcile(receipts, entries, now=self._feed(tx), wait_ms=WAIT_MS)

    def _differences(
        self, tx: Tx, key: str, found: Iterable[Difference], now: int, *, close: bool = True
    ) -> None:
        """Keep one document for each difference in one payment or bank line. With `close`,
        what was found before and is not in `found` has been explained."""
        here = {}
        for d in found:
            id = "diff_" + digest([key, d.kind, d.ref])[:24]
            here[id], old = plain(d), tx.doc("difference", id)
            if old is None or old.state != "open" or old.body != here[id]:
                tx.put("difference", id, here[id], at=now, by="service", state="open", ref=key)
                emit(tx, "difference.found", digest([id, here[id]]), {**here[id], "id": id}, now)
        for old in list(every(tx, "difference", state="open", ref=key)) if close else ():
            if old.id not in here:
                tx.put("difference", old.id, old.body, at=now, by="service", state="closed",
                       ref=key)  # fmt: skip
