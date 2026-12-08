"""Guard kit plans: how many pre-flight checks a month are free, and the list price of a
check after that. Every limit the kit enforces or reports is read from here, and the
numbers themselves come from the one plan table (`scruple.accounts.plans`).

The price is for pricing copy and local usage estimates only. Nothing in the kit
charges, calls a billing service or blocks a payment because of a plan: past the free
allowance a check still runs and its decision carries a `metered` flag
(`scruple.guard.kit.metering`).
"""

from __future__ import annotations

from dataclasses import dataclass
from decimal import Decimal
from typing import Final

from scruple.accounts import plans as table

DEFAULT_PLAN: Final = "developer"


@dataclass(frozen=True)
class Plan:
    """A plan: `free_checks_per_month` checks per calendar month (UTC) at no charge,
    then `price_per_check_usd` per check (list price, for copy and estimates)."""

    name: str
    free_checks_per_month: int
    price_per_check_usd: Decimal

    def __post_init__(self) -> None:
        if not self.name:
            raise ValueError("a plan needs a name")
        if self.free_checks_per_month < 0:
            raise ValueError("free_checks_per_month must be at least 0")
        if self.price_per_check_usd < 0:
            raise ValueError("price_per_check_usd must be at least 0")

    def billable(self, checks: int) -> int:
        """Checks in a month beyond the free allowance."""
        return max(0, checks - self.free_checks_per_month)

    def estimate_usd(self, checks: int) -> Decimal:
        """List-price estimate for `checks` checks in one month (not an invoice)."""
        return self.billable(checks) * self.price_per_check_usd


DEVELOPER: Final = Plan(
    name=DEFAULT_PLAN,
    free_checks_per_month=table.GUARD_FREE_CHECKS_PER_MONTH,
    price_per_check_usd=table.GUARD_PRICE_PER_CHECK_USD,
)

PLANS: Final[dict[str, Plan]] = {DEVELOPER.name: DEVELOPER}


def get_plan(plan: Plan | str) -> Plan:
    """A `Plan` as given, or the named one from `PLANS`."""
    if isinstance(plan, Plan):
        return plan
    try:
        return PLANS[plan]
    except KeyError:
        raise ValueError(f"unknown plan {plan!r}; choose from {', '.join(PLANS)}") from None


__all__ = ["DEFAULT_PLAN", "DEVELOPER", "PLANS", "Plan", "get_plan"]
