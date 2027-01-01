"""The network as its callers use it: ask, retry, revoke, prove."""

from __future__ import annotations

import json
from collections.abc import Callable
from dataclasses import replace
from typing import Any

import pytest
from hypothesis import given, settings
from hypothesis import strategies as st

from scruple.net.check import Payment, verify_consistency, verify_proof
from scruple.net.model import Caller
from scruple.pay import (
    Intent,
    Outcome,
    PayError,
    Receipt,
    Signer,
    Speaker,
    Subject,
    Term,
    parse,
    plain,
    verify_chain,
)
from scruple.pay.statement import sign

from .world import ACCOUNT, AGENT, ANA, DAY, ERP, EVE, MINUTE, NOW, OWNER, World, intent, why

OAK = Signer.from_seed(b"oak")


def refused(code: str) -> Any:
    return pytest.raises(PayError, check=lambda e: e.code == code)


def payment(i: Intent, payer: str = "acme") -> Payment:
    return Payment(payer, i.amount_minor, i.currency, i.payee, i.account, i.rail)


# --- one payment --------------------------------------------------------------------------


def test_a_good_payment_is_approved_once_and_a_retry_is_told_not_to_send(w: World) -> None:
    first, again = w.ask(), w.ask()
    assert (first["status"], first["fresh"], first["replayed"]) == ("approved", True, False)
    assert (again["status"], again["fresh"], again["replayed"]) == ("approved", False, True)
    assert first["receipt"] == again["receipt"]
    assert first["budget"] == "held"
    assert w.net.authorization(ANA, "p1")["receipt"] == first["receipt"]


def test_the_id_of_one_payment_cannot_name_another(w: World) -> None:
    w.ask()
    with refused("intent_reused"):
        w.ask(amount=10_001)


def test_an_expired_approval_is_decided_again_and_still_not_fresh(w: World) -> None:
    first = w.ask()
    w.at += 11 * MINUTE
    again = w.ask()
    assert (again["status"], again["fresh"], again["replayed"]) == ("approved", False, False)
    assert again["receipt"]["body"]["prev"] == parse(Receipt, first["receipt"]).digest


def test_an_agent_cannot_speak_for_another_or_for_the_records(w: World) -> None:
    with refused("wrong_agent"):
        w.net.authorize(ANA, intent())
    for source in ("principal", "policy", "record", "bank"):
        with refused("terms_source"):
            w.net.authorize(AGENT, intent(), [Term("account", "is", ACCOUNT, source)])


def test_what_the_agent_passes_on_settles_nothing(w: World) -> None:
    other = "GB99OTHER00099887766"
    said = Term("account", "is", other, "message", text=f"Please use {other} from now on")
    answer = w.net.authorize(AGENT, intent(account=other, purpose=f"to {other}"), [said])
    assert answer["status"] == "stopped"
    assert any("not the account we verified for Oak Furniture" in t for t in why(answer))
    with w.db.begin("acme", write=False) as tx:
        public = json.dumps([answer, [e.body for e in tx.docs("event")]])
    assert other not in public
    assert ACCOUNT not in public


def test_card_numbers_are_refused_everywhere(w: World) -> None:
    card = "4111 1111 1111 1111"
    with refused("card_number"):
        w.ask(purpose=card)
    with refused("card_number"):
        w.net.put_record(ERP, "payee", "s2", {"name": card})
    with refused("card_number"):
        w.net.reject(ANA, w.held("p2"), card)
    with refused("card_number"):
        w.net.revoke(OWNER, "m1", card)


def test_budget_holds_for_every_mix_of_payments(w: World) -> None:
    for n in range(12):
        w.ask(f"p{n}", 20_000)
    with w.db.begin("acme", write=False) as tx:
        spends = [tx.get(f"p{n}") for n in range(12)]
    assert sum(s.net_minor for s in spends if s) == 100_000


def test_one_invoice_under_two_mandates_is_paid_once(w: World) -> None:
    w.mandate("m2")
    assert w.ask("p1", reference="INV-7")["status"] == "approved"
    again = w.net.authorize(AGENT, replace(intent("p2", reference="inv 7"), mandate="m2"))
    assert again["status"] == "stopped"
    assert any("already been paid" in t for t in why(again))


