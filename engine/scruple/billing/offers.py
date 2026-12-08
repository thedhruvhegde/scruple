"""Invoice a fixed-fee offer (audit, red-team pack, environment sample) to a customer.

    scrumple billing offer invoice --offer audit --customer cus_... --amount-usd 12000 \\
        --reference Q-2026-014 [--invoice [--finalize]] [--dry-run]

One invoice item on the offer's catalogue product (`price_data`, so the amount is the
quoted one), in USD, with the offer and the quote reference in its metadata. The
amount must be inside the offer's range (`scruple.billing.catalog.OFFERS`). Without
`--invoice` the item waits for the customer's next invoice (a subscriber's next
renewal); with it, a draft invoice (`send_invoice`, due in 30 days) is created for
the item alone, and `--finalize` finalizes it so Stripe sends it.

Idempotent per reference: every request's `Idempotency-Key` is derived from the
offer, customer, amount and reference, so running the same command twice within
Stripe's 24-hour window creates nothing new.
"""

from __future__ import annotations

import hashlib
import re
from dataclasses import dataclass, field
from typing import Any

from scruple.billing.catalog import CURRENCY, OFFERS, OfferSpec
from scruple.billing.stripe import BillingError, StripeBillingClient, encode_form

_CUSTOMER = re.compile(r"^cus_[A-Za-z0-9]{1,250}$")
_REFERENCE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.:/-]{0,99}$")
DAYS_UNTIL_DUE = 30


@dataclass
class OfferInvoice:
    offer: str
    customer: str
    amount_cents: int
    reference: str
    description: str
    dry_run: bool
    steps: list[str] = field(default_factory=list)
    invoice_item_id: str | None = None
    invoice_id: str | None = None
    invoice_url: str | None = None

    def as_json(self) -> dict[str, Any]:
        return dict(self.__dict__)


def _key(step: str, *parts: object) -> str:
    raw = "|".join(str(p) for p in (step, *parts)).encode()
    return "scrumple-offer-" + hashlib.sha256(raw).hexdigest()[:40]


def offer_spec(key: str) -> OfferSpec:
    try:
        return OFFERS[key]
    except KeyError:
        raise BillingError(f"unknown offer {key!r}; choose from {', '.join(OFFERS)}") from None


def invoice_offer(
    client: StripeBillingClient | None,
    *,
    offer: str,
    customer: str,
    amount_usd: int,
    reference: str,
    description: str | None = None,
    invoice: bool = False,
    finalize: bool = False,
    dry_run: bool = False,
) -> OfferInvoice:
    spec = offer_spec(offer)
    try:
        spec.check_amount(amount_usd)
    except ValueError as e:
        raise BillingError(str(e)) from None
    if not _CUSTOMER.match(customer):
        raise BillingError("customer must be a Stripe customer id (cus_...)")
    if not _REFERENCE.match(reference):
        raise BillingError("reference must be a short quote or PO id (letters, digits, _.:/-)")
    if finalize and not invoice:
        raise BillingError("--finalize needs --invoice")
    cents = amount_usd * 100
    text = description or f"{spec.name} (fixed fee, ref {reference})"
    if len(text) > 500:
        raise BillingError("description is over 500 characters")
    out = OfferInvoice(spec.key, customer, cents, reference, text, dry_run)
    meta = {"offer": spec.key, "reference": reference}
    ident = (spec.key, customer, cents, reference)
    if invoice:
        out.steps.append(f"create draft invoice for {customer} (send_invoice, {DAYS_UNTIL_DUE}d)")
    out.steps.append(f"create invoice item ${amount_usd:,} on {spec.product}")
    if finalize:
        out.steps.append("finalize the invoice (Stripe sends it)")
    if dry_run:
        return out
    if client is None:
        raise BillingError("a Stripe client is needed unless dry_run")
    if invoice:
        inv = client.request(
            "POST",
            "/v1/invoices",
            encode_form(
                {
                    "customer": customer,
                    "collection_method": "send_invoice",
                    "days_until_due": DAYS_UNTIL_DUE,
                    "pending_invoice_items_behavior": "exclude",
                    "description": text,
                    "metadata": meta,
                }
            ),
            idempotency_key=_key("invoice", *ident),
        )
        out.invoice_id = str(inv["id"])
    item = client.request(
        "POST",
        "/v1/invoiceitems",
        encode_form(
            {
                "customer": customer,
                "invoice": out.invoice_id,
                "price_data": {
                    "currency": CURRENCY,
                    "product": spec.product,
                    "unit_amount": cents,
                },
                "quantity": 1,
                "description": text,
                "metadata": meta,
            }
        ),
        idempotency_key=_key("item", *ident),
    )
    out.invoice_item_id = str(item["id"])
    if finalize and out.invoice_id is not None:
        done = client.request(
            "POST",
            f"/v1/invoices/{out.invoice_id}/finalize",
            idempotency_key=_key("finalize", *ident),
        )
        url = done.get("hosted_invoice_url")
        out.invoice_url = url if isinstance(url, str) else None
    return out


__all__ = ["OfferInvoice", "invoice_offer", "offer_spec"]
