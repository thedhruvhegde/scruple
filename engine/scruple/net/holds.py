"""Held payments, and the people who answer them.

A yes covers the problems a person saw on one exact payment. The payment is then decided again
on that day's facts, in the same transaction, so a yes can never pass something they did not
see. Nobody answers for a payment they asked for, and nobody counts twice."""

from __future__ import annotations

import secrets
from collections.abc import Iterable
from typing import Any, Literal

from scruple.integrations.signing import SignatureError
from scruple.pay import Decision, Intent, PayError, parse
from scruple.pay.client import PROBLEMS, Result

from .core import Core, name, need, refuse_cards
from .model import Caller, Doc, Tx


def _open(h: Doc, now: int) -> Doc:
    if h.state != "open":
        raise PayError("hold_closed", f"This hold was already closed: {h.state}")
    if now >= h.body["expires_at"]:
        raise PayError("hold_expired", "Nobody answered in time. The agent has to ask again")
    return h


class Holds(Core):
    def holds(
        self, who: Caller, *, state: str = "open", after: int = 0, limit: int = 100
    ) -> dict[str, Any]:
        with self.db.begin(who.tenant, write=False) as tx:
            # a hold runs out by itself: until `tick` notices, it is stored as open
            stored = None if state == "expired" else state
            now, docs = self.now(), tx.docs("hold", state=stored, after=after, limit=limit)
            items = [self._hold(tx, h, now) for h in docs]
            return {"items": [h for h in items if h["state"] == state],
                    "next": docs[-1].seq if len(docs) == limit else None}  # fmt: skip

    def hold(self, who: Caller, id: str) -> dict[str, Any]:
        with self.db.begin(who.tenant, write=False) as tx:
            return self._hold(tx, need(tx, "hold", id), self.now())

    def approve(
        self, who: Caller, id: str, facts: Iterable[str] | None = None, note: str = ""
    ) -> dict[str, Any]:
        """Accept the problems named in `facts`, or all of them. `state` in the answer is
        `approved` when the agent may now pay, `open` when a second person is needed, and
        `overtaken` when something else has gone wrong since."""
        with self.db.begin(who.tenant) as tx:
            return self._answered(tx, who.subject, id, "approve", facts, note)

    def reject(self, who: Caller, id: str, note: str = "") -> dict[str, Any]:
        """Final for this payment: the agent gets `stopped` from now on."""
        with self.db.begin(who.tenant) as tx:
            return self._answered(tx, who.subject, id, "reject", None, note)

    def link(self, who: Caller, id: str, approver: str) -> str:
        """A token for one named person and one hold, which works once. Whoever holds the
        token answers as that person, so send it only to them."""
        if self.links is None:
            raise PayError("links_off", "This service has no key for approval links")
        with self.db.begin(who.tenant, write=False) as tx:
            h = _open(need(tx, "hold", id), self.now())
            self._may_answer(tx, h, approver)
            return self.links.mint({
                "tenant": who.tenant, "hold": id, "approver": approver, "made_by": who.subject,
                "expires_at": h.body["expires_at"], "nonce": secrets.token_urlsafe(12),
            })  # fmt: skip

    def open_link(self, token: str) -> dict[str, Any]:
        """What the page behind a link shows. Changes nothing."""
        c = self._claims(token)
        with self.db.begin(c["tenant"], write=False) as tx:
            h = _open(need(tx, "hold", c["hold"]), self.now())
            return {**self._hold(tx, h, self.now()), "tenant": c["tenant"],
                    "approver": c["approver"]}  # fmt: skip

    def use_link(
        self, token: str, action: Literal["approve", "reject"], note: str = ""
    ) -> dict[str, Any]:
        c, mine = self._claims(token), secrets.token_hex(8)
        with self.db.begin(c["tenant"]) as tx:
            if tx.once("link", c["nonce"], mine, self.now()) != mine:
                raise PayError("link_used", "This link was already used")
            return self._answered(tx, c["approver"], c["hold"], action, None, note, c["made_by"])

    def _claims(self, token: str) -> dict[str, Any]:
        if self.links is None:
            raise PayError("links_off", "This service has no key for approval links")
        try:
            _, claims = self.links.verify(token)
        except SignatureError:
            raise PayError("bad_link", "This link is not valid") from None
        if "hold" not in claims or "nonce" not in claims:  # signed for another page
            raise PayError("bad_link", "This link is not valid")
        return claims

    def _may_answer(self, tx: Tx, h: Doc, by: str) -> Doc:
        a = need(tx, "authorization", h.ref)
        if not by.strip():
            raise PayError("bad_input", "Say who will answer this hold")
        if len(by) > 200:  # a longer name makes a link that is too long to open
            raise PayError("bad_input", "The approver's name may have at most 200 characters")
        if name(by) in {name(a.body["by"]), name(a.body["intent"]["agent"])}:
            raise PayError("self_approval", "Whoever asked for a payment cannot answer its hold")
        if name(by) in {name(v["by"]) for v in h.body["votes"]}:
            raise PayError("already_answered", "You have already approved this. It needs somebody "
                           "else too")  # fmt: skip
        return a

    def _answered(
        self,
        tx: Tx,
        by: str,
        id: str,
        action: Literal["approve", "reject"],
        facts: Iterable[str] | None,
        note: str,
        link_by: str | None = None,
    ) -> dict[str, Any]:
        refuse_cards(by, note)
        now = self.now()
        h = _open(need(tx, "hold", id), now)
        a = self._may_answer(tx, h, by)
        d = parse(Decision, h.body["decision"])
        problems = {f.about for f in d.findings if f.result in PROBLEMS}
        accepted = problems if facts is None else set(facts)
        if action == "approve" and not (accepted and accepted <= problems):
            raise PayError("bad_facts", f"Choose from: {', '.join(sorted(problems))}")
        common = set.intersection(accepted, *(set(v["facts"]) for v in h.body["votes"]))
        if action == "approve" and not common:
            raise PayError("bad_facts", "The other person accepted a different problem. Accept "
                           "the same one, or all of them")  # fmt: skip
        votes = [*h.body["votes"], {
            "by": by, "action": action, "at": now, "note": note,
            "facts": sorted(accepted) if action == "approve" else [],
            **({"link_made_by": link_by} if link_by else {}),
        }]  # fmt: skip
        h = tx.put("hold", id, {**h.body, "votes": votes}, at=now, by=by, state="open", ref=h.ref)
        if action == "reject":
            said = f"{by} turned this payment down" + (f": {note}" if note else "")
            self._ask(tx, {**a.body, "rejected": said}, now, answer="rejected")
        elif len(votes) >= self._needed(tx, a.body["intent"]):
            intent, receipt = parse(Intent, a.body["intent"]), tx.receipt(h.body["receipt"])
            assert receipt is not None
            names = " and ".join(v["by"] for v in votes)
            guard = self._guard(tx, a.body, intent, now)
            guard.approve(Result(intent, d, receipt), names, common)
            self._ask(tx, a.body, now, answer="approved")
        return self._hold(tx, need(tx, "hold", id), now)
