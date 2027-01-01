"""Our receipt in other people's shapes: what each carries, hides and refuses."""

from __future__ import annotations

import base64
import json
import re
from collections.abc import Mapping
from dataclasses import replace
from typing import Any

import pytest
from cryptography.hazmat.primitives.asymmetric.ec import SECP256R1 as P256
from cryptography.hazmat.primitives.asymmetric.ec import SECP384R1, generate_private_key
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from hypothesis import given
from hypothesis import strategies as st

from scruple.connect import ConnectError, mpp, ucp
from scruple.connect.outbound import (
    CONCLUDES,
    SIGNAL,
    Key,
    ap2_receipt,
    html,
    jws,
    payment_receipt_header,
    public_jwk,
    read_jws,
    read_ucp_signal,
    ucp_signal,
    x402_payment_id,
)
from scruple.guard.protocols.jose import KeyRecord, key_from_jwk, thumbprint, verify_jws
from scruple.pay import (
    Intent,
    Line,
    Mandate,
    Outcome,
    Receipt,
    Result,
    Scrumple,
    Signer,
    Term,
    digest,
    verify,
)

NOW = 1_800_000_000_000
ED = Ed25519PrivateKey.from_private_bytes(b"o" * 32)
EC = generate_private_key(P256())
KEYS: list[Key] = [ED, EC]
SHOP = "https://shop.example"
US = "https://pay.example"
HASH = base64.urlsafe_b64encode(b"h" * 32).rstrip(b"=").decode()
INTENT = Intent(
    id="pay_chairs", agent="buyer", mandate="office", amount_minor=4200, currency="USD",
    payee="shop.example", purpose="Chairs for the office", reference="order-7",
    lines=(Line("chair-oak", 2, 2100, "Oak chair"),),
)  # fmt: skip


class Records:
    def terms(self, intent: Intent) -> tuple[Term, ...]:
        return (Term("payee", "is", "shop.example", "record", "vendor 1"),
                Term("amount", "is", 4200, "record", "order 7"))  # fmt: skip


def result(intent: Intent = INTENT, *, most: int = 5000, ask_over: int | None = None) -> Result:
    m = Mandate("office", "acme", "buyer", "USD", most, 100_000, 0, NOW * 2,
                ask_over_minor=ask_over)  # fmt: skip
    return Scrumple(m, facts=[Records()], signer=Signer(ED), now=lambda: NOW).authorize(intent)


def paid(status: Any = "succeeded", **kw: Any) -> Result:
    o = Outcome("pay_chairs", status, 4200, "USD", rail_ref="tr_1", at=NOW)
    return replace(result(), outcome=replace(o, **kw))


def code(run: Any) -> str:
    with pytest.raises(ConnectError) as e:
        run()
    return e.value.code


def body(token: str) -> dict[str, Any]:
    part = token.split(".")[1]
    out: dict[str, Any] = json.loads(base64.urlsafe_b64decode(part + "=" * (-len(part) % 4)))
    return out


@pytest.mark.parametrize("key", KEYS)
def test_a_signed_token_round_trips_and_another_library_agrees(key: Key) -> None:
    r, jwk = result(), public_jwk(key)
    token = jws(r.receipt, key, issuer=US, audience=SHOP, now=NOW, rail_ref="checkout_9")
    c = read_jws(token, jwk, audience=SHOP, now=NOW)
    assert (c["decision"], c["mode"], c["amount"], c["currency"]) == (
        "approve", "enforce", 4200, "USD")  # fmt: skip
    assert (c["payee"], c["rail_ref"], c["jti"]) == (
        "shop.example", "checkout_9", r.receipt.digest)  # fmt: skip
    assert c["intent_hash"] == digest(INTENT.bound())
    # the full engine's JOSE code was written separately
    record = KeyRecord.of(jwk["kid"], key_from_jwk(jwk))
    seen = verify_jws(token, lambda h: record, {record.alg}, typ={"scrumple-receipt+jwt"})
    assert seen.payload == c
    assert jwk["kid"] == thumbprint(jwk)


def test_the_key_name_is_the_one_our_receipts_use() -> None:
    assert public_jwk(ED)["kid"] == Signer(ED).kid


