"""UCP, the Universal Commerce Protocol: a checkout as the seller's server returns it, and
the `signals` slot where other parties leave signed statements.

Source: https://github.com/Universal-Commerce-Protocol/ucp, schemas of version 2026-08-25,
read in January 2027. The checkout itself is unsigned; an AP2 signature inside it is not
checked here."""

from __future__ import annotations

import re
from collections.abc import Mapping
from typing import Any

from ..pay import Line
from . import wire
from .model import Ask, ConnectError, Reading, heard_from, intent_for

VERSION = "2026-08-25"
_ADDS, _TAKES = ("subtotal", "fulfillment", "tax", "fee"), ("discount", "items_discount")
_DOMAIN = re.compile(r"[a-z][a-z0-9-]*(\.[a-z0-9][a-z0-9_-]*)+")

EXAMPLE: dict[str, Any] = {
    "ucp": {"version": VERSION, "payment_handlers": {}},
    "id": "chk_7",
    "status": "ready_for_complete",
    "currency": "USD",
    "line_items": [
        {
            "id": "li_1",
            "item": {"id": "chair-oak", "title": "Oak chair", "price": 2100},
            "quantity": 2,
            "totals": [{"type": "subtotal", "amount": 4200}, {"type": "total", "amount": 4200}],
        }
    ],
    "totals": [{"type": "subtotal", "amount": 4200}, {"type": "total", "amount": 4200}],
    "links": [{"type": "terms_of_service", "url": "https://shop.example/terms"}],
    "continue_url": "https://shop.example/checkout/chk_7",
    "expires_at": "2027-01-01T00:05:00Z",
}


def read(data: bytes | str | Mapping[str, Any], ask: Ask) -> Reading:
    """A checkout that is ready to pay. A UCP checkout does not name its seller, so set
    `Ask.host`; without it we take the name from `continue_url` and hold the payment."""
    msg = wire.load(data)
    if wire.table(msg, "ucp").get("version") != VERSION:
        raise ConnectError("version", f"Only UCP version {VERSION} is read here")
    if msg.get("status") != "ready_for_complete":
        raise ConnectError("not_ready", "The checkout is not ready to pay",
                           "Finish it with the seller first")  # fmt: skip
    if "expires_at" in msg:
        wire.in_time(ask.now, until=wire.instant(msg["expires_at"]))
    payee = (ask.host or wire.host(wire.text(msg, "continue_url", limit=2048))).lower()
    rows = wire.rows(msg, "line_items", limit=200)
    # parts of a bundle repeat what their parent line already charges for
    items = [x for x in rows if x.get("parent_id") is None]
    bundles, parts = [x.get("id") for x in items], len(rows) - len(items)
    if any(x.get("parent_id") not in [None, *bundles] for x in rows):
        raise ConnectError("bad_field", "An item says it is part of a bundle that is not there")
    lines = tuple(_line(x) for x in items)
    subtotal, total, kinds = _totals(msg)
    if subtotal != sum(x.quantity * (x.unit_minor or 0) for x in lines):
        raise ConnectError("cart_total", "The items do not add up to the subtotal")
    intent = intent_for(
        ask, amount_minor=total, currency=wire.currency(msg.get("currency")), payee=payee,
        rail="card", reference=wire.text(msg, "id"), lines=lines,
        plan="recurring" if any(_renews(x) for x in items) else "once",
        extras=("fee",) if "fee" in kinds else (),
    )  # fmt: skip
    notes = ["The checkout does not say which rail pays; we assume a card"]
    if parts:
        notes.append(f"The seller lists {parts} parts of a bundle, which were not compared")
    return Reading("ucp", VERSION, intent, heard_from(ask, payee), {"checkout": str(msg["id"])},
                   tuple(notes))  # fmt: skip


def signals(data: bytes | str | Mapping[str, Any]) -> Mapping[str, dict[str, Any]]:
    """Statements left by other parties, by the domain name they claim. Nothing is verified:
    check the signature with a key you already trust, never one the signal points to."""
    found = wire.load(data).get("signals") or {}
    if not isinstance(found, dict) or not all(_DOMAIN.fullmatch(k) for k in found):
        raise ConnectError("bad_field", "signals must be an object keyed by domain name")
    return {k: v for k, v in found.items() if isinstance(v, dict)}


def _line(row: dict[str, Any]) -> Line:
    item, count = wire.table(row, "item"), row.get("quantity")
    unit = item.get("quantity_unit")
    if unit is not None and not (
        isinstance(unit, dict) and unit.get("unit") == "C62" and unit.get("scale", 0) == 0
    ):
        raise ConnectError("unsupported_unit", "An item is sold by weight, length or time",
                           "Only whole items can be compared")  # fmt: skip
    if type(count) is not int or not 1 <= count <= 1_000_000:
        raise ConnectError("bad_field", "quantity must be a whole number of at least 1")
    return Line(wire.text(item, "id"), count, wire.minor(item.get("price")))


def _renews(row: dict[str, Any]) -> bool:
    """A chosen way of buying counts as one-time only when the seller lists it as such."""
    chosen = row.get("selected_purchase_option_id")
    if chosen is None:
        return False
    options = [o for o in wire.rows(row, "purchase_options") if o.get("id") == chosen]
    return len(options) != 1 or "schedules" in options[0]


def _totals(msg: dict[str, Any]) -> tuple[int, int, list[str]]:
    subtotal = total = extra = 0
    kinds: list[str] = []
    for row in wire.rows(msg, "totals", limit=100):
        kind, raw = row.get("type"), row.get("amount")
        if kind == "total":
            total = wire.minor(raw)
        elif kind == "subtotal":
            subtotal = wire.minor(raw)
        elif kind in _ADDS:
            extra += wire.minor(raw)
        elif kind in _TAKES and type(raw) is int:
            extra -= wire.minor(-raw)
        else:
            raise ConnectError("unknown_total", "The checkout has a charge we do not understand")
        kinds.append(str(kind))
    if kinds.count("total") != 1 or kinds.count("subtotal") != 1 or subtotal + extra != total:
        raise ConnectError("cart_total", "The charges do not add up to the total")
    return subtotal, total, kinds