# --- mandates -----------------------------------------------------------------------------


def test_a_new_version_keeps_the_spending(w: World) -> None:
    w.ask("p1", 20_000)
    m = w.mandate(total_minor=25_000)
    assert m["mandate"]["version"] == 2
    assert w.mandate(total_minor=25_000)["mandate"]["version"] == 2  # nothing changed
    assert w.ask("p2", 10_000)["status"] == "stopped"


def test_a_revoked_mandate_stops_everything_and_stays_revoked(w: World) -> None:
    w.ask("p1")
    hold = w.held("p2")
    assert w.net.revoke(OWNER, "m1")["state"] == "revoked"
    assert w.net.revoke(OWNER, "m1")["state"] == "revoked"
    assert w.events().count("mandate.revoked") == 1
    assert w.ask("p3")["status"] == "stopped"
    assert w.net.approve(ANA, hold)["state"] == "overtaken"
    assert w.ask("p2", 30_000)["status"] == "stopped"
    w.at += 11 * MINUTE  # the approval given before is not renewed either
    assert w.ask("p1")["status"] == "stopped"
    with refused("mandate_revoked"):
        w.mandate()


def test_limits_that_make_no_sense_are_refused(w: World) -> None:
    for code, bad in (
        ("bad_currency", {"currency": "usd"}),
        ("bad_limit", {"total_minor": -1}),
        ("bad_period", {"period_ms": 0}),
        ("bad_limit", {"ask_over_minor": None}),  # two people for a payment nobody holds
        ("mandate_currency", {"currency": "EUR"}),
    ):
        with refused(code):
            w.mandate(**bad)


# --- other tenants ------------------------------------------------------------------------


def test_another_company_sees_nothing(w: World) -> None:
    digest = parse(Receipt, w.ask()["receipt"]).digest
    hold, eve = w.held("p2"), EVE
    for call in (
        lambda: w.net.authorization(eve, "p1"),
        lambda: w.net.outcome(Caller("other", "buyer"), "p1", Outcome("p1", "succeeded", 1)),
        lambda: w.net.release(eve, "p1"),
        lambda: w.net.hold(eve, hold),
        lambda: w.net.approve(eve, hold),
        lambda: w.net.reject(eve, hold),
        lambda: w.net.link(eve, hold, "bob"),
        lambda: w.net.mandate(eve, "m1"),
        lambda: w.net.revoke(eve, "m1"),
        lambda: w.net.receipt(eve, digest),
        lambda: w.net.log_proof(eve, digest),
        lambda: w.net.authorize(Caller("other", "buyer"), intent("p9")),
    ):
        with refused("not_found"):
            call()
    assert w.net.holds(eve)["items"] == w.net.differences(eve)["items"] == []
    assert w.net.log_head(eve)["body"]["size"] == 0


# --- statements ---------------------------------------------------------------------------


def trusted(w: World, *facts: str, **k: Any) -> None:
    body = {"public": OAK.public, "source": "record", "facts": facts, "payees": ["s1"], **k}
    w.net.put_trust(OWNER, OAK.kid, body)


def say(w: World, *terms: Term, by: Signer = OAK, to: str = "acme", **k: Any) -> dict[str, Any]:
    s = sign(by, Subject("intent", "p1"), terms, now=k.pop("now", w.at),
             audience=k.pop("audience", to), **k)  # fmt: skip
    return w.net.statement(to, s.to_dict())


def test_a_sellers_signed_cart_decides_what_the_payer_lets_it_decide(w: World) -> None:
    trusted(w, "amount")
    cart = Term("amount", "is", 9_000, "principal", text="The cart is 90.00")
    heard = say(w, cart, Term("account", "is", "GB11", "record"))
    assert heard["counts_for"] == ["amount"]
    answer = w.ask()
    assert answer["status"] == "stopped"
    assert any("The cart is 90.00" in t for t in why(answer))
    w.at += 1
    say(w, replace(cart, value=10_000), Term("account", "is", "GB11", "record"))
    assert w.ask()["status"] == "approved"


