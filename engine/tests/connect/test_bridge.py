"""The bridge from the full engine's signed protocols to the payment core."""

from __future__ import annotations

from dataclasses import replace
from datetime import timedelta
from typing import Any

import pytest

from scruple.connect import Ask, ConnectError, Reading, Readings, guard_bridge
from scruple.connect.guard_bridge import mandate_for, normalise, read
from scruple.guard.mandate import IntentItem
from scruple.guard.protocols import ENCODERS, get_adapter
from scruple.guard.protocols.intent import Intent as Order
from scruple.guard.protocols.intent import merchant
from scruple.pay import Mandate, Scrumple
from tests.connect.purchase import ASK, MANDATE, NOW, SHOP, WHEN, Accounts, context, order, payload

SIGNED = ("ap2", "mastercard", "visa")  # the payer signs the limits
OTHERS = ("acp", "x402", "kyapay")
HOST = replace(ASK, host="shop-1.example")
DAY = timedelta(days=1)


def take(protocol: str, spec: Order, ask: Ask = HOST, mandate: Mandate = MANDATE) -> Reading:
    return read(protocol, payload(protocol, spec), context(spec), ask, mandate)


def verdict(reading: Reading, mandate: Mandate = MANDATE) -> str:
    readings = Readings()
    pay = Scrumple(mandate, facts=[Accounts(), readings], now=lambda: NOW)
    return pay.authorize(readings.add(reading)).decision.verdict


def refusal(call: Any, *args: Any, **kwargs: Any) -> str:
    with pytest.raises(ConnectError) as e:
        call(*args, **kwargs)
    return e.value.code


@pytest.mark.parametrize("protocol", SIGNED)
def test_the_signed_limits_become_a_mandate_that_pays(protocol: str) -> None:
    spec = order(per_txn_max=45_000_000, budget=60_000_000)
    n = normalise(protocol, payload(protocol, spec), context(spec), HOST)
    m = mandate_for(n, HOST, total_minor=6000)
    assert (m.per_payment_minor, m.total_minor, m.agent) == (4500, 6000, "agent-1")
    assert m.payees in ((), (SHOP, "other.example"))  # other names are mapped to ours
    assert verdict(take(protocol, spec, mandate=m), m) == "approve"
    assert mandate_for(n, HOST, total_minor=5000).total_minor == 5000


@pytest.mark.parametrize("protocol", OTHERS)
def test_limits_from_the_agents_side_make_no_mandate(protocol: str) -> None:
    spec = order()
    n = normalise(protocol, payload(protocol, spec), context(spec), HOST)
    assert refusal(mandate_for, n, HOST, total_minor=5000) == "not_principal"


def test_a_total_is_needed() -> None:
    spec = order()
    n = normalise("visa", payload("visa", spec), context(spec), HOST)
    bare = replace(n, constraints=replace(n.constraints, budget_max=None))
    assert refusal(mandate_for, bare, HOST) == "no_budget"
    nobody = replace(n, constraints=replace(n.constraints, merchants=()))
    assert refusal(mandate_for, nobody, HOST, total_minor=5000) == "nothing_allowed"


@pytest.mark.parametrize(
    "looser",
    [{"total_minor": 10_001}, {"max_payments": None}, {"max_payments": 2},
     {"period_ms": 86_400_000}, {"id": "m-2"}],
)  # fmt: skip
def test_a_mandate_looser_than_the_signature_is_refused(looser: dict[str, Any]) -> None:
    spec = order()
    assert refusal(take, "ap2", spec, mandate=replace(MANDATE, **looser)) == "budget_not_enforced"


@pytest.mark.parametrize("protocol", [*SIGNED, *OTHERS])
def test_a_changed_message_is_refused(protocol: str) -> None:
    spec = order()
    other = replace(spec, keyring=replace(spec.keyring, seed="someone else"))
    assert refusal(read, protocol, payload(protocol, other), context(spec), HOST, MANDATE) in (
        "protocol_check", "expired")  # fmt: skip
    assert refusal(read, protocol, {}, context(spec), HOST, MANDATE) in (
        "protocol_check", "card_number")  # fmt: skip


@pytest.mark.parametrize("protocol", ["ap2", "visa", "acp", "x402"])
def test_the_agent_who_signed_must_be_ours(protocol: str) -> None:
    ask, m = replace(HOST, agent="agent-2"), replace(MANDATE, agent="agent-2")
    assert refusal(take, protocol, order(), ask, m) == "wrong_agent"


