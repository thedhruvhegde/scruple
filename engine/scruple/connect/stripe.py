"""Stripe: shared payment tokens, webhook signatures and how Stripe writes an amount.

A shared payment token lets one seller charge a customer's payment method up to a limit.
Check it before you issue it: read the body of the request that would create the token.

Sources: https://docs.stripe.com/agentic-commerce/concepts/shared-payment-tokens (preview,
API version 2026-09-30) and https://docs.stripe.com/webhooks, read in January 2027."""

from __future__ import annotations

import hashlib
import hmac
import re
from collections.abc import Mapping
from typing import Any

from . import wire
from .model import Ask, ConnectError, Reading, intent_for

_PLANS = {None: "once", "month": "monthly", "year": "yearly"}

EXAMPLE: dict[str, Any] = {
    "payment_method": "pm_card_visa",
    "seller_details": {"network_business_profile": "profile_test_shop"},
    "usage_limits": {"currency": "usd", "max_amount": 4200, "expires_at": 1_798_761_900},
}


def amount(raw: object, currency: object) -> tuple[int, str]:
    """Stripe writes ISK and UGX with two extra zeros, unlike everyone else, so we refuse
    both: read either way, one reader in two would be wrong by a hundred times.
    https://docs.stripe.com/currencies#special-cases"""
    code = wire.currency(currency)
    if code in ("ISK", "UGX"):
        raise ConnectError("currency", f"Stripe and others write {code} amounts differently")
    return wire.minor(raw), code


def read_shared_token(data: bytes | str | Mapping[str, Any], ask: Ask) -> Reading:
    """Map the seller's Stripe profile to your own name for them in `Ask.payees`. The amount
    is the most the seller may take. Each interval of a recurring token may take it again."""
    msg = wire.load(data)
    if msg.get("status", "active") != "active":
        raise ConnectError("not_ready", "This token is not active")
    limits, seller = wire.table(msg, "usage_limits"), wire.table(msg, "seller_details")
    interval, until = limits.get("recurring_interval"), limits.get("expires_at")
    if interval is not None and not isinstance(interval, str):
        raise ConnectError("bad_field", "recurring_interval must be text")
    if type(until) is not int:
        raise ConnectError("bad_time", "expires_at must be whole seconds")
    wire.in_time(ask.now, until=until * 1000)
    minor, currency = amount(limits.get("max_amount"), limits.get("currency"))
    intent = intent_for(
        ask, amount_minor=minor, currency=currency,
        payee=wire.text(seller, "network_business_profile"), rail="card",
        method=wire.text(msg, "payment_method"), plan=_PLANS.get(interval, "recurring"),
    )  # fmt: skip
    ids = {"token": wire.text(msg, "id")} if "id" in msg else {}
    return Reading("stripe_spt", "2026-09-30.preview", intent, ids=ids,
                   notes=("The seller may charge any amount up to this one",
                          "The token has no list of items"))  # fmt: skip


def verify_signature(
    body: bytes, header: str, secret: str, now: int, tolerance_ms: int = 300_000
) -> None:
    """Check a `Stripe-Signature` header against the exact bytes received. Returns nothing
    when it is good and raises when it is not. Old `v0` signatures do not count."""
    bad = ConnectError("bad_signature", "The signature is missing or wrong",
                       "Pass the raw body and the secret of this webhook")  # fmt: skip
    parts = [p.strip().partition("=") for p in header[:4096].split(",")]
    times = [v for k, _, v in parts if k == "t"]
    if not secret or len(times) != 1 or not re.fullmatch(r"[0-9]{1,12}", times[0]):
        raise bad
    want = hmac.digest(secret.encode(), times[0].encode() + b"." + body, hashlib.sha256).hex()
    given = [v.encode(errors="replace") for k, _, v in parts if k == "v1"]
    if not any([hmac.compare_digest(v, want.encode()) for v in given]):
        raise bad
    if abs(now - int(times[0]) * 1000) > tolerance_ms:
        raise ConnectError("expired", "The message is too old, or from the future")
