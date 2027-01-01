"""`Net`: the payment network as plain method calls, with no web framework in it.

    net = Net(db, keys)
    net.put_mandate(owner, Mandate(...))
    answer = net.authorize(agent, Intent(...))    # {"status": "approved", "fresh": True, ...}

Each call is one transaction for one tenant, so a crash leaves all of it or none of it. Every
answer is ready for JSON, every refusal is a `PayError` with a stable code, and no answer
holds a full account number. Who may call what is the API's business; the rules that must hold
whoever calls are here."""

from __future__ import annotations

import re
from collections.abc import Mapping
from dataclasses import replace
from typing import Any

from scruple.pay import (
    Intent,
    Mandate,
    PayError,
    Receipt,
    Speaker,
    Statement,
    Trust,
    parse,
    plain,
    verify,
)
from scruple.pay.log import HEAD_SCHEMA
from scruple.pay.receipt import thumbprint

from .bank import Bank
from .check import Payment, check
from .core import emit, need, refuse_cards
from .facts import every, save_record, save_statement, trust_of
from .holds import Holds
from .model import Body, Caller, Doc, RecordKind

__all__ = ["Net"]


class Net(Holds, Bank):
    # --- what the owner sets ---------------------------------------------------------

    def put_mandate(
        self, who: Caller, m: Mandate, *, two_over_minor: int | None = None
    ) -> dict[str, Any]:
        """A new version of what an agent may spend. The service numbers it. What was spent
        under earlier versions still counts."""
        refuse_cards(m)
        asks = m.ask_over_minor
        for bad, code, text in (
            (not re.fullmatch(r"[A-Z]{3,5}", m.currency), "bad_currency",
             "Write the currency in capitals, such as USD"),
            (min(m.per_payment_minor, m.total_minor, asks or 0, two_over_minor or 0) < 0,
             "bad_limit", "A limit cannot be below zero"),
            (m.valid_from >= m.valid_until, "bad_period", "valid_until must be after valid_from"),
            (m.period_ms is not None and m.period_ms < 1, "bad_period", "period_ms is at least 1"),
            # a second person is only ever asked for a payment that is held for a first one
            (two_over_minor is not None and (asks is None or asks > two_over_minor), "bad_limit",
             "two_over_minor needs an ask_over_minor that is not above it"),
        ):  # fmt: skip
            if bad:
                raise PayError(code, text)
        with self.db.begin(who.tenant) as tx:
            old = tx.doc("mandate", m.id)
            if old is not None and old.state == "revoked":
                raise PayError("mandate_revoked", "A revoked mandate stays revoked. Use a new id")
            before = parse(Mandate, old.body["mandate"]) if old else m
            if (m.currency, m.scale) != (before.currency, before.scale):
                raise PayError("mandate_currency", "Spending so far is counted in "
                               f"{before.currency}. Use a new id for another currency")  # fmt: skip
            m = replace(m, version=old.version if old else 1)
            body = plain({"mandate": m, "two_over_minor": two_over_minor})
            if old is None or body != old.body:
                body["mandate"]["version"] = old.version + 1 if old else 1
                old = tx.put("mandate", m.id, body, at=self.now(), by=who.subject, state="active")
            return self._mandate(old)

    def mandate(self, who: Caller, id: str) -> dict[str, Any]:
        with self.db.begin(who.tenant, write=False) as tx:
            return self._mandate(need(tx, "mandate", id))

    def revoke(self, who: Caller, id: str, note: str = "") -> dict[str, Any]:
        """From now on every payment under this mandate stops, also one that waits for a
        person. Receipts already given out stay valid until they expire, in minutes."""
        refuse_cards(note)
        with self.db.begin(who.tenant) as tx:
            doc, now = need(tx, "mandate", id), self.now()
            if doc.state != "revoked":
                doc = tx.put("mandate", id, {**doc.body, "note": note}, at=now, by=who.subject,
                             state="revoked")  # fmt: skip
                emit(tx, "mandate.revoked", id, self._mandate(doc), now)
            return self._mandate(doc)

    @staticmethod
    def _mandate(doc: Doc) -> dict[str, Any]:
        return {"two_over_minor": None, **doc.body, "id": doc.id, "state": doc.state,
                "changed_at": doc.at, "changed_by": doc.by}  # fmt: skip

    def put_record(self, who: Caller, kind: RecordKind, id: str, body: Body) -> dict[str, Any]:
        """One of the company's own records, which then decides facts about payments. Take it
        from the system that keeps it, never from what the agent or the supplier sent."""
        refuse_cards(id, body)
        with self.db.begin(who.tenant) as tx:
            doc = save_record(tx, kind, id, body, self.now(), who.subject)
            return {"kind": kind, "id": id, "version": doc.version, "at": doc.at}

    def put_trust(self, who: Caller, issuer: str, body: Body) -> dict[str, Any]:
        """Let one key speak: as which source, on which facts, for which payees or mandates.
        With no `facts` it may say nothing any more, and its old statements stop counting."""
        s = parse(Speaker, body)
        if thumbprint(s.public) != issuer:
            raise PayError("bad_issuer", "The id must be the RFC 7638 thumbprint of `public`")
        Trust((s,))  # raises if the entry makes no sense
        with self.db.begin(who.tenant) as tx:
            state = "listed" if s.facts else "removed"
            doc = tx.put("trust", issuer, plain(s), at=self.now(), by=who.subject, state=state)
            return self._trusted(doc)

    def trust(self, who: Caller) -> dict[str, Any]:
        with self.db.begin(who.tenant, write=False) as tx:
            items = [self._trusted(d) for d in every(tx, "trust", state="listed")]
            return {"items": items, "next": None}

    @staticmethod
    def _trusted(doc: Doc) -> dict[str, Any]:
        return {**doc.body, "issuer": doc.id, "state": doc.state, "changed_by": doc.by}

    # --- what others say -------------------------------------------------------------

    def statement(self, payer: str, body: Body) -> dict[str, Any]:
        """A signed statement from another company. The signature is the credential, so every
        reason to refuse a stranger gives one and the same answer."""
        s = Statement.from_dict(body)
        refuse_cards(s)
        if s.expires_at <= self.now():
            raise PayError("statement_expired", "This statement has expired. Sign a new one")
        # strangers only ever read, so they cannot keep the payer's own payments waiting
        with self.db.begin(payer, write=False) as tx:
            self._speaker(trust_of(tx), s)
        with self.db.begin(payer) as tx:
            speaker = self._speaker(trust_of(tx), s)
            doc = save_statement(tx, s, self.now())
            heard = sorted({t.about for t in s.terms} & set(speaker.facts))
            return {"id": doc.id, "subject": plain(s.subject), "counts_for": heard,
                    "expires_at": s.expires_at}  # fmt: skip

    def _speaker(self, trust: Trust, s: Statement) -> Speaker:
        try:
            return trust.check(s, self.now())
        except PayError:
            text = ("This payer does not accept this statement. Name them as its audience, and ask "
                    "them to list your key")  # fmt: skip
            raise PayError("statement_refused", text) from None

    # --- proof -----------------------------------------------------------------------

    def receipt(self, who: Caller, digest: str) -> dict[str, Any]:
        with self.db.begin(who.tenant, write=False) as tx:
            r = tx.receipt(digest)
            if r is None:
                raise PayError("not_found", "There is no receipt with this digest")
            return r.to_dict()

    def log_head(self, who: Caller) -> dict[str, Any]:
        with self.db.begin(who.tenant, write=False) as tx:
            return self.log.head(tx, self.now())

    def log_proof(self, who: Caller, digest: str) -> dict[str, Any]:
        with self.db.begin(who.tenant, write=False) as tx:
            return self.log.proof(tx, digest, self.now())

    def log_consistency(self, who: Caller, old: int) -> dict[str, Any]:
        with self.db.begin(who.tenant, write=False) as tx:
            return self.log.consistency(tx, old, self.now())

    def verify(
        self,
        receipt: Mapping[str, Any],
        intent: Intent | None = None,
        payment: Payment | None = None,
        use: str | None = None,
    ) -> dict[str, Any]:
        """Whether a receipt is ours and, given the payment about to be made, covers exactly
        that one. Unlike the offline check this also sees a mandate revoked since, and a
        payment already made. `use` is the caller's own name for its payment: the first name
        claims the receipt, and only the same name passes again. Two providers must never
        choose the same one, so a short name, such as an invoice number, is refused."""
        if (intent is None) != (payment is None) or (use and payment is None):
            raise PayError("bad_input", "Send the intent and the payment together")
        if use is not None and not 16 <= len(use) <= 200:
            raise PayError("bad_input", "use has 16 to 200 characters. Make it random, or put "
                           "your company's name in it")  # fmt: skip
        if intent is None or payment is None:
            return self._ours(receipt)
        now = self.now()
        c = check(receipt, intent, payment, self.keys.jwks(), now=now)
        reasons = list(c.reasons)
        if c.ok:
            with self.db.begin(receipt["body"]["tenant"], write=use is not None) as tx:
                spend, mandate = tx.get(intent.id), need(tx, "mandate", intent.mandate)
                if mandate.state == "revoked":
                    reasons.append("The mandate was revoked after this receipt was signed")
                if spend is None or spend.state == "released":
                    reasons.append("The budget for this payment was given back")
                a = need(tx, "authorization", intent.id)
                made = a.body.get("outcome") or (spend is not None and spend.state == "spent")
                # once it is made nobody new may claim it: "" is no name anyone can send
                if not reasons and (
                    made
                    if use is None
                    else tx.once("payment", c.key, "" if made else use, now) != use
                ):
                    reasons.append("This payment was already made or reported" if made else
                                   "This receipt was already used for another payment")  # fmt: skip
        return {"ok": not reasons, "reasons": reasons, "digest": c.digest,
                "reuse_checked": bool(c.ok and use)}  # fmt: skip

    def _ours(self, receipt: Mapping[str, Any]) -> dict[str, Any]:
        try:
            r = parse(Receipt, receipt)
            public = self.keys.public(r.kid)
            ok, name = public is not None and verify(r, public), r.digest
            ok = ok and r.body.get("schema") != HEAD_SCHEMA  # signed by the same key
        except (PayError, TypeError, ValueError, RecursionError):
            ok, name = False, ""
        return {"ok": ok, "reasons": [] if ok else ["This is not a receipt we signed"],
                "digest": name, "reuse_checked": False}  # fmt: skip