def test_the_other_side_learns_which_fact_failed_and_not_the_limit() -> None:
    r = result(most=3000)
    token = jws(r.receipt, ED, issuer=US, audience=SHOP, now=NOW)
    c = read_jws(token, public_jwk(ED), audience=SHOP, now=NOW)
    assert (c["decision"], c["failed"]) == ("stop", ["amount"])
    signal = ucp_signal(r.receipt, ED, issuer=US, audience=SHOP, now=NOW)
    ap2 = body(ap2_receipt(r, EC, issuer=US, closed_mandate_hash=HASH, now=NOW))
    shown = json.dumps([c, signal, ap2])
    assert "30.00" not in shown
    assert "3000" not in shown
    assert "Chairs" not in shown


def test_times_and_audience() -> None:
    r, jwk = result(), public_jwk(ED)
    token = jws(r.receipt, ED, issuer=US, audience=SHOP, now=NOW)
    assert code(lambda: read_jws(token, jwk, audience="https://x.example", now=NOW)) == "audience"
    assert read_jws(token, jwk, audience=SHOP, now=NOW + 299_999)
    assert code(lambda: read_jws(token, jwk, audience=SHOP, now=NOW + 300_000)) == "expired"
    assert code(lambda: read_jws(token, jwk, audience=SHOP, now=NOW - 120_000)) == "expired"
    end = r.decision.expires_at
    long = jws(r.receipt, ED, issuer=US, audience=SHOP, now=NOW, ttl_ms=10**10)
    assert body(long)["exp"] * 1000 == end
    assert code(lambda: jws(r.receipt, ED, issuer=US, audience=SHOP, now=end)) == "expired"


def test_attacks_on_the_token() -> None:
    def b64(x: Any) -> str:
        return base64.urlsafe_b64encode(json.dumps(x).encode()).rstrip(b"=").decode()

    jwk, other = public_jwk(ED), public_jwk(Ed25519PrivateKey.generate())
    token = jws(result().receipt, ED, issuer=US, audience=SHOP, now=NOW)
    head, claims, sig = token.split(".")
    good = {"alg": "EdDSA", "typ": "scrumple-receipt+jwt", "kid": jwk["kid"]}
    more = b64({**body(token), "amount": 1})
    bad = {
        f"{b64({**good, 'alg': 'none'})}.{claims}.": "bad_token",
        f"{b64({**good, 'alg': 'HS256'})}.{claims}.{sig}": "bad_token",
        f"{b64({**good, 'jwk': other})}.{claims}.{sig}": "bad_token",
        f"{b64({**good, 'typ': 'JWT'})}.{claims}.{sig}": "bad_token",
        f"{head}.{more}.{sig}": "bad_signature",
        f"{head}.{claims}.{sig}=": "bad_token",
        f"{head}.{claims}": "bad_token",
        "é.é.é": "bad_token",
        "a" * 70_000: "bad_token",
    }
    for t, want in bad.items():
        assert code(lambda t=t: read_jws(t, jwk, audience=SHOP, now=NOW)) == want
    assert code(lambda: read_jws(token, other, audience=SHOP, now=NOW)) == "bad_token"
    assert code(lambda: read_jws(token, {"kty": "RSA"}, audience=SHOP, now=NOW)) == "key"
    wrong = ap2_receipt(paid(), EC, issuer=US, closed_mandate_hash=HASH, now=NOW)
    assert code(lambda: read_jws(wrong, public_jwk(EC), audience=SHOP, now=NOW)) == "bad_token"
    strong = generate_private_key(SECP384R1())
    assert code(lambda: public_jwk(strong)) == "key"


@given(
    st.text(st.characters(), max_size=200)
    | st.text("\ud800a.", max_size=9)
    | st.from_regex(r"[A-Za-z0-9_-]{2,40}\.[\w-]{2,40}\.[\w-]{2,90}")
)
def test_rubbish_is_always_a_plain_refusal(text: str) -> None:
    for key in KEYS:
        with pytest.raises(ConnectError):
            read_jws(text, public_jwk(key), audience=SHOP, now=NOW)


