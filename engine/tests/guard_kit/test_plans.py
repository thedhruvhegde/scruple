"""Plan limits: the one typed module the kit reads its allowance and list price from."""

from __future__ import annotations

from decimal import Decimal

import pytest

from scruple.guard.kit.plans import DEFAULT_PLAN, DEVELOPER, PLANS, Plan, get_plan


def test_developer_plan_is_the_default() -> None:
    assert DEFAULT_PLAN == "developer" and PLANS[DEFAULT_PLAN] is DEVELOPER
    assert DEVELOPER.free_checks_per_month == 10_000
    assert DEVELOPER.price_per_check_usd == Decimal("0.01")


def test_billable_and_estimate() -> None:
    assert DEVELOPER.billable(0) == 0
    assert DEVELOPER.billable(10_000) == 0
    assert DEVELOPER.billable(10_001) == 1
    assert DEVELOPER.estimate_usd(10_000) == Decimal("0.00")
    assert DEVELOPER.estimate_usd(12_500) == Decimal("25.00")


def test_get_plan() -> None:
    p = Plan("custom", 5, Decimal("0.02"))
    assert get_plan(p) is p
    assert get_plan("developer") is DEVELOPER
    with pytest.raises(ValueError, match="unknown plan"):
        get_plan("enterprise-unlimited")


@pytest.mark.parametrize(
    ("name", "free", "price"),
    [("", 1, Decimal("0.01")), ("x", -1, Decimal("0.01")), ("x", 1, Decimal("-0.01"))],
)
def test_plan_validation(name: str, free: int, price: Decimal) -> None:
    with pytest.raises(ValueError):
        Plan(name, free, price)
