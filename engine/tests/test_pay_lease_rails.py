"""The same lease as a limit on three rails. Nothing may round, and nothing may add up to
more than the lease."""

from __future__ import annotations

from typing import Any

import pytest

from scruple.pay import PayError
from scruple.pay.lease import Lease
from scruple.pay.lease_rails import card_limit, mpp_session, x402_deposit


def lease(**kw: Any) -> Lease:
    base: dict[str, Any] = {
        "id": "L1", "mandate": "m1", "mandate_version": 1, "policy": "default@1",
        "agent": "buyer", "holder_key": "k", "currency": "USD", "decimals": 2, "scale": 2,
        "limit_minor": 1_000, "per_payment": 500, "payees": (("api", "0xabc"),),
        "rail": "stablecoin", "not_before": 0, "not_after": 9, "skew_ms": 0, "max_count": 10,
    }  # fmt: skip
    return Lease(**(base | kw))


def test_a_ten_dollar_lease_is_ten_dollars_on_every_rail() -> None:
    x = x402_deposit(lease())
    assert (x["deposit"], x["maxAmountPerRequest"]) == ("10000000", "50000")
    assert x["payTo"] == "0xabc"
    assert x["salt"] != x402_deposit(lease(id="L2"))["salt"]
    m = mpp_session(lease())
    assert (m["deposit"], m["maxAmountPerRequest"]) == ("10000000", "50000")
    c = card_limit(lease(rail="card"))["spending_controls"]["spending_limits"]
    assert c == [{"amount": 1_000, "interval": "all_time"},
                 {"amount": 5, "interval": "per_authorization"}]  # fmt: skip


def test_money_already_counted_in_token_units_is_not_multiplied_again() -> None:
    x = x402_deposit(lease(currency="USDC", decimals=6, scale=0))
    assert (x["deposit"], x["maxAmountPerRequest"]) == ("1000", "500")


def test_mpp_warns_about_parts_of_a_cent_only_when_there_can_be_some() -> None:
    assert mpp_session(lease())["warnings"]
    assert mpp_session(lease(scale=0))["warnings"] == []


@pytest.mark.parametrize("rail", [x402_deposit, mpp_session])
@pytest.mark.parametrize(
    ("change", "code"),
    [
        ({"payees": (("a", "0x1"), ("b", "0x2"))}, "one_payee"),
        ({"payees": (("a", ""),)}, "one_payee"),
        ({"currency": "JPY", "decimals": 0}, "no_token"),
        ({"scale": 5, "per_payment": 1}, "inexact_amount"),
    ],
)
def test_a_deposit_is_refused_when_it_would_not_be_the_same_limit(
    rail: Any, change: dict[str, Any], code: str
) -> None:
    with pytest.raises(PayError) as e:
        rail(lease(**change))
    assert e.value.code == code


@pytest.mark.parametrize("per_payment", [50, 101])
def test_a_card_limit_cannot_hold_part_of_a_cent(per_payment: int) -> None:
    with pytest.raises(PayError) as e:
        card_limit(lease(rail="card", per_payment=per_payment))
    assert e.value.code == "inexact_amount"


@pytest.mark.parametrize(
    ("rail", "on"), [(x402_deposit, "card"), (mpp_session, "card"), (card_limit, "stablecoin")]
)
def test_a_lease_is_set_up_only_on_its_own_rail(rail: Any, on: str) -> None:
    with pytest.raises(PayError) as e:
        rail(lease(rail=on))
    assert e.value.code == "wrong_rail"
