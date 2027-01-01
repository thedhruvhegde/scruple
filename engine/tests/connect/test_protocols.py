"""The readers, and the one test that matters most: one purchase, every protocol, one answer."""

from __future__ import annotations

import base64
import hashlib
import hmac
import json
from dataclasses import replace
from typing import Any

import pytest

from scruple.connect import ConnectError, Reading, Readings, mpp, stripe, ucp, x402
from scruple.pay import Mandate, Outcome, Scrumple
from tests.connect import fuzz_protocols
from tests.connect.purchase import (
    ASK,
    MANDATE,
    NOW,
    PAY_TO,
    READERS,
    SHOP,
    Accounts,
    Case,
    challenge,
    edited,
    purchase,
    read,
)

CASES = {
    "good": (Case(), "approve"),
    "over the limit": (Case(unit=2600), "stop"),
    "wrong seller": (Case(seller="other.example"), "stop"),
    "expired": (Case(expired=True), "stop"),
}


def verdict(reading: Reading, mandate: Mandate = MANDATE) -> str:
    readings = Readings()
    now = reading.intent.made_at
    pay = Scrumple(mandate, facts=[Accounts(), readings], now=lambda: now)
    return pay.authorize(readings.add(reading)).decision.verdict


def refusal(call: Any, *args: Any, **kwargs: Any) -> str:
    with pytest.raises(ConnectError) as e:
        call(*args, **kwargs)
    return e.value.code


@pytest.mark.parametrize("case", CASES)
def test_one_purchase_gets_one_answer_in_every_protocol(case: str) -> None:
    what, want = CASES[case]
    answers, bought = {}, set()
    for name in READERS:
        try:
            reading = read(name, what)
        except ConnectError as e:
            answers[name] = "stop" if e.code == "expired" else e.code
            continue
        answers[name] = verdict(reading)
        if not what.expired and what.seller == SHOP:
            bought.add(purchase(reading.intent))
    assert answers == dict.fromkeys(READERS, want)
    assert len(bought) == (1 if what.seller == SHOP and not what.expired else 0)


@pytest.mark.parametrize("name", [n for n in READERS if n.split()[0] in
                                  ("ucp", "mpp", "ap2", "mastercard", "visa", "acp", "kyapay")
                                  or n in ("x402 (bridge)", "stripe token")])  # fmt: skip
def test_a_format_with_an_expiry_says_expired(name: str) -> None:
    assert refusal(read, name, Case(expired=True)) == "expired"


@pytest.mark.parametrize("name", ["ucp", "ap2 (bridge)", "visa (bridge)", "acp (bridge)"])
def test_a_cart_other_than_the_one_asked_for_is_refused(name: str) -> None:
    ask = replace(ASK, lines=(replace(ASK.lines[0], quantity=1),))
    host = ask if name == "ucp" else replace(ask, host=None)
    assert refusal(READERS[name], Case(), host, MANDATE) == "cart_mismatch"


def test_a_seller_name_nobody_confirmed_is_a_hold() -> None:
    nobody = replace(ASK, host=None)
    assert verdict(ucp.read(ucp.EXAMPLE, nobody)) == "hold"
    assert verdict(mpp.read(mpp.EXAMPLE, nobody)) == "hold"
    mallory = replace(ASK, host="mallory.example")
    assert refusal(mpp.read, mpp.EXAMPLE, mallory) == "wrong_seller"
    assert refusal(x402.read, x402.EXAMPLE, mallory, assets=x402.USDC) == "wrong_seller"


def test_an_x402_payment_to_an_unknown_account_is_not_approved() -> None:
    msg = edited(x402.EXAMPLE, "accepts.0.payTo", "0x" + "9" * 40)
    assert verdict(x402.read(msg, ASK, assets=x402.USDC)) == "stop"


# --- UCP -----------------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("path", "value", "code"),
    [
        ("ucp.version", "2030-01-01", "version"),
        ("status", "incomplete", "not_ready"),
        ("status", "completed", "not_ready"),
        ("totals.0.type", "surprise", "unknown_total"),
        ("totals.1.amount", 4300, "cart_total"),
        ("totals.0.amount", 4100, "cart_total"),
        ("line_items.0.quantity", 0, "bad_field"),
        ("line_items.0.quantity", True, "bad_field"),
        ("line_items.0.item.price", 21.5, "float"),
        ("line_items.0.item.quantity_unit", {"unit": "KGM", "scale": 2}, "unsupported_unit"),
        ("currency", "usd1", "currency"),
        ("expires_at", "soon", "bad_time"),
        ("expires_at", "2026-12-31T23:59:59Z", "expired"),
    ],
)  # fmt: skip
def test_ucp_refusals(path: str, value: Any, code: str) -> None:
    assert refusal(ucp.read, edited(ucp.EXAMPLE, path, value), ASK) == code


