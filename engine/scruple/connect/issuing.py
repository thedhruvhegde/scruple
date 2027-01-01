"""Cards you issue to agents: the card network asks before the money moves, and waits about
two seconds. Stripe Issuing's request, and a plain shape of our own for any other issuer.

Approving is not a cap. A shop can still capture more than was approved, and some captures
skip this question, so compare the card feed afterwards.

Source: https://docs.stripe.com/issuing/controls/real-time-authorizations, January 2027."""

from __future__ import annotations

import re
import threading
from collections.abc import Mapping
from typing import Any

from ..pay import Result, Scrumple
from . import wire
from .model import Ask, ConnectError, Reading, intent_for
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
CARD_EXAMPLE: dict[str, Any] = {
    "id": "auth_7",
    "card": "card_agent",  # your token for the card, never its number
    "amount_minor": 4200,
    "currency": "USD",
    "merchant": "1234567890",  # the merchant number from the network, not the printed name
    "merchant_name": "SHOP EXAMPLE",
    "category": "5712",
}
_MERCHANT = frozenset({"network_id", "merchant"})  # often 15 digits
MAX_WAITING = 32
_slots = threading.BoundedSemaphore(MAX_WAITING)


def read_stripe(data: bytes | str | Mapping[str, Any], ask: Ask) -> Reading:
    """An `issuing_authorization.request` event. Check it with `stripe.verify_signature`
    first. Map the merchant's network id to your own name for them in `Ask.payees`."""
    msg = wire.load(data, skip=_MERCHANT)
    if msg.get("type") != "issuing_authorization.request":
        raise ConnectError("wrong_event", "This is not a request to approve a card payment")
    auth = wire.table(wire.table(msg, "data"), "object")
    want, shop = wire.table(auth, "pending_request"), wire.table(auth, "merchant_data")
    minor, currency = amount(want.get("amount"), want.get("currency"))
    return _reading("stripe_issuing", ask, {
        "id": auth.get("id"), "card": wire.table(auth, "card").get("id"),
        "amount_minor": minor, "currency": currency, "merchant": shop.get("network_id"),
        "merchant_name": shop.get("name"), "category": shop.get("category_code"),
    })  # fmt: skip


def read_card(data: bytes | str | Mapping[str, Any], ask: Ask) -> Reading:
    """`CARD_EXAMPLE` is the whole format. Name and category may be left out."""
    msg = wire.load(data, skip=_MERCHANT)
    if set(msg) - set(CARD_EXAMPLE):
        raise ConnectError("unknown_field", "The message has a field we do not know",
                           "Send only the fields in CARD_EXAMPLE")  # fmt: skip
    return _reading("card", ask, msg)


def _reading(protocol: str, ask: Ask, m: Mapping[str, Any]) -> Reading:
    auth, shop = wire.text(m, "id", limit=128), wire.text(m, "merchant", limit=64)
    name, category = m.get("merchant_name") or "", m.get("category")
    if not isinstance(name, str) or len(name) > 256:
        raise ConnectError("bad_field", "merchant_name must be text")
    if category is not None and not (
        isinstance(category, str) and re.fullmatch("[0-9]{4}", category)
    ):
        raise ConnectError("bad_field", "category must be four digits")
    intent = intent_for(
        ask, amount_minor=wire.minor(m.get("amount_minor")),
        currency=wire.currency(m.get("currency")), rail="card",
        # the printed name is chosen by the shop, so it never decides who is being paid
        payee=ask.payees.get(shop, f"mid{shop}"), method=wire.text(m, "card", limit=128),
        reference=auth, category=category, purpose=name,
        # a second charge for the same debt is then a different payment with a used id
        facts={"authorization": auth},
    )  # fmt: skip
    return Reading(protocol, "1", intent, ids={"authorization": auth}, notes=(
        "The card network does not say what is being bought",
        "The shop can still capture more than was approved"))  # fmt: skip


def answer(pay: Scrumple, reading: Reading, *, deadline_ms: int = 1500) -> dict[str, Any]:
    """What to send back to the card network, always in time. A hold is a no: the network does
    not wait for a person, who can approve it for the next try. If our yes comes too late it
    was never used, so its budget is given back. In `watch` mode every answer is a yes."""
    watching = pay.mode == "watch"
    no = {"approved": watching}
    if not _slots.acquire(blocking=False):
        return no  # too many slow checks already; do not queue behind them
    lock, done = threading.Lock(), threading.Event()
    found: list[Result] = []
    late = False

    def check() -> None:
        try:
            r = pay.authorize(reading.intent, reading.terms)
            with lock:
                found.append(r)
                missed = late
            # one receipt means no other answer used this approval
            if missed and not watching and r.decision.approved and len(
                pay.store.receipts(r.intent.id)) == 1:  # fmt: skip
                pay.void(r.intent.id)
        except Exception:  # noqa: S110 (no decision is a no; the budget stays reserved)
            pass
        finally:
            _slots.release()
            done.set()

    threading.Thread(target=check, name="scrumple-issuing", daemon=True).start()
    done.wait(deadline_ms / 1000)
    with lock:
        late = not found
        if late or not (watching or found[0].decision.approved):
            return no
        return {"approved": True, "metadata": {"scrumple_receipt": found[0].receipt.digest}}
