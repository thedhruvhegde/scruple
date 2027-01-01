"""One payment decided inside one transaction: read, decide, reserve, sign, remember.

`Scrumple` makes the decision here exactly as it does in the SDK, with the transaction as its
store. This file adds what a service needs around it: who is asking, answers that repeat, and
a place to keep them."""

from __future__ import annotations

from collections.abc import Callable, Iterable
from dataclasses import dataclass, replace
from typing import Any

from scruple.integrations.signing import LinkSigner
from scruple.pay import (
    Approval,
    Intent,
    Mandate,
    PayError,
    Scrumple,
    Term,
    card_number,
    decide,
    digest,
    parse,
    plain,
)
from scruple.pay.client import clock
from scruple.pay.receipt import mask
from scruple.pay.state import reference_key

from .facts import Known, Records, Said, Statements, every, quiet
from .keys import Keyring
from .log import Log
from .model import Body, Caller, Db, Doc, Kind, Tx

SAYABLE = frozenset({"payee", "message", "agent"})
MAX_NAME = 100
MAY_HAVE_MOVED = frozenset({"succeeded", "authorized", "pending", "refunded", "unknown"})


def refuse_cards(*said: Any) -> None:
    if any(card_number(plain(x)) for x in said):
        raise PayError("card_number", "Never send a card number; use the rail's reference")


def name(subject: str) -> str:
    """One person, however they write their name."""
    return subject.strip().casefold()


def need(tx: Tx, kind: Kind, id: str) -> Doc:
    """The document, or the same answer whether it never existed or is another tenant's."""
    doc = tx.doc(kind, id)
    if doc is None:
        raise PayError("not_found", f"There is no {kind.replace('_', ' ')} with this id")
    return doc


def emit(tx: Tx, event: str, key: str, data: Body, at: int) -> None:
    """`key` names the occurrence, so one occurrence is one event however often it is told."""
    id = "evt_" + digest([event, key])[:24]
    if tx.doc("event", id) is None:
        tx.put("event", id, {"id": id, "type": event, "at": at, "data": data}, at=at, by="service")


def shown(intent: Body) -> dict[str, Any]:
    """An intent as anyone may see it again: never the full account."""
    return {**intent, **({"account": mask(intent["account"])} if intent.get("account") else {})}


@dataclass(frozen=True, slots=True)
class Rules:
    """A mandate as stored, with what only the service knows about it."""

    mandate: Mandate
    two_over_minor: int | None
    revoked: bool


