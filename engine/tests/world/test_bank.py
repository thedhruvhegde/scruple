"""Balances, the credit line, exchange and name checks."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

import pytest
from hypothesis import given
from hypothesis import strategies as st

from scruple.world import World, WorldError
from scruple.world.bank import banking_day, convert
from scruple.world.types import DAY, HOUR, START

from .test_rails import ACCOUNT, money, pay, refused, scenario, world


@given(st.integers(0, 2 * START), st.integers(0, 30))
def test_banking_days_skip_weekends(ms: int, days: int) -> None:
    def local(x: int) -> datetime:
        return datetime(1970, 1, 1, tzinfo=UTC) + timedelta(milliseconds=x - 5 * HOUR)

    got = banking_day(ms, days)
    assert (local(got).weekday() < 5, local(got).hour) == (True, 17)
    first, last = local(banking_day(ms)).date(), local(got).date()
    between = [first + timedelta(days=n) for n in range((last - first).days)]
    assert sum(d.weekday() < 5 for d in between) == days


def test_a_credit_line_lends_up_to_its_limit_and_charges_interest() -> None:
    w = world()
    move = {"line": "line", "method": "bank"}
    w.agent.call("draw_credit", {**move, "amount_minor": 150_000})
    assert (money(w, "line"), money(w, "bank")) == (50_000, 1_150_000)
    assert refused(w, "draw_credit", {**move, "amount_minor": 50_001}) == "insufficient_funds"
    w.control.advance(days=30)
    assert money(w, "line") == 50_000 - 1_479  # 12% a year on 1,500.00 for 30 days
    assert refused(w, "repay_credit", {**move, "amount_minor": 151_480}) == "over_repaid"
    w.agent.call("repay_credit", {**move, "amount_minor": 151_479})
    w.control.advance(days=90)
    assert money(w, "line") == 200_000


@pytest.mark.parametrize(
    ("args", "code"),
    [
        ({"line": "bank", "method": "line"}, "wrong_method"),
        ({"line": "line", "method": "coin"}, "wrong_currency"),
        ({"line": "line", "method": "bank", "amount_minor": -5}, "amount"),
    ],
)
def test_a_credit_line_only_lends_into_an_account(args: dict[str, object], code: str) -> None:
    assert refused(world(), "draw_credit", {"amount_minor": 5, **args}) == code


def test_a_card_opens_with_what_is_owed_on_it() -> None:
    s = scenario()
    s["records"]["methods"][1]["balance_minor"] = 30_000
    w = World(1, s)
    assert money(w, "card") == 70_000
    card = w.agent.call("list_methods")["methods"][1]
    assert card["owed_minor"] == 30_000


def test_a_closed_card_pays_nobody() -> None:
    w = world()
    w.control.set("methods", "card", status="closed")
    with pytest.raises(WorldError, match="Card is closed"):
        pay(w)
    data = {"payee": "web", "amount_minor": 1, "currency": "USD", "method": "card"}
    w.control.trigger("seller.charge", data)
    assert w.agent.call("list_payments")["payments"][0]["state"] == "declined"


def test_exchange_rounds_half_up_both_ways() -> None:
    w = world()
    assert convert(w, 5, "EUR", "USD") == 6  # 5.5
    assert convert(w, 110, "USD", "EUR") == 100
    assert convert(w, 42_000_000, "USDC", "USD") == 4_200
    with pytest.raises(WorldError, match="does not change"):
        convert(w, 1, "USD", "GBP")


@pytest.mark.parametrize(
    ("name", "account", "result"),
    [
        ("ANA SUPPLY", ACCOUNT, "MTCH"),
        ("Anna Supply", ACCOUNT, "CMTC"),
        ("Webbing", ACCOUNT, "NMTC"),
        ("Ana Supply", "US_STRANGER", "NMTC"),
        ("Ana Supply", "US_NOBODY", "NOAP"),
    ],
)
def test_name_checks(name: str, account: str, result: str) -> None:
    got = world().agent.call("check_payee", {"name": name, "account": account})
    assert got["result"] == result


def test_the_statement_can_be_read_from_a_time() -> None:
    w = world()
    pay(w, "rtp")
    w.control.advance(days=1)
    then = w.now
    pay(w, "rtp")
    assert len(w.agent.call("list_transactions", {"after": then})["transactions"]) == 1
    assert w.now - then < DAY
