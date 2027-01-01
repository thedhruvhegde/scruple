"""After the decision: what the rail said, what the bank shows, and where they differ.

The agent reports outcomes, and an agent may be wrong or hostile. So its word can use up
budget and never return it: otherwise it could pay, say it failed, and pay again. Budget comes
back when the bank feed shows money coming back, or when a person releases it. Every link
from a bank line to a payment also passes through the agent's hands (our id, the reference,
the rail's reference), so a small line may not shrink a large payment either. It is reported
as a difference."""

from __future__ import annotations

from collections.abc import Iterable, Sequence
from dataclasses import replace
from fractions import Fraction
from math import ceil, floor
from typing import Any

from scruple.pay import (
    BankEntry,
    Difference,
    Outcome,
    PayError,
    Receipt,
    differences,
    digest,
    parse,
    plain,
    reconcile,
)
from scruple.pay.decide import places
from scruple.pay.receipt import outcome_body
from scruple.pay.state import reference_key

from .core import Core, emit, need, refuse_cards
from .facts import every, link, linked, unexplained
from .model import Body, Caller, Doc, Tx

MOVED = ("succeeded", "authorized")
SKEW_MS = 30_000  # how late a payment provider may still accept a receipt (`check.check`)


class Bank(Core):
    def outcome(self, who: Caller, id: str, o: Outcome) -> dict[str, Any]:
        """What the rail said, as the agent tells it. Signed into the chain with `said_by`."""
        refuse_cards(o)
        if o.intent != id:
            raise PayError("id_mismatch", "The outcome names a different payment")
        if o.amount_minor < 0:
            raise PayError("bad_input", "amount_minor cannot be below zero")
        with self.db.begin(who.tenant) as tx:
            a = need(tx, "authorization", id)
            if a.body["by"] != who.subject:
                raise PayError("wrong_agent", "Another agent asked for this payment")
            return self._told(tx, a, replace(o, raw={}), "agent", who.subject)

    def void(self, who: Caller, id: str) -> dict[str, Any]:
        """The agent says it never sent the payment. The budget waits for a `release`."""
        return self.outcome(who, id, Outcome(id, "voided", at=self.now()))

    def release(self, who: Caller, id: str, note: str = "") -> dict[str, Any]:
        """A person has checked that no money moved, and gives the budget back. Refused while
        the approval could still be used."""
        refuse_cards(note)
        with self.db.begin(who.tenant) as tx:
            a, spend, now = need(tx, "authorization", id), tx.get(id), self.now()
            if who.subject.casefold() == a.body["by"].casefold():
                raise PayError("self_approval", "Whoever asked for a payment cannot release it")
            if spend is None or spend.state == "released":
                raise PayError("nothing_held", "No budget is set aside for this payment")
            if a.state == "approved" and now < a.body["decision"]["expires_at"] + SKEW_MS:
                raise PayError("still_valid", "The approval can still be used. Release it after "
                               "it expires")  # fmt: skip
            tx.release(id)
            body = {**a.body, "told": False, "released": {"by": who.subject, "note": note}}
            a = self._keep(tx, a.state, body, now)
            return self._told(tx, a, Outcome(id, "voided", at=now), "principal", who.subject)

    def bank_entries(self, who: Caller, entries: Sequence[Body]) -> dict[str, Any]:
        """Lines of a bank or card feed. A line counts once, whatever is sent again."""
        lines = [parse(BankEntry, e) for e in entries]
        refuse_cards(*lines)
        with self.db.begin(who.tenant) as tx:
            now, touched, new = self.now(), dict[str, None](), 0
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
                self._file(tx, e, payment, who.subject, now)
                if payment:
                    touched[payment] = None
            # a feed that stopped last month cannot show that yesterday's payment is missing
            seen = tx.doc("cursor", "bank")
            last = max([e.at for e in lines] + [seen.body["at"] if seen else 0])
            if seen is None or last > seen.body["at"]:
                tx.put("cursor", "bank", {"at": last}, at=now, by=who.subject)
            found = [d for id in touched for d in self._compare(tx, id, now)]
            return {"new": new, "known": len(lines) - new, "payments": list(touched),
                    "differences": len(found)}  # fmt: skip

    def differences(self, who: Caller, *, after: int = 0, limit: int = 100) -> dict[str, Any]:
        """What nobody has explained yet. One closes by itself when a later line explains it."""
        with self.db.begin(who.tenant, write=False) as tx:
            docs = tx.docs("difference", state="open", after=after, limit=limit)
            return {"items": [{**d.body, "id": d.id, "at": d.at} for d in docs],
                    "next": docs[-1].seq if len(docs) == limit else None}  # fmt: skip

    def tick(self, tenant: str) -> int:
        """Housekeeping: close holds nobody answered, and look for payments the agent
        reported that the bank never showed. Returns how many changed."""
        with self.db.begin(tenant) as tx:
            now, changed = self.now(), 0
            for h in list(every(tx, "hold", state="open")):
                if now >= h.body["expires_at"]:
                    self._close(tx, h, "expired", now)
                    changed += 1
            for w in list(every(tx, "link", state="waits")):
                changed += bool(self._compare(tx, w.ref, now))
            return changed

    # --- inside a transaction ------------------------------------------------------

    def _told(self, tx: Tx, a: Doc, o: Outcome, source: str, by: str) -> dict[str, Any]:
        now, spend = self.now(), tx.get(a.id)
        o = replace(o, at=min(o.at or now, now))  # a date in the future would hide a payment
        if spend is not None:
            found = differences(spend, o)
        elif o.status in MOVED:
            text = f"Money moved for a payment that was {a.state}"
            found = (Difference("not_approved", text, a.id, o.rail_ref or "", o.amount_minor,
                                o.currency),)  # fmt: skip
        else:
            found = ()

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
        self._wait(tx, a.id, o.status in ("succeeded", "refunded"), now)
        self._differences(tx, a.id, found, now, close=False)
        answer = self._answer(tx, a, now)
        emit(tx, "outcome.recorded", r.digest, answer, now)
        if o.rail_ref:
            link(tx, f"rail:{o.rail_ref}", a.id, now)
            late = [need(tx, "bank_entry", e) for e in linked(tx, f"line:{o.rail_ref}")]
            for e in late:  # the bank spoke first, and nobody could explain the line then
                self._file(tx, parse(BankEntry, e.body), a.id, e.by, now)
            if late:
                self._compare(tx, a.id, now)
        return answer

    def _payment(self, tx: Tx, e: BankEntry) -> str | None:
        """The payment a bank line belongs to, by our id, the rail's reference, or the invoice."""
        if e.intent and tx.doc("authorization", e.intent):
            return e.intent
        if e.rail_ref and (known := linked(tx, f"rail:{e.rail_ref}")):
            return known[0]
        if not e.reference:
            return None

        def fit(a: Doc) -> tuple[bool, bool, bool]:
            same = e.amount_minor < 0 or a.body["intent"]["amount_minor"] == e.amount_minor
            return a.state == "approved", same, not tx.docs("bank_entry", ref=a.id, limit=1)

        found = [a for a in every(tx, "authorization", ref=reference_key(e.reference))
                 if e.payee in (None, a.body["intent"]["payee"])]  # fmt: skip
        return max(found, key=fit).id if found else None

    def _file(self, tx: Tx, e: BankEntry, payment: str | None, by: str, now: int) -> None:
        tx.put("bank_entry", e.id, plain(e), at=now, by=by, ref=payment or unexplained(e))
        if e.rail_ref:  # the agent may still tell us which payment this reference belongs to
            link(tx, f"line:{e.rail_ref}", e.id, now, on=payment is None)
        alone = () if payment else self._reconcile(tx, (), [e])
        self._differences(tx, f"line:{e.id}", alone, now)

    def _wait(self, tx: Tx, id: str, waits: bool, now: int) -> None:
        old = tx.doc("link", f"waits:{id}")
        if waits != (old is not None and old.state == "waits"):
            tx.put("link", f"waits:{id}", {"to": id}, at=now, by="service",
                   state="waits" if waits else "done", ref=id)  # fmt: skip

    def _compare(self, tx: Tx, id: str, now: int) -> tuple[Difference, ...]:
        """Set one payment against every bank line about it, and count what really moved."""
        lines = [parse(BankEntry, d.body) for d in every(tx, "bank_entry", ref=id)]
        entries = [replace(e, intent=id) for e in lines if e.status == "posted"]
        found = self._reconcile(tx, tx.receipts(id), entries)
        spend, outcome = tx.get(id), need(tx, "authorization", id).body.get("outcome") or {}
        if spend is not None:
            # the bank counts in the currency's usual units, the payment perhaps in finer ones
            finer = places(spend.currency, spend.scale) - places(spend.currency)
            ours = [e.amount_minor * Fraction(10) ** finer for e in entries
                    if e.currency == spend.currency]  # fmt: skip
            out, back = ceil(sum(n for n in ours if n > 0)), floor(-sum(n for n in ours if n < 0))
            if out > spend.amount_minor or (out and spend.state != "spent"):
                tx.commit(id, max(out, spend.amount_minor), now)
            # a return of money nobody saw leave would free budget that may still be used
            if back > spend.refunded_minor and (out or spend.state == "spent"):
                tx.refund(id, back)
            if out:
                link(tx, "paid", spend.payee, max(e.at for e in entries), latest=True)
        sign = -1 if outcome.get("status") == "refunded" else 1
        missing = {d.kind for d in found} & {"not_charged", "refund_missing"}
        if missing or any(e.amount_minor * sign > 0 for e in entries):
            self._wait(tx, id, False, now)
        self._differences(tx, id, found, now)
        return found

    def _reconcile(
        self, tx: Tx, receipts: Iterable[Receipt], entries: Sequence[BankEntry]
    ) -> tuple[Difference, ...]:
        """`now` is how far the bank feed has come, not what the clock says."""
        seen = tx.doc("cursor", "bank")
        return reconcile(receipts, entries, now=seen.body["at"] if seen else 0)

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
