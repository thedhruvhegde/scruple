"""x402 version 2: a paid web request settled in stablecoin.

Read the `PaymentRequired` message before signing it, or the signed `PaymentPayload` of an
`exact` payment. Schemes `exact` and `upto` only; `upto` is judged at its maximum, because
the seller chooses the final amount. The wallet's signature is not checked here: the seller
and the chain do that, and `guard_bridge` can.

Source: https://github.com/x402-foundation/x402, `specs/`, read in January 2027."""

from __future__ import annotations

import re
from collections.abc import Mapping
from typing import Any

from ..pay import Intent, Outcome
from ..pay.decide import places
from . import wire
from .model import Ask, ConnectError, Reading, heard_from, intent_for

Assets = Mapping[tuple[str, str], tuple[str, int]]  # (network, address) -> (currency, decimals)

USDC: Assets = {  # pass this only if you are content to count one USDC as one dollar
    ("eip155:8453", "0x833589fcd6edb6e08f4c7c32d4f71b54bda02913"): ("USD", 6),
    ("eip155:84532", "0x036cbd53842c5426634e7929541ec2318f3dcf7e"): ("USD", 6),
}
_METHODS = {"exact": ("eip3009",), "upto": ("permit2", "eip3009")}  # the default is first
_ADDRESS = re.compile(r"0x[0-9a-fA-F]{40}")
_ID = re.compile(r"[A-Za-z0-9_-]{16,128}")
_AMOUNTS = frozenset({"amount", "value"})

EXAMPLE: dict[str, Any] = {
    "x402Version": 2,
    "resource": {"url": "https://shop.example/orders/7", "description": "Two oak chairs"},
    "accepts": [
        {
            "scheme": "exact",
            "network": "eip155:84532",
            "amount": "42000000",
            "asset": "0x036CbD53842c5426634e7929541eC2318f3dCF7e",
            "payTo": "0x209693Bc6afc0C5328bA36FaF03C514EF312287C",
            "maxTimeoutSeconds": 60,
            "extra": {"name": "USDC", "version": "2"},
        }
    ],
}


def read(data: bytes | str | Mapping[str, Any], ask: Ask, *, assets: Assets) -> Reading:
    """`data` is the JSON, or the base64 header that carries it. `assets` lists the tokens you
    accept and what each is worth, in lower case. Any other token is refused."""
    msg = _open(data)
    if type(msg.get("x402Version")) is not int or msg["x402Version"] != 2:
        raise ConnectError("version", "Only x402 version 2 is read here",
                           "Use guard_bridge for version 1")  # fmt: skip
    signed = "accepted" in msg
    want = wire.table(msg, "accepted") if signed else _only(wire.rows(msg, "accepts", limit=32))
    scheme, extra = want.get("scheme"), want.get("extra") or {}
    methods = _METHODS.get(scheme) if isinstance(scheme, str) else None
    if (methods is None or not isinstance(extra, dict)
            or extra.get("assetTransferMethod", methods[0]) not in methods
            or extra.get("paymentFlow", "authorization") != "authorization"):  # fmt: skip
        raise ConnectError("unsupported_scheme", "This way of paying by x402 is not supported",
                           "Use the exact or upto scheme")  # fmt: skip
    network, asset = wire.text(want, "network"), wire.text(want, "asset").lower()
    currency, decimals = _asset(assets, network, asset)
    pay_to = wire.text(want, "payTo")
    if not _ADDRESS.fullmatch(pay_to):
        raise ConnectError("bad_field", "payTo must be an account address")
    if signed:
        _check_signed(msg, want, ask)
    resource = wire.table(msg, "resource")
    payee = wire.host(wire.text(resource, "url", limit=2048))
    notes = ["We did not check the wallet's signature"] if signed else []
    if ask.host is not None:
        heard_from(ask, payee)
    else:
        notes.append("The seller's name is its own claim: confirm the account, not the name")
    if scheme == "upto":
        notes.append("This is the most the seller can take; the final amount may be lower")
    about = resource.get("description")
    intent = intent_for(
        ask, amount_minor=wire.digits(want.get("amount")), scale=decimals, currency=currency,
        payee=payee, rail="stablecoin", account=pay_to.lower(),
        purpose=about if isinstance(about, str) else "",
        facts={"network": network, "asset": asset, "scheme": str(scheme)},
    )  # fmt: skip
    return Reading("x402", "2", intent, ids=_identifier(msg), notes=tuple(notes))