class Core:
    """Every refusal is a `PayError`; the codes are listed in `docs/net/API.md`."""

    def __init__(
        self,
        db: Db,
        keys: Keyring,
        *,
        now: Callable[[], int] = clock,
        links: LinkSigner | None = None,
        hold_ttl_ms: int = 86_400_000,
    ) -> None:
        self.db, self.keys, self.now, self.links = db, keys, now, links
        self.hold_ttl_ms, self.log, self.known = hold_ttl_ms, Log(keys), Known()

    def authorize(self, who: Caller, intent: Intent, terms: Iterable[Term] = ()) -> dict[str, Any]:
        """Approve, hold or stop one payment. The caller is the agent, so its `terms` are kept
        and shown but settle nothing. Asking again with the same id is safe: `fresh` is true
        once, and only then may the money be sent without asking the rail first."""
        said = tuple(quiet(t, intent.account) for t in terms)
        said = tuple(replace(t, value=mask(str(t.value))) if t.about == "account" else t
                     for t in said)  # fmt: skip
        if intent.agent != who.subject:
            raise PayError("wrong_agent", "The payment names a different agent than this key")
        if any(t.source not in SAYABLE for t in said):
            text = "An agent's key may only pass on what a payee, a message or the agent said"
            raise PayError("terms_source", text)
        refuse_cards(intent, said)
        # our reasons repeat these two, and a person reads them: a name, not a letter
        for about, x in (("reference", intent.reference),
                         ("payee_name", intent.facts.get("payee_name"))):  # fmt: skip
            if isinstance(x, str) and not 1 <= len(x.strip()) <= len(x) <= MAX_NAME:
                raise PayError("bad_input", f"{about} has 1 to {MAX_NAME} characters")
        if intent.account:
            purpose = intent.purpose.replace(intent.account, mask(intent.account))
            intent = replace(intent, purpose=purpose)
        key = digest(intent.bound())
        with self.db.begin(who.tenant) as tx:
            now, old = self.now(), tx.doc("authorization", intent.id)
            if old is not None and old.body["key"] != key:
                raise PayError("intent_reused", "This id was used for a different payment")
            told = old is not None and bool(old.body.get("told"))
            yes = tx.approval(key)
            if yes is not None and yes.problems and now - yes.at >= self.hold_ttl_ms:
                self._withdraw(tx, key, "service", now)  # the world they said yes to is gone
            replayed = old is not None and self._stands(tx, old, now)
            if old is None or not replayed:
                # an outcome is only ever decided over after a person released the budget
                done = ("outcome", "settled", "released")
                kept = {k: v for k, v in old.body.items() if k not in done} if old else {}
                new = {"intent": plain(intent), "key": key, "by": who.subject, "terms": plain(said)}
                doc = self._ask(tx, {**kept, **new}, now, telling=True)
            else:
                doc = old
            spend = tx.get(intent.id)
            unsent = spend is not None and spend.state == "held" and not doc.body.get("outcome")
            sent = told or bool(doc.body.get("sent"))  # a released one may have left all the same
            fresh = doc.state == "approved" and not sent and unsent
            if doc is old and not told and unsent and doc.state == "approved":
                doc = self._keep(tx, doc.state, {**doc.body, "told": True}, now)
            return {**self._answer(tx, doc, now), "status": doc.state, "fresh": fresh,
                    "replayed": replayed}  # fmt: skip

    def authorization(self, who: Caller, id: str) -> dict[str, Any]:
        with self.db.begin(who.tenant, write=False) as tx:
            return self._answer(tx, need(tx, "authorization", id), self.now())

    # --- inside a transaction ------------------------------------------------------

    def _withdraw(self, tx: Tx, key: str, by: str, now: int) -> None:
        """A yes that no longer counts is replaced by one that accepts nothing."""
        tx.approve(Approval(key, (), by, now))

    def _stands(self, tx: Tx, a: Doc, now: int) -> bool:
        """Whether the stored answer is still the answer. Until the agent has heard a yes, and
        while a person is waited for, every check is made again: records change meanwhile."""
        spend = tx.get(a.id)
        if spend is not None and spend.state == "released":
            return False
        said = (a.body.get("outcome") or {}).get("status")
        if said in MAY_HAVE_MOVED or (spend is not None and spend.state == "spent"):
            return True
        if a.state == "stopped":
            return False
        held = a.state == "held"
        until = need(tx, "hold", a.body["hold"]).body if held else a.body["decision"]
        if now >= until["expires_at"]:
            return False
        if a.body.get("told") and not held:
            return not self._rules(tx, a.body["intent"]["mandate"]).revoked
        intent, yes = self._intent(a.body, now), tx.approval(a.body["key"])
        guard = self._guard(tx, a.body, intent, now)
        terms = guard.terms(intent, now, parse(tuple[Term, ...], a.body["terms"]))
        waived = frozenset(yes.problems if yes else ())
        d = decide(intent, terms, policy=guard.policy, now=now, waived=waived)
        return d.verdict == ("hold" if held else "approve")

    @staticmethod
    def _intent(body: Body, now: int) -> Intent:
        """The stored payment, dated by our clock: a contract's end is compared with it."""
        return replace(parse(Intent, body["intent"]), made_at=now)

    def _rules(self, tx: Tx, id: str) -> Rules:
        doc = need(tx, "mandate", id)
        return Rules(parse(Mandate, doc.body["mandate"]), doc.body.get("two_over_minor"),
                     doc.state == "revoked")  # fmt: skip

    def _guard(self, tx: Tx, body: Body, intent: Intent, now: int) -> Scrumple:
        rules = self._rules(tx, intent.mandate)
        owner = []
        if rules.revoked:
            text = "The mandate for this agent was revoked"
            owner.append(Term("mandate_valid", "deny", True, "policy", intent.mandate, text))
        if body.get("rejected"):
            owner.append(Term("rejected", "deny", True, "policy", body["hold"], body["rejected"]))
        lines = () if body.get("told") else every(tx, "bank_entry", ref=intent.id)
        if any(e.body["amount_minor"] > 0 and e.body["status"] != "failed" for e in lines):
            text = "The bank shows this payment already, before the agent was told to make it"
            owner.append(Term("already_paid", "deny", True, "bank", intent.id, text))
        return Scrumple(
            rules.mandate,
            facts=[Said(tuple(owner)), Records(tx, now, self.known), Statements(tx, now)],
            store=tx,
            signer=self.keys.signer,
            tenant=tx.tenant,
            now=lambda: now,
        )

    def _ask(self, tx: Tx, body: Body, now: int, *, telling: bool = False, answer: str = "") -> Doc:
        """Decide now, on today's facts, and keep the answer. `telling`: the agent is waiting
        for it. `answer`: what people said about the hold that this settles."""
        intent, said = self._intent(body, now), parse(tuple[Term, ...], body["terms"])
        r = self._guard(tx, body, intent, now).authorize(intent, said)
        d, receipt = r.decision, r.receipt.digest
        state = {"approve": "approved", "hold": "held", "stop": "stopped"}[d.verdict]
        new = {**body, "decision": plain(d), "receipt": receipt,
               "told": body.get("told", False) or (telling and d.approved)}  # fmt: skip
        old = tx.doc("hold", body["hold"]) if body.get("hold") else None
        if d.verdict == "hold":
            new["hold"] = "hold_" + d.id.removeprefix("dec_")
            tx.put("hold", new["hold"], {
                "decision": plain(d), "receipt": receipt, "votes": [], "created_at": now,
                "expires_at": now + self.hold_ttl_ms,
            }, at=now, by=body["by"], state="open", ref=intent.id)  # fmt: skip
        doc = self._keep(tx, state, new, now)
        if old is not None and old.state == "open":
            if not answer:
                answer = "expired" if now >= old.body["expires_at"] else "cleared"
            if not d.approved and answer in ("approved", "cleared"):
                answer = "overtaken"  # something else is wrong by now, so no yes can help
            self._close(tx, old, answer, now)
        emit(tx, f"authorization.{state}", receipt, self._answer(tx, doc, now), now)
        return doc

    def _keep(self, tx: Tx, state: str, body: Body, now: int) -> Doc:
        ref = body["intent"].get("reference")
        return tx.put("authorization", body["intent"]["id"], body, at=now, by=body["by"],
                      state=state, ref=reference_key(ref) if ref else "")  # fmt: skip

    def _close(self, tx: Tx, hold: Doc, state: str, now: int) -> None:
        doc = tx.put("hold", hold.id, hold.body, at=now, by="service", state=state, ref=hold.ref)
        emit(tx, "hold.resolved", hold.id, self._hold(tx, doc, now), now)

    def _answer(self, tx: Tx, a: Doc, now: int) -> dict[str, Any]:
        receipt, spend, body = tx.receipt(a.body["receipt"]), tx.get(a.id), a.body
        assert receipt is not None
        voided = (body.get("outcome") or {}).get("status") == "voided"
        paid = spend is not None and spend.state == "spent"  # whatever the agent says
        out = {
            "id": a.id,
            "status": "voided" if voided and not paid else a.state,
            "decision": body["decision"],
            "receipt": receipt.to_dict(),
            "cover": {"status": "none"},  # no price is made here yet
            # what the mandate counts for this payment: held, spent, released or none
            "budget": spend.state if spend else "none",
        }
        if a.state == "held":
            out["hold"] = self._hold(tx, need(tx, "hold", body["hold"]), now)
        if body.get("outcome"):
            settled = tx.receipt(body["settled"])
            assert settled is not None
            out |= {"outcome": body["outcome"], "settled": settled.to_dict()}
        return out

    def _hold(self, tx: Tx, h: Doc, now: int) -> dict[str, Any]:
        """What a person needs to decide. Everything in `intent` is what the agent asked for;
        `decision` says which parts somebody entitled confirmed. It is the decision that opened
        this hold, which need not be the latest one."""
        a = need(tx, "authorization", h.ref)
        i = a.body["intent"]
        payee = tx.doc("payee", i["payee"])
        same = every(tx, "authorization", ref=a.ref) if a.ref else ()
        late = h.state == "open" and now >= h.body["expires_at"]
        return {
            "id": h.id,
            "state": "expired" if late else h.state,
            "authorization": h.ref,
            "intent": shown(i),
            "payee_name": payee.body["name"] if payee else None,  # None: no record of them
            "terms": a.body["terms"],  # what the agent passed on; settles nothing
            "asked_by": a.body["by"],
            "needed": self._needed(tx, i),
            # the agent may ask again under a new id after a person said no
            "turned_down": [
                f"{x.id}: {x.body['rejected']}"
                for x in same
                if x.id != a.id
                and x.body.get("rejected")
                and x.body["intent"]["payee"] == i["payee"]
            ],
            **h.body,
        }

    def _needed(self, tx: Tx, intent: Body) -> int:
        over = self._rules(tx, intent["mandate"]).two_over_minor
        return 2 if over is not None and intent["amount_minor"] > over else 1
