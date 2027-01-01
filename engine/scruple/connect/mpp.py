"""MPP, the `Payment` HTTP scheme: a 402 answer with a challenge, and a receipt on success.

The one-time `charge` intent, with the `card` and `stripe` methods, which price in ordinary
currencies. Sessions, subscriptions and the on-chain methods are refused by name.

Source: https://github.com/tempoxyz/mpp-specs, `draft-httpauth-payment-01` and
`draft-payment-intent-charge-00`, read in January 2027."""

from __future__ import annotations

import base64
import json
import re
from typing import Any

from ..pay import Intent, Outcome
from . import wire
from .model import Ask, ConnectError, Reading, heard_from, intent_for
from .stripe import amount

_NAME = r"[!#$%&'*+.^_`|~0-9A-Za-z-]+"
_PARAM = re.compile(
    rf'[ \t]*({_NAME})[ \t]*=[ \t]*(?:"((?:[^"\\\x00-\x1f]|\\[ -~])*)"|({_NAME}))[ \t]*(,|$)'
)
METHODS = ("card", "stripe")


def encode(obj: dict[str, Any]) -> str:
    raw = json.dumps(obj, sort_keys=True, separators=(",", ":")).encode()
    return base64.urlsafe_b64encode(raw).decode().rstrip("=")


REQUEST: dict[str, Any] = {
    "amount": "4200",
    "currency": "usd",
    "externalId": "order_7",
    "methodDetails": {"acceptedNetworks": ["visa"], "merchantName": "Shop Example"},
}
EXAMPLE = (
    'Payment id="ch_9xK2mR4vB7nQ", realm="shop.example", method="card", intent="charge", '
    f'expires="2027-01-01T00:05:00Z", description="Two oak chairs", request="{encode(REQUEST)}"'
)


def read(header: str, ask: Ask) -> Reading:
    """One `WWW-Authenticate: Payment ...` value. Set `Ask.host`, or the reading is a hold:
    the realm is only what the server calls itself."""
    p = _challenge(header)
    if p.get("intent") != "charge" or p.get("method") not in METHODS:
        raise ConnectError("unsupported_method", "Only one-time card and Stripe charges are read",
                           "Ask the seller for a charge by card or Stripe")  # fmt: skip
    if "expires" in p:
        wire.in_time(ask.now, until=wire.instant(p["expires"]))
    req = wire.load(wire.unbase64(wire.text(p, "request", limit=wire.MAX_BYTES), url_safe=True),
                    skip=frozenset({"amount"}))  # fmt: skip
    minor, currency = amount(wire.digits(req.get("amount")), req.get("currency"))
    payee, details = wire.text(p, "realm").lower(), req.get("methodDetails")
    to = req.get("recipient") or (details.get("networkId") if isinstance(details, dict) else None)
    if to is not None and (not isinstance(to, str) or len(to) > 256):
        raise ConnectError("bad_field", "recipient must be text")
    intent = intent_for(
        ask, amount_minor=minor, currency=currency, payee=payee, rail="card", account=to,
        reference=wire.text(req, "externalId") if "externalId" in req else None,
        purpose=p.get("description", ""), facts={"mpp_method": p["method"]},
    )  # fmt: skip
    return Reading(
        "mpp", "01", intent, heard_from(ask, payee), {"challenge": wire.text(p, "id")},
        ("The challenge has no list of items",),
    )  # fmt: skip


def read_receipt(header: str, intent: Intent) -> Outcome:
    """A `Payment-Receipt` value. MPP has no receipt for a failure, so a missing one means
    `unknown`. It does not state the amount, so we count the amount that was asked for."""
    r = wire.load(wire.unbase64(header.strip(), url_safe=True))
    if r.get("status") != "success" or r.get("method") != intent.facts.get("mpp_method"):
        raise ConnectError("wrong_payment", "This receipt is not for this payment")
    return Outcome(
        intent.id, "succeeded", intent.amount_minor, intent.currency, account=intent.account,
        rail_ref=wire.text(r, "reference"), code="amount_not_stated",
        at=wire.instant(r.get("timestamp")),
    )  # fmt: skip


def _challenge(header: str) -> dict[str, str]:
    if len(header) > wire.MAX_BYTES:
        raise ConnectError("too_large", "The header is too long")
    scheme, _, rest = header.strip().partition(" ")
    out: dict[str, str] = {}
    at, more = 0, True
    while more and (m := _PARAM.match(rest, at)):
        name = m.group(1).lower()
        if name in out:
            raise ConnectError("duplicate_field", "The challenge gives the same field twice")
        quoted = m.group(2)
        out[name] = m.group(3) if quoted is None else re.sub(r"\\(.)", r"\1", quoted)
        at, more = m.end(), m.group(4) == ","
    if scheme.lower() != "payment" or more or not out:
        raise ConnectError("bad_header", "This is not one Payment challenge",
                           "Pass one WWW-Authenticate value, starting with Payment")  # fmt: skip
    wire.screen({k: v for k, v in out.items() if k != "request"})
    return out