def read_settlement(
    data: bytes | str | Mapping[str, Any], intent: Intent, *, assets: Assets
) -> Outcome:
    """The seller's `SettlementResponse`. Anything but a success is `unknown`: a seller that
    reports a failure still holds a signed authorization it can use until it expires. Look on
    the chain, then `settle` the payment as failed.

    The amount is the seller's word too, and it can use all that was signed for. So the full
    amount stays counted whatever it says. For `upto` its claim is in `raw`: look on the chain
    before you believe it. For `exact` any other amount is refused, and stays reserved."""
    msg = _open(data)
    network, asset = str(intent.facts.get("network")), str(intent.facts.get("asset"))
    if type(msg.get("success")) is not bool or msg.get("network") != network:
        raise ConnectError("wrong_payment", "This settlement is not for this payment")
    tx, reason, raw = msg.get("transaction"), msg.get("errorReason"), msg.get("amount")
    ref = tx if isinstance(tx, str) and 0 < len(tx) <= 128 else None
    if not msg["success"]:
        known = isinstance(reason, str) and re.fullmatch(r"[a-z0-9_]{1,80}", reason)
        return Outcome(intent.id, "unknown", rail_ref=ref, code=str(reason) if known else "failed")
    currency, decimals = _asset(assets, network, asset)
    code = "amount_not_stated" if raw is None else None
    if raw is not None:
        took = wire.digits(raw) * 10 ** places(currency, intent.scale)
        signed = intent.amount_minor * 10**decimals
        if took > signed or (took < signed and intent.facts.get("scheme") != "upto"):
            raise ConnectError("wrong_amount", "The seller names another amount than was signed",
                               "Look the payment up on the chain")  # fmt: skip
        code = "amount_claimed" if took < signed else None
    return Outcome(intent.id, "succeeded", intent.amount_minor, currency, account=intent.account,
                   rail_ref=ref, code=code, raw={} if raw is None else {"amount": raw})  # fmt: skip


def _open(data: bytes | str | Mapping[str, Any]) -> dict[str, Any]:
    if isinstance(data, str) and not data.lstrip().startswith("{"):
        data = wire.unbase64(data.strip())
    return wire.load(data, skip=_AMOUNTS)


def _only(offers: list[dict[str, Any]]) -> dict[str, Any]:
    if len(offers) != 1:
        raise ConnectError("many_options", "The seller offers more than one way to pay, or none",
                           "Keep only the entry you will pay in accepts")  # fmt: skip
    return offers[0]


def _asset(assets: Assets, network: str, asset: str) -> tuple[str, int]:
    if not network.startswith("eip155:") or (network, asset) not in assets:
        raise ConnectError("unknown_asset", "This token is not on your list",
                           "Add it to assets with its currency and decimal places")  # fmt: skip
    return assets[network, asset]


def _check_signed(msg: dict[str, Any], want: dict[str, Any], ask: Ask) -> None:
    """What was signed must be what was asked for, or we would approve one payment and the
    chain would make another."""
    if want["scheme"] != "exact":
        raise ConnectError("check_before_signing", "The signature hides who gets this money",
                           "Read the PaymentRequired message before signing")  # fmt: skip
    a = wire.table(wire.table(msg, "payload"), "authorization")
    if wire.text(a, "to").lower() != str(want["payTo"]).lower() or a.get("value") != want["amount"]:
        raise ConnectError(
            "signed_differs", "The signed payment is not the one the seller asked for"
        )
    since, until = (wire.text(a, k, limit=20) for k in ("validAfter", "validBefore"))
    if not re.fullmatch(r"[0-9]+ [0-9]+", f"{since} {until}"):
        raise ConnectError("bad_time", "validAfter and validBefore must be whole seconds")
    wire.in_time(ask.now, since=int(since) * 1000, until=int(until) * 1000)


def _identifier(msg: dict[str, Any]) -> dict[str, str]:
    found: Any = msg
    for key in ("extensions", "payment-identifier", "info", "id"):
        found = found.get(key) if isinstance(found, dict) else None
    if found is None:
        return {}
    if not isinstance(found, str) or not _ID.fullmatch(found):
        raise ConnectError("bad_field", "The payment identifier must be 16 to 128 plain characters")
    return {"payment_identifier": found}