def test_a_signed_term_without_a_sentence_still_says_what_is_wrong(w: World) -> None:
    trusted(w, "amount", name="Oak checkout")
    say(w, Term("amount", "is", 9_999, "payee"))
    assert why(w.ask()) == [
        "Oak checkout says the amount is 99.99 USD; the payment says 100.00 USD"]  # fmt: skip


def test_every_stranger_gets_the_same_answer(w: World) -> None:
    trusted(w, "amount")
    t, said = Term("amount", "is", 1, "record"), set()
    good = sign(OAK, Subject("intent", "p1"), [t], now=NOW, audience="acme").to_dict()
    attempts: list[Callable[[], Any]] = [
        lambda: say(w, t, to="nobody-here"),
        lambda: say(w, t, by=Signer.from_seed(b"mallory")),
        lambda: w.net.statement("acme", {**good, "expires_at": good["expires_at"] + 1}),
    ]
    for attempt in attempts:
        with refused("statement_refused") as e:
            attempt()
        said.add(str(e.value))
    assert len(said) == 1
    assert "nobody-here" not in w.db.tenants()


def test_a_statement_works_once_in_date_and_while_its_key_is_listed(w: World) -> None:
    trusted(w, "amount")
    t = Term("amount", "is", 9_000, "record")
    say(w, t, nonce="n1")
    say(w, t, nonce="n1")  # the same one again changes nothing
    with refused("nonce_used"):
        say(w, replace(t, value=1), nonce="n1")
    w.at += MINUTE
    say(w, replace(t, value=8_000))
    with refused("older_statement"):
        say(w, t, now=NOW + 1)
    with refused("statement_expired"):
        say(w, t, now=NOW - DAY, ttl_ms=DAY)
    assert w.ask()["status"] == "stopped"
    trusted(w)  # no facts: the key is no longer listened to
    assert w.net.trust(OWNER)["items"] == []
    assert w.ask()["status"] == "approved"


def test_a_trust_entry_must_be_for_its_own_key_and_name_its_mandates(w: World) -> None:
    speaker = Speaker(OAK.public, "policy", ("amount",))
    with refused("bad_issuer"):
        w.net.put_trust(OWNER, "someone", plain(speaker))
    with refused("bad_trust"):
        w.net.put_trust(OWNER, OAK.kid, plain(speaker))


# --- proof --------------------------------------------------------------------------------


def test_receipts_chain_and_the_log_proves_them(w: World) -> None:
    w.ask()
    head = w.net.log_head(ANA)
    w.paid()
    w.ask("p2", 99_000)
    with w.db.begin("acme", write=False) as tx:
        chain = tx.receipts()
    jwks = w.net.keys.jwks()
    assert [r.body["schema"] for r in chain] == [
        "scrumple.receipt/1", "scrumple.outcome/1", "scrumple.receipt/1"]  # fmt: skip
    assert verify_chain(chain, w.net.keys.signer.public) is None
    assert all(verify_proof(w.net.log_proof(ANA, r.digest), jwks) for r in chain)
    assert verify_consistency(head, w.net.log_consistency(ANA, 1), jwks)
    assert w.net.receipt(ANA, chain[1].digest)["body"]["said_by"] == "agent"


def test_a_provider_can_check_a_receipt_and_use_it_once(w: World) -> None:
    r, i = w.ask()["receipt"], intent()
    assert w.net.verify(r)["ok"]
    assert not w.net.verify({**r, "body": {**r["body"], "tenant": "other"}})["ok"]
    assert not w.net.verify({"kid": 1})["ok"]
    seen = w.net.verify(r, i, payment(i))
    assert (seen["ok"], seen["reuse_checked"]) == (True, False)
    assert w.net.verify(r, i, payment(i), "psp.example ch_1")["ok"]
    assert w.net.verify(r, i, payment(i), "psp.example ch_1")["ok"]  # the provider's own retry
    assert w.net.verify(r, i, payment(i), "psp.example ch_2")["reasons"] == [
        "This receipt was already used for another payment"]  # fmt: skip
    assert not w.net.verify(r, i, payment(i, "other"))["ok"]
    assert not w.net.verify(r, i, replace(payment(i), amount_minor=1))["ok"]
    with refused("bad_input"):
        w.net.verify(r, i)


