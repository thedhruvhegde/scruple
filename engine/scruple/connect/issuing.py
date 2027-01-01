"""Cards you issue to agents: the card network asks before the money moves, and waits about
two seconds. Stripe Issuing's request and our answer.

    try:
        reply = answer(pay, read_stripe(body, ask))
    except ConnectError:
        reply = {"approved": False}

Approving is not a cap. A shop can still capture more than was approved, and some captures
skip this question, so compare the card feed afterwards.

Sources: https://docs.stripe.com/issuing/controls/real-time-authorizations and
https://docs.stripe.com/issuing/purchases/authorizations, January 2027."""

from __future__ import annotations

import logging
import re
import threading
from collections.abc import Mapping
from dataclasses import replace
from typing import Any

from ..pay import Intent, PayError, Result, Scrumple, Store, digest, parse
from ..pay.receipt import SCHEMA
from . import wire
from .model import Ask, ConnectError, Reading, intent_for, next_try
from .stripe import amount

EXAMPLE: dict[str, Any] = {  # the part of Stripe's event that we read
    "type": "issuing_authorization.request",
    "data": {
        "object": {
            "id": "iauth_7",
            "object": "issuing.authorization",
            "amount": 0,
            "approved": False,
            "currency": "usd",
            "status": "pending",
            "card": {"id": "ic_agent", "last4": "8693"},
            "merchant_data": {
                "name": "SHOP EXAMPLE",
                "network_id": "1234567890",
                "category_code": "5712",
            },
            "pending_request": {
                "amount": 4200,
                "currency": "usd",
                "merchant_amount": 4200,
                "merchant_currency": "usd",
            },
        }
    },
}
MAX_WAITING = 32  # slow checks at once, for each `Scrumple`
_log = logging.getLogger("scrumple.issuing")


def read_stripe(data: bytes | str | Mapping[str, Any], ask: Ask) -> Reading:
    """An `issuing_authorization.request` event. Check it with `stripe.verify_signature`
    first. Map the merchant's network id to your own name for them in `Ask.payees`.

    A request for more on an authorization that was already answered is refused: it carries
    the same id as the first, and would be counted once."""
    msg = wire.load(data, skip=frozenset({"network_id"}))  # often 15 digits
    if msg.get("type") != "issuing_authorization.request":
        raise ConnectError("wrong_event", "This is not a request to approve a card payment")
    auth = wire.table(wire.table(msg, "data"), "object")
    want, shop = wire.table(auth, "pending_request"), wire.table(auth, "merchant_data")
    if type(auth.get("amount")) is not int or auth["amount"] != 0:
        raise ConnectError("incremental", "The shop asks for more on a payment it already has")
    minor, currency = amount(want.get("amount"), want.get("currency"))
    name, category = shop.get("name") or "", shop.get("category_code")
    if not isinstance(name, str) or len(name) > 256:
        raise ConnectError("bad_field", "name must be text")
    if category is not None and not (
        isinstance(category, str) and re.fullmatch("[0-9]{4}", category)
    ):
        raise ConnectError("bad_field", "category_code must be four digits")
    id, seller = wire.text(auth, "id", limit=128), wire.text(shop, "network_id", limit=64)
    intent = intent_for(
        ask, amount_minor=minor, currency=currency, rail="card",
        # the printed name is chosen by the shop, so it never decides who is being paid
        payee=ask.payees.get(seller, f"mid{seller}"),
        method=wire.text(wire.table(auth, "card"), "id", limit=128),
        reference=id, category=category, purpose=name,
        # a second charge for the same debt is then a different payment with a used id
        facts={"authorization": id},
    )  # fmt: skip
    return Reading("stripe_issuing", "1", intent, ids={"authorization": id}, notes=(
        "The card network does not say what is being bought",
        "The shop can still capture more than was approved"))  # fmt: skip


def answer(pay: Scrumple, reading: Reading, *, deadline_ms: int = 1500) -> dict[str, Any]:
    """What to send back to the card network, always in time. In `watch` mode it is always yes.

    A hold is a no, because the network does not wait for a person. When `Ask.reference` named
    the debt, a person can `pay.approve` the held result, and the shop's next try for the same
    amount goes through. Without it the next try is a new debt, and is held again.

    `settle` with the id in `scrumple_payment`: a later try for one debt has an id of its own.
    If our yes comes too late it was never used, so its budget is given back. Every no that is
    not a decision is logged with its code to `scrumple.issuing`."""
    watching = pay.mode == "watch"
    no = {"approved": watching}
    # kept on the payer's own object, so one payer's slow records cannot refuse another's cards
    slots = vars(pay).setdefault("_issuing_slots", threading.BoundedSemaphore(MAX_WAITING))
    if not slots.acquire(blocking=False):
        _log.warning("not checked: %d slow checks are waiting", MAX_WAITING)
        return no  # do not queue behind them
    lock, done = threading.Lock(), threading.Event()
    found: list[Result] = []
    late = False

    def check() -> None:
        try:
            intent = next_try(pay.store, reading.intent)
            _carry_yes(pay.store, intent)
            r = pay.authorize(intent, reading.terms)
            with lock:
                found.append(r)
                missed = late
            if missed and not watching and r.decision.approved and _times_approved(pay, r) == 1:
                pay.void(r.intent.id)  # no other answer used this approval
        except Exception as e:  # no decision is a no; the budget stays reserved
            _log.warning("not decided: %s", e.code if isinstance(e, PayError) else type(e).__name__)
        finally:
            slots.release()
            done.set()

    threading.Thread(target=check, name="scrumple-issuing", daemon=True).start()
    done.wait(deadline_ms / 1000)
    with lock:
        late = not found
        if late or not (watching or found[0].decision.approved):
            if not done.is_set():
                _log.warning("not decided: too slow")
            return no
        return {"approved": True, "metadata": {
            "scrumple_receipt": found[0].receipt.digest,
            "scrumple_payment": found[0].intent.id}}  # fmt: skip


def _times_approved(pay: Scrumple, r: Result) -> int:
    past = (x.body.get("decision") for x in pay.store.receipts(r.intent.id)
            if x.body["schema"] == SCHEMA)  # fmt: skip
    return sum(d["verdict"] == "approve" and d["intent_digest"] == r.decision.intent_digest
               for d in past if d)  # fmt: skip


def _carry_yes(store: Store, intent: Intent) -> None:
    """A person's yes to an earlier authorization of this same payment counts for this one.
    It works once: the store ties the payment's id to the first authorization it approves."""
    for r in reversed(store.receipts(intent.id)):
        if r.body["schema"] != SCHEMA:
            continue
        old = parse(Intent, r.body["intent"])
        yes = store.approval(r.body["decision"]["intent_digest"])
        if yes and old.bound() == replace(intent, facts=old.facts).bound():
            return store.approve(replace(yes, intent_digest=digest(intent.bound())))