@pytest.mark.parametrize("protocol", [*SIGNED, *OTHERS])
def test_a_message_pays_one_debt(protocol: str) -> None:
    spec = order()
    sent, ctx = payload(protocol, spec), context(spec)
    first = read(protocol, sent, ctx, HOST, MANDATE)
    assert read(protocol, sent, ctx, HOST, MANDATE).intent == first.intent  # a retry is fine
    other = replace(HOST, reference="PO-8")
    assert refusal(read, protocol, sent, ctx, other, MANDATE) == "replayed"


@pytest.mark.parametrize(
    ("protocol", "want"),
    # the first two sign a list of accounts; Visa names none, so a person has to look
    [("ap2", "stop"), ("mastercard", "stop"), ("visa", "hold")],
)
def test_money_to_someone_else_is_not_approved(protocol: str, want: str) -> None:
    reading, readings = take(protocol, order(payee_override="acct-mallory")), Readings()
    assert verdict(reading) == "stop"  # the payer's records know the seller's account
    no_records = Scrumple(MANDATE, facts=[readings], now=lambda: NOW)
    assert no_records.authorize(readings.add(reading)).decision.verdict == want


def test_a_broken_signed_limit_stops_the_payment() -> None:
    low = order(per_txn_max=40_000_000)
    n = get_adapter("visa").normalise(payload("visa", low), context(low).at(WHEN))
    assert n.payment.amount > (n.constraints.per_txn_max or 0)
    reading = take("visa", low)
    assert verdict(reading) == "stop"
    assert any("40.00 USD" in t.text for t in reading.terms)


@pytest.mark.parametrize("protocol", ["ap2", "mastercard"])
@pytest.mark.parametrize(("category", "most"), [("books", 9), ("office_supplies", 1)])
def test_a_cart_outside_the_signed_items_is_refused(
    protocol: str, category: str, most: int
) -> None:
    item = IntentItem(category=category, max_quantity=most, max_unit_minor=10**9)
    assert refusal(take, protocol, order(items=(item,))) == "protocol_check"


def test_a_finer_amount_than_the_currency_is_refused() -> None:
    spec = order(shipping=1)
    with pytest.raises((ConnectError, ValueError)):  # most encoders refuse to write it
        take("x402", spec)
    fine = replace(HOST, scale=6, lines=())
    assert take("x402", spec, fine).intent.amount_minor == 42_000_001


def test_a_plain_card_number_is_refused() -> None:
    spec = order()
    sent = payload("acp", spec)
    sent["delegate_payment"]["payment_method"]["card_number_type"] = "fpan"
    assert refusal(read, "acp", sent, context(spec), HOST, MANDATE) == "card_number"
    assert refusal(read, "swift", sent, context(spec), HOST, MANDATE) == "unsupported_protocol"


def test_an_authorization_outside_its_dates_is_expired() -> None:
    dates: list[dict[str, Any]] = [
        {"not_before": WHEN + DAY}, {"not_after": WHEN - timedelta(hours=1)}]  # fmt: skip
    for when in dates:
        for protocol in SIGNED:
            assert refusal(take, protocol, order(**when)) == "expired", protocol


def test_the_bridge_says_what_the_message_could_not() -> None:
    notes = " ".join(take("kyapay", order()).notes)
    assert "did not compare" in notes
    assert "agent's side" in notes
    assert merchant(1).host == "shop-1.example"


def test_what_the_parser_leaves_to_us(monkeypatch: pytest.MonkeyPatch) -> None:
    spec = order()
    n = normalise("visa", payload("visa", spec), context(spec), HOST)
    found = [n]
    monkeypatch.setattr(guard_bridge, "normalise", lambda *_: found[0])
    ask_someone = n.checks[0].model_copy(update={"outcome": "step_up"})
    found[0] = replace(n, checks=(ask_someone,))
    assert verdict(take("visa", spec)) == "hold"
    found[0] = replace(n, payment=replace(n.payment, tax=10_000))
    assert refusal(take, "visa", spec) == "cart_total"


@pytest.mark.parametrize("host", [None, "mallory.example"])
def test_a_message_from_another_site_says_so(host: str | None) -> None:
    """Only the agent's side signed an ACP message, so there the seller's name is a claim."""
    ask = replace(HOST, host=host)
    for protocol in (*SIGNED, "acp", "kyapay"):
        reading = take(protocol, order(), ask)
        assert "not one you know" in reading.notes[0]
        assert verdict(reading) == ("hold" if protocol == "acp" else "approve"), protocol
        assert not any("not one you know" in n for n in take(protocol, order()).notes)


def test_a_message_that_names_no_agent_says_so() -> None:
    spec = order()
    sent = ENCODERS["mastercard"](spec, None, mode="immediate")
    reading = read("mastercard", sent, context(spec), HOST, MANDATE)
    assert "does not say which agent" in reading.notes[0]