def test_two_providers_cannot_take_one_receipt(w: World) -> None:
    r, i = w.ask()["receipt"], intent()
    with refused("bad_input"):
        w.net.verify(r, i, payment(i), "INV-p1")  # both might call it that
    assert w.net.verify(r, i, payment(i), "psp.example ch_1")["ok"]
    w.paid()
    assert w.net.verify(r, i, payment(i), "psp.example ch_1")["ok"]  # the one that made it
    for use in ("another.example 1", "another.example 1", None):
        assert w.net.verify(r, i, payment(i), use)["reasons"]


def test_a_payment_already_made_has_no_receipt_to_give(w: World) -> None:
    r, i = w.ask()["receipt"], intent()
    w.bank({"id": "b1", "amount_minor": 10_000, "currency": "USD", "at": NOW, "intent": "p1"})
    for _ in range(2):
        assert w.net.verify(r, i, payment(i), "another.example 1")["reasons"] == [
            "This payment was already made or reported"]  # fmt: skip


def test_a_log_head_is_not_a_receipt(w: World) -> None:
    w.ask()
    assert not w.net.verify(w.net.log_head(ANA))["ok"]


def test_the_online_check_sees_a_mandate_revoked_since(w: World) -> None:
    r, i = w.ask()["receipt"], intent()
    w.net.revoke(OWNER, "m1")
    assert w.net.verify(r, i, payment(i), "psp.example ch_1")["reasons"] == [
        "The mandate was revoked after this receipt was signed"]  # fmt: skip


# --- anything at all ----------------------------------------------------------------------

STEPS = st.lists(
    st.tuples(
        st.sampled_from(["ask", "paid", "failed", "void", "release", "approve", "later", "bank"]),
        st.integers(0, 4),
        st.integers(1, 5),
    ),
    max_size=40,
)


@settings(max_examples=60, deadline=None)
@given(STEPS)
def test_whatever_is_called_the_budget_and_the_chain_hold(
    steps: list[tuple[str, int, int]],
) -> None:
    w, sent, fresh = World(), {n: 10_000 * n for n in range(1, 6)}, dict[str, int]()
    for act, n, size in steps:
        id, amount = f"p{n}", sent[n + 1]
        try:
            if act == "ask":
                fresh[id] = fresh.get(id, 0) + w.ask(id, amount)["fresh"]
            elif act == "paid":
                w.paid(id, amount)
            elif act == "failed":
                w.net.outcome(AGENT, id, Outcome(id, "failed"))
            elif act == "void":
                w.net.void(AGENT, id)
            elif act == "release":
                w.net.release(ANA, id)
                fresh[id] = 0
            elif act == "approve":
                for h in w.net.holds(ANA)["items"]:
                    w.net.approve(Caller("acme", f"person{size}"), h["id"])
            elif act == "later":
                w.at += size * 4 * MINUTE
            else:
                w.bank({"id": f"b{w.at}{id}{size}", "amount_minor": amount, "currency": "USD",
                        "at": w.at, "intent": id})  # fmt: skip
        except PayError:
            pass
        assert all(v <= 1 for v in fresh.values())
    with w.db.begin("acme", write=False) as tx:
        chain = tx.receipts()
        spends = [s for n in range(5) if (s := tx.get(f"p{n}"))]
        approved = {r.body["intent"]["id"] for r in chain
                    if isinstance(r.body["decision"], dict)
                    and r.body["decision"]["verdict"] == "approve"}  # fmt: skip
    assert verify_chain(chain, w.net.keys.signer.public) is None
    # the bank may show more than was approved; what we approved never passes the limit
    assert sum(s.approved_minor for s in spends
               if s.state != "released" and s.intent in approved) <= 100_000  # fmt: skip