@pytest.mark.parametrize("key", KEYS)
def test_ucp_signal(key: Key) -> None:
    signals = ucp_signal(result().receipt, key, issuer=US, audience=SHOP, now=NOW)
    entry, jwk = signals[SIGNAL], public_jwk(key)
    assert set(entry) == {"provider_jwks", "kid", "payload", "sig"}
    assert entry["provider_jwks"] == "https://pay.example/.well-known/jwks.json"
    over_the_wire = json.loads(json.dumps(signals))
    assert read_ucp_signal(over_the_wire, jwk, audience=SHOP, now=NOW)["amount"] == 4200
    assert code(lambda: read_ucp_signal(signals, jwk, audience="x", now=NOW)) == "audience"

    def read(**change: Any) -> str:
        bad = {SIGNAL: {**entry, **change}}
        return code(lambda: read_ucp_signal(bad, jwk, audience=SHOP, now=NOW))

    assert read(payload={**entry["payload"], "amount": 1}) == "bad_signature"
    assert read(payload={**entry["payload"], "schema": "x"}) == "bad_token"
    assert read(payload=None) == "bad_token"
    assert read(sig=None) == "bad_token"
    assert read(sig="AAAA") == "bad_signature"
    from decimal import Decimal

    assert read(payload={**entry["payload"], "amount": Decimal("4200.5")}) == "bad_token"
    assert code(lambda: ucp_signal(result().receipt, key, issuer="http://pay.example",
                                   audience=SHOP, now=NOW)) == "issuer"  # fmt: skip


