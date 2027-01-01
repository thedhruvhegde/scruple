from __future__ import annotations

from typing import Any

import pytest

from scruple.connect import Ask, ConnectError, Reading, Readings, intent_for, purchase, wire
from scruple.pay import Line, Term

CARD = "4242 4242 4242 4242"  # the published test number
ASK = Ask(agent="agent-1", mandate="m-1", now=1_798_761_600_000)


def code(f: Any, *args: Any) -> str:
    with pytest.raises(ConnectError) as e:
        f(*args)
    assert "4242" not in str(e.value)
    return e.value.code


@pytest.mark.parametrize(
    ("data", "want"),
    [
        ('{"a":1,"a":2}', "duplicate_field"),
        ('{"a":NaN}', "bad_json"),
        ("[" * 100_000, "bad_json"),
        ('{"a":' * 50 + "1" + "}" * 50, "too_deep"),
        ("[]", "bad_json"),
        (b"\xff", "bad_json"),
        ('{"a":"\\ud800"}', "bad_text"),
        ('{"a":["x ' + CARD + '"]}', "card_number"),
        ('{"' + CARD + '":1}', "card_number"),
        ('{"a":4242424242424242}', "card_number"),
        ({"a": 1.5}, "float"),
        ("x" * (wire.MAX_BYTES + 1), "too_large"),
    ],
)
def test_hostile_json_is_refused(data: Any, want: str) -> None:
    assert code(wire.load, data) == want


def test_ordinary_ids_times_and_addresses_pass() -> None:
    wire.load({"at": 1_798_761_600_000, "to": "0x" + "4242424242424242" * 2, "ref": "INV-20261"})


def test_money_is_exact_or_refused() -> None:
    assert wire.major("42.00", "USD") == 4200
    assert wire.major("42.0000", "USD") == 4200
    assert wire.major("42", "JPY") == 42
    assert wire.major("1.234", "KWD") == 1234
    assert wire.atomic("42000000", 6, "USD") == 4200
    assert code(wire.atomic, "1200", 6, "USD") == "inexact_amount"
    assert code(wire.major, "0.5", "JPY") == "inexact_amount"
    assert code(wire.atomic, "9" + "0" * 77, 6, "USD") == "amount"
    for bad in ("1,000.00", "-1", "+1", "1e3", "01", "", " 1", "\u0661", 1, 1.0, None, True):
        assert code(wire.major, bad, "USD") == "amount"
    for bad in (-1, 1.0, True, "1", 10**16):
        assert code(wire.minor, bad) == "amount"
    assert code(wire.currency, "XXX") == "currency"


def test_account_reference_is_stable_and_keyed() -> None:
    a = wire.account_ref("DE89 3704 0044 0532 0130 00", b"k" * 16)
    assert a == wire.account_ref("de89370400440532013000", b"k" * 16)
    assert a != wire.account_ref("DE89370400440532013000", b"j" * 16)
    assert a.endswith("_3000") and "0440532" not in a
    assert code(wire.account_ref, "1", b"short") == "weak_key"


def test_one_debt_has_one_id_whatever_carries_it() -> None:
    ask = Ask("agent-1", "m-1", ASK.now, reference="INV-7", payees={"0xabc": "acme"})
    card = intent_for(ask, amount_minor=5, currency="USD", payee="acme", rail="card",
                      reference="cs_1")  # fmt: skip
    coin = intent_for(ask, amount_minor=5, currency="USD", payee="0xabc", rail="stablecoin",
                      account="0xabc")  # fmt: skip
    assert card.id == coin.id and card.reference == "INV-7"
    assert purchase(card) == purchase(coin)


def test_a_payment_needs_a_debt_and_the_cart_asked_for() -> None:
    def go(ask: Ask, **kw: Any) -> None:
        intent_for(ask, currency="USD", payee="p", rail="card", **{"amount_minor": 1, **kw})

    assert code(lambda: go(ASK)) == "no_payment_id"
    assert code(lambda: go(ASK, reference="r", amount_minor=0)) == "amount"
    other = Ask("agent-1", "m-1", 0, lines=(Line("chair", 2),))
    assert code(lambda: go(other, reference="r", lines=(Line("chair", 20),))) == "cart_mismatch"


def test_terms_come_back_only_for_the_payment_they_were_read_with() -> None:
    kw: dict[str, Any] = {"currency": "USD", "payee": "p", "rail": "card", "reference": "r"}
    a, b = (intent_for(ASK, amount_minor=n, **kw) for n in (1, 2))
    term = Term("amount", "at_most", 1, "principal")
    shelf = Readings(limit=1)
    assert shelf.add(Reading("x", "1", a, (term,))) == a
    assert shelf.terms(a) == (term,) and shelf.terms(b) == ()
    shelf.add(Reading("x", "1", b, (term,)))
    assert shelf.terms(a) == ()


def test_required_fields_are_checked_for_shape() -> None:
    obj: dict[str, Any] = {"s": "x", "t": {"a": 1}, "r": [{"a": 1}], "n": 1}
    assert (wire.text(obj, "s"), wire.table(obj, "t"), wire.rows(obj, "r")) == (
        "x", {"a": 1}, [{"a": 1}])  # fmt: skip
    for f in (wire.text, wire.table, wire.rows):
        assert code(f, obj, "n") == code(f, obj, "missing") == "bad_field"
    wire.screen({"trace": "4242424242424242"}, skip=frozenset({"trace"}))
    assert code(wire.atomic, 5, 6, "USD") == code(wire.atomic, "5", 99, "USD") == "amount"
    assert code(wire.account_ref, " - ", b"k" * 16) == "bad_field"


@pytest.mark.parametrize("before", ["7 ", "INV 12-", "2027 01 ", "x", ""])
def test_a_card_number_is_found_next_to_other_numbers(before: str) -> None:
    found = wire.has_card_number(f"{before}{CARD} 99")
    assert found == (before != "x")
    assert not wire.has_card_number("1" * 100_000)


def test_a_skipped_field_is_still_checked_for_everything_else() -> None:
    skip = frozenset({"trace"})
    for bad, code in (("\ud800", "bad_text"), ({"x": "4242424242424242"}, "card_number")):
        with pytest.raises(ConnectError) as e:
            wire.screen({"trace": bad}, skip=skip)
        assert e.value.code == code