def test_ucp_adds_up_charges_and_names_a_fee() -> None:
    msg = edited(ucp.EXAMPLE, "totals", [
        {"type": "subtotal", "amount": 4200}, {"type": "discount", "amount": -200},
        {"type": "fulfillment", "amount": 300}, {"type": "fee", "amount": 50},
        {"type": "total", "amount": 4350}])  # fmt: skip
    i = ucp.read(msg, ASK).intent
    assert (i.amount_minor, i.extras) == (4350, ("fee",))
    for bad in ({"type": "discount", "amount": 200}, {"type": "fee", "amount": -50}):
        row = [msg["totals"][0], bad, {"type": "total", "amount": 4200}]
        assert refusal(ucp.read, msg | {"totals": row}, ASK) in ("amount", "unknown_total")


def test_ucp_parts_of_a_bundle_are_not_charged_twice() -> None:
    part = ucp.EXAMPLE["line_items"][0] | {"id": "li_2", "parent_id": "li_1"}
    msg = ucp.EXAMPLE | {"line_items": [*ucp.EXAMPLE["line_items"], part]}
    assert purchase(ucp.read(msg, ASK).intent) == purchase(ucp.read(ucp.EXAMPLE, ASK).intent)
    assert "1 parts of a bundle" in ucp.read(msg, ASK).notes[-1]
    for parent in ("nothing", "li_2", ["li_1"]):
        msg["line_items"][1] = part | {"parent_id": parent}
        assert refusal(ucp.read, msg, ASK) == "bad_field"


@pytest.mark.parametrize(
    ("options", "plan"),
    [([{"id": "one"}], "once"), ([{"id": "one", "schedules": [{}]}], "recurring"),
     ([], "recurring")],
)  # fmt: skip
def test_ucp_a_subscription_is_never_read_as_once(options: list[Any], plan: str) -> None:
    line = ucp.EXAMPLE["line_items"][0] | {
        "selected_purchase_option_id": "one", "purchase_options": options}  # fmt: skip
    reading = ucp.read(ucp.EXAMPLE | {"line_items": [line]}, ASK)
    assert reading.intent.plan == plan
    assert verdict(reading) == ("approve" if plan == "once" else "stop")


def test_ucp_signals_are_handed_over_unread() -> None:
    note = {"kid": "k", "sig": "s"}
    msg = {"signals": {"com.example.attestation": note, "dev.ucp.buyer_ip": "192.0.2.1"}}
    assert ucp.signals(msg) == {"com.example.attestation": note}
    assert ucp.signals({}) == {}
    assert refusal(ucp.signals, {"signals": {"not a domain": {}}}) == "bad_field"


# --- MPP -----------------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("header", "code"),
    [
        ("", "bad_header"),
        ("Bearer abc", "bad_header"),
        (mpp.EXAMPLE + ", Payment id=x", "bad_header"),
        (mpp.EXAMPLE + ", realm=other.example", "duplicate_field"),
        (mpp.EXAMPLE + ",", "bad_header"),
        (mpp.EXAMPLE.replace('"charge"', '"session"'), "unsupported_method"),
        (mpp.EXAMPLE.replace('"card"', '"tempo"'), "unsupported_method"),
        (mpp.EXAMPLE.replace("2027-01-01T00:05", "2026-01-01T00:05"), "expired"),
        (mpp.EXAMPLE.replace("Two oak chairs", "4111 1111 1111 1111"), "card_number"),
        (challenge(amount=4200), "amount"),
        (challenge(amount="42.00"), "amount"),
        (challenge(amount="0"), "amount"),
        (challenge(recipient=7), "bad_field"),
        (challenge(currency="isk"), "currency"),
        (mpp.EXAMPLE[:-3] + '!!"', "bad_base64"),
    ],
)  # fmt: skip
def test_mpp_refusals(header: str, code: str) -> None:
    assert refusal(mpp.read, header, ASK) == code