def test_ap2_receipt_says_what_finally_happened() -> None:
    def receipt(r: Result) -> dict[str, Any]:
        return body(ap2_receipt(r, EC, issuer=US, closed_mandate_hash=HASH, now=NOW))

    base = {"iss": US, "iat": NOW // 1000, "reference": HASH, "payment_id": "pay_chairs"}
    assert receipt(paid()) == {**base, "status": "Success", "psp_confirmation_id": "tr_1",
                               "network_confirmation_id": "tr_1"}  # fmt: skip
    assert receipt(result(most=3000)) == {
        **base, "status": "Error", "error": "payment_stopped",
        "error_description": "The payer's checks stopped this payment: amount"}  # fmt: skip
    assert receipt(paid("failed"))["error"] == "payment_failed"
    assert receipt(paid("voided"))["error"] == "payment_failed"


def test_no_ap2_receipt_while_the_money_could_still_move() -> None:
    """An error frees the agent to present another mandate, and so to pay twice."""

    def refused(r: Result, key: Key = EC, reference: str = HASH) -> str:
        return code(lambda: ap2_receipt(r, key, issuer=US, closed_mandate_hash=reference, now=NOW))

    held = result(ask_over=1000)
    assert held.decision.verdict == "hold"
    for r in (held, result(), paid("unknown"), paid("pending"), paid("authorized")):
        assert refused(r) == "not_final"
    assert refused(paid(rail_ref=None)) == "no_reference"
    assert refused(paid(), ED) == "key"
    assert refused(paid(), EC, "nope") == "bad_field"


def test_x402_id_is_valid_stable_and_private() -> None:
    a = x402_payment_id(INTENT)
    assert re.fullmatch(r"[A-Za-z0-9_-]{16,128}", a)
    assert x402_payment_id(replace(INTENT, made_at=NOW, purpose="Trying again")) == a
    assert x402_payment_id(replace(INTENT, id="pay_other")) != a
    assert x402_payment_id(replace(INTENT, agent="someone else")) != a
    assert "chairs" not in a


def test_mpp_header_only_for_success() -> None:
    name, value = payment_receipt_header(paid(), method="card")
    assert name == "Payment-Receipt"
    assert body(f".{value}.") == {"status": "success", "method": "card", "reference": "tr_1",
                                  "timestamp": "2027-01-15T08:00:00Z"}  # fmt: skip
    for r in (result(), result(most=1), paid("unknown"), paid("failed"), paid("authorized")):
        assert code(lambda r=r: payment_receipt_header(r, method="card")) == "not_final"
    for at in (0, 10**18):
        bad = paid(at=at)
        assert code(lambda bad=bad: payment_receipt_header(bad, method="card")) == "bad_field"
    assert code(lambda: payment_receipt_header(paid(), method="card\r\nX: y")) == "bad_field"


def test_page_is_for_a_person_and_holds_a_checkable_receipt() -> None:
    r = result(most=3000)
    page = html(r.receipt)
    assert "<h1>Stopped: 42.00 USD to shop.example</h1>" in page
    assert "The mandate allows at most 30.00 USD a payment" in page
    assert "the agent's own words" in page
    assert "has not checked the signature" in page
    m = re.search(r"<pre>(.*?)</pre>", page, re.S)
    assert m is not None
    from html import unescape

    assert verify(json.loads(unescape(m.group(1))), Signer(ED).public)


def test_tiny_amounts_carry_their_scale() -> None:
    m = Mandate("office", "acme", "buyer", "USD", 50_000, 10**9, 0, NOW * 2, scale=6)
    tiny = replace(INTENT, amount_minor=1200, scale=6, lines=())
    r = Scrumple(m, facts=[Records()], signer=Signer(ED), now=lambda: NOW).authorize(tiny)
    c = body(jws(r.receipt, ED, issuer=US, audience=SHOP, now=NOW))
    assert (c["amount"], c["scale"]) == (1200, 6)
    assert ": 0.001200 USD to" in html(r.receipt)
    assert body(jws(result().receipt, ED, issuer=US, audience=SHOP, now=NOW))["scale"] == 2


def test_page_names_the_person_who_accepted_it() -> None:
    m = Mandate("office", "acme", "buyer", "USD", 5000, 10**6, 0, NOW * 2, ask_over_minor=1000)
    pay = Scrumple(m, facts=[Records()], signer=Signer(ED), now=lambda: NOW)
    pay.approve(pay.authorize(INTENT), by="dana@acme.example")
    page = html(pay.authorize(INTENT).receipt)
    assert "<h1>Approved" in page
    assert "dana@acme.example" in page
    assert "Accepted by a person" in page


def test_page_shows_watch_mode() -> None:
    r = result()
    assert "Watch only" not in html(r.receipt)
    seen = Signer(ED).sign({**r.receipt.body, "mode": "watch"})
    assert "did not stop or hold" in html(seen)


@given(st.text(st.characters(codec="utf-8", exclude_categories=["Nd"]), min_size=1, max_size=40))
def test_hostile_text_cannot_change_the_page(text: str) -> None:
    def tags(page: str) -> list[str]:
        return re.findall(r"<[^>]*>", page)

    def page(s: str) -> str:
        i = replace(INTENT, payee=s, purpose=s, reference=s, lines=(Line(s, 2, 2100, s),))
        return html(result(i).receipt)

    for hostile in (text, f"<script>{text}</script>", f"</pre><img src=x onerror={text}>"):
        assert tags(page(hostile)) == tags(page("x"))


def test_direction_tricks_are_spelled_out() -> None:
    page = html(result(replace(INTENT, payee="shop\u202eelpmaxe")).receipt)
    assert "\u202e" not in page
    assert "shop\\u202eelpmaxe" in page


def test_no_card_number_leaves_in_any_shape() -> None:
    card = "4242 4242 4242 4242"
    fine = result().receipt.body
    r = Signer(ED).sign({**fine, "intent": {**fine["intent"], "reference": card}})
    assert code(lambda: html(r)) == "card_number"
    assert code(lambda: jws(r, ED, issuer=US, audience=SHOP, now=NOW)) == "card_number"
    assert code(lambda: payment_receipt_header(paid(rail_ref=card), method="card")) == "card_number"
    assert code(lambda: jws(result().receipt, ED, issuer=US, audience=SHOP, now=NOW,
                            rail_ref=card)) == "card_number"  # fmt: skip


def test_other_receipts_are_refused() -> None:
    bodies: list[Mapping[str, Any]] = [{}, {"schema": "scrumple.outcome/1", "intent": "pay_1"}]
    for b in bodies:
        r: Receipt = Signer(ED).sign(b)
        assert code(lambda r=r: html(r)) == "bad_receipt"


def test_every_shape_says_what_it_does_and_does_not_show() -> None:
    assert set(CONCLUDES) == {"jws", "ucp", "ap2", "x402", "mpp", "html"}


def test_an_unsigned_receipt_is_not_passed_on() -> None:
    r = replace(result().receipt, signature="")
    assert code(lambda: jws(r, ED, issuer=US, audience=SHOP, now=NOW)) == "unsigned"
    assert code(lambda: ucp_signal(r, ED, issuer=US, audience=SHOP, now=NOW)) == "unsigned"
    assert "Nobody signed this receipt" in html(r)


def test_our_own_readers_understand_what_we_send() -> None:
    sent = ucp_signal(result().receipt, EC, issuer=US, audience=SHOP, now=NOW)
    checkout = json.dumps({**ucp.EXAMPLE, "signals": sent}).encode()
    found = ucp.signals(checkout)
    assert read_ucp_signal(found, public_jwk(EC), audience=SHOP, now=NOW)["amount"] == 4200
    by_mpp = replace(paid(), intent=replace(INTENT, facts={"mpp_method": "card"}))
    _, value = payment_receipt_header(by_mpp, method="card")
    got = mpp.read_receipt(value, by_mpp.intent)
    assert (got.status, got.rail_ref, got.at) == ("succeeded", "tr_1", NOW)