def test_mpp_keeps_the_recipient_and_reads_a_receipt() -> None:
    reading = mpp.read(challenge(recipient="acct_7"), ASK)
    assert (reading.intent.account, reading.ids) == ("acct_7", {"challenge": "ch_9xK2mR4vB7nQ"})
    good = {"status": "success", "method": "card", "reference": "pi_7",
            "timestamp": "2027-01-01T00:00:10Z"}  # fmt: skip
    o = mpp.read_receipt(mpp.encode(good), reading.intent)
    assert (o.status, o.amount_minor, o.rail_ref, o.at) == ("succeeded", 4200, "pi_7", NOW + 10_000)
    for bad in ({"status": "failed"}, {"method": "stripe"}):
        raw = mpp.encode(good | bad)
        assert refusal(mpp.read_receipt, raw, reading.intent) == "wrong_payment"


# --- x402 ----------------------------------------------------------------------------------


def signed(**changes: Any) -> dict[str, Any]:
    want = x402.EXAMPLE["accepts"][0]
    a = {"from": "0x" + "1" * 40, "to": want["payTo"], "value": want["amount"],
         "validAfter": "1798761590", "validBefore": "1798761660",
         "nonce": "0x" + "2" * 64}  # fmt: skip
    return {"x402Version": 2, "resource": x402.EXAMPLE["resource"], "accepted": want,
            "payload": {"signature": "0x", "authorization": a | changes}}  # fmt: skip


@pytest.mark.parametrize(
    ("changes", "code"),
    [
        ({"to": "0x" + "9" * 40}, "signed_differs"),
        ({"value": "42000001"}, "signed_differs"),
        ({"validBefore": "1798761600"}, "expired"),
        ({"validAfter": "1798761601"}, "expired"),
        ({"validBefore": "never"}, "bad_time"),
    ],
)  # fmt: skip
def test_x402_signed_payment_must_be_the_one_asked_for(changes: dict[str, str], code: str) -> None:
    assert refusal(x402.read, signed(**changes), ASK, assets=x402.USDC) == code


def test_x402_reads_the_header_form_and_the_signed_form() -> None:
    plain = x402.read(x402.EXAMPLE, ASK, assets=x402.USDC)
    header = base64.b64encode(json.dumps(signed()).encode()).decode()
    paid = x402.read(header, ASK, assets=x402.USDC)
    assert purchase(paid.intent) == purchase(plain.intent)
    assert (paid.intent.account, paid.intent.rail) == (PAY_TO, "stablecoin")


@pytest.mark.parametrize(
    ("path", "value", "code"),
    [
        ("x402Version", 1, "version"),
        ("x402Version", True, "version"),
        ("accepts", [], "many_options"),
        ("accepts", x402.EXAMPLE["accepts"] * 2, "many_options"),
        ("accepts.0.scheme", "batch-settlement", "unsupported_scheme"),
        ("accepts.0.extra.assetTransferMethod", "permit2", "unsupported_scheme"),
        ("accepts.0.extra.paymentFlow", "auth-capture", "unsupported_scheme"),
        ("accepts.0.asset", "0x" + "3" * 40, "unknown_asset"),
        ("accepts.0.network", "solana:mainnet", "unknown_asset"),
        ("accepts.0.payTo", "shop", "bad_field"),
        ("accepts.0.amount", "42000001", "inexact_amount"),
        ("accepts.0.amount", "-1", "amount"),
        ("resource.url", "http://shop.example/", "bad_url"),
        ("resource.url", "https://shop.example@mallory.example/", "bad_url"),
        ("resource.url", "https://shop.example\\@mallory.example/", "bad_url"),
        ("extensions", {"payment-identifier": {"info": {"id": "short"}}}, "bad_field"),
    ],
)  # fmt: skip
def test_x402_refusals(path: str, value: Any, code: str) -> None:
    msg = edited(x402.EXAMPLE, path, value)
    assert refusal(x402.read, msg, ASK, assets=x402.USDC) == code


def test_x402_upto_is_judged_at_its_maximum_and_only_before_signing() -> None:
    reading = x402.read(edited(x402.EXAMPLE, "accepts.0.scheme", "upto"), ASK, assets=x402.USDC)
    assert reading.intent.amount_minor == 4200
    assert "most the seller can take" in reading.notes[-1]
    late = edited(signed(), "accepted.scheme", "upto")
    assert refusal(x402.read, late, ASK, assets=x402.USDC) == "check_before_signing"


def test_x402_smaller_than_a_cent_needs_a_mandate_that_counts_that_finely() -> None:
    msg = edited(x402.EXAMPLE, "accepts.0.amount", "1500")
    ask = replace(ASK, scale=6, lines=())
    i = x402.read(msg, ask, assets=x402.USDC).intent
    assert (i.amount_minor, i.scale) == (1500, 6)
    fine = replace(MANDATE, scale=6, per_payment_minor=2000, total_minor=10_000)
    assert verdict(x402.read(msg, ask, assets=x402.USDC), fine) == "approve"
    assert verdict(x402.read(msg, ask, assets=x402.USDC)) == "stop"  # a mandate in cents


def settled(scheme: str = "exact", **changes: Any) -> Outcome:
    offer = edited(x402.EXAMPLE, "accepts.0.scheme", scheme)
    i = x402.read(offer, ASK, assets=x402.USDC).intent
    msg = {"success": True, "transaction": "0xabc", "network": "eip155:84532"} | changes
    return x402.read_settlement(msg, i, assets=x402.USDC)


def test_x402_settlement() -> None:
    o = settled()
    assert (o.status, o.amount_minor, o.code) == ("succeeded", 4200, "amount_not_stated")
    assert settled(amount="42000000").code is None
    for reason in ("settlement_pending", "insufficient_funds"):
        o = settled(success=False, errorReason=reason)
        assert (o.status, o.code) == ("unknown", reason)
    assert settled(success=False, errorReason="<b>").code == "failed"
    assert refusal(settled, network="eip155:8453") == "wrong_payment"
    assert refusal(settled, success="true") == "wrong_payment"


def test_x402_a_seller_cannot_free_budget_by_saying_it_took_less() -> None:
    """What was signed can still be used in full, whatever the seller says."""
    for scheme in ("exact", "upto"):
        assert refusal(settled, scheme, amount="42000001") == "wrong_amount"
    assert refusal(settled, amount="1") == "wrong_amount"
    o = settled("upto", amount="1")
    assert (o.amount_minor, o.code, o.raw) == (4200, "amount_claimed", {"amount": "1"})


def test_x402_payment_identifier() -> None:
    msg = x402.EXAMPLE | {"extensions": {"payment-identifier": {"info": {"id": "pay_" + "a" * 20}}}}
    assert x402.read(msg, ASK, assets=x402.USDC).ids == {"payment_identifier": "pay_" + "a" * 20}


# --- Stripe --------------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("path", "value", "code"),
    [
        ("usage_limits.currency", "ugx", "currency"),
        ("usage_limits.expires_at", 1_798_761_600, "expired"),
        ("usage_limits.expires_at", "soon", "bad_time"),
        ("usage_limits.recurring_interval", 3, "bad_field"),
        ("usage_limits.max_amount", "4200", "amount"),
        ("status", "deactivated", "not_ready"),
        ("payment_method", "4242424242424242", "card_number"),
    ],
)  # fmt: skip
def test_shared_token_refusals(path: str, value: Any, code: str) -> None:
    assert refusal(stripe.read_shared_token, edited(stripe.EXAMPLE, path, value), ASK) == code


def test_a_recurring_token_is_not_a_one_time_payment() -> None:
    for interval, plan in (("month", "monthly"), ("year", "yearly"), ("week", "recurring")):
        msg = edited(stripe.EXAMPLE, "usage_limits.recurring_interval", interval)
        reading = stripe.read_shared_token(msg | {"id": "spt_1"}, ASK)
        assert (reading.intent.plan, reading.ids) == (plan, {"token": "spt_1"})
        assert verdict(reading) == "stop"


def test_webhook_signature() -> None:
    body, secret, t = b'{"id": "evt_1"}', "whsec_test", NOW // 1000
    good = hmac.new(secret.encode(), f"{t}.".encode() + body, hashlib.sha256).hexdigest()
    check = stripe.verify_signature
    check(body, f"t={t},v1={'0' * 64},v1={good}", secret, NOW)
    check(body, f"t={t},v1={good}", secret, NOW + 300_000)
    for header in (f"t={t},v0={good}", f"v1={good}", f"t={t},t={t},v1={good}", "", f"t=x,v1={good}",
                   f"t={t},v1=\u00e9", f"t={t},v1=\ud800"):  # fmt: skip
        assert refusal(check, body, header, secret, NOW) == "bad_signature"
    assert refusal(check, body + b" ", f"t={t},v1={good}", secret, NOW) == "bad_signature"
    assert refusal(check, body, f"t={t},v1={good}", "", NOW) == "bad_signature"
    for now in (NOW + 300_001, NOW - 300_001):
        assert refusal(check, body, f"t={t},v1={good}", secret, now) == "expired"


def test_hostile_input_only_ever_gives_a_refusal() -> None:
    counts = fuzz_protocols.run(3000, seed=1)
    assert sum(counts.values()) == 3000
    assert counts["read"] and len(counts) > 15
