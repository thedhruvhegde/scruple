"""The price catalogue: every product, price, meter, coupon and fixed-fee offer Scrumple
sells through Stripe, in one typed module.

`scrumple billing catalog sync` (`scruple.billing.sync`) makes a Stripe account match
this module; Checkout (`scruple.billing.checkout`) and the webhook handler
(`scruple.billing.webhooks`) find prices by their `lookup_key`, never by a Stripe id,
so the same code runs against a test-mode and a live-mode account.

Subscriptions (USD, list prices):

| plan | price | Stripe price |
|---|---|---|
| Startup | $2,000 a month, annual commitment | `scrumple_startup_monthly` (licensed, monthly) |
| Growth | $6,000 a month, annual commitment | `scrumple_growth_monthly` (licensed, monthly) |

Both plans carry the metered Guard price: the first 10,000 checks a month are free,
then $0.01 a check, then $0.005 a check above 1,000,000 checks a month (graduated
tiers, so each check is priced by the tier it falls in). The free allowance and the
first paid rate are the Guard kit's own (`scruple.guard.kit.plans.DEVELOPER`).

The base prices bill monthly so the subscription and its metered Guard line share one
billing interval (a Checkout subscription needs that). The annual commitment is a
contract term recorded in the price and product metadata (`commitment=annual`), not
enforced by Stripe.

CI cases are metered (`scrumple_ci_cases`) so usage shows on the customer's Stripe
record, but no CI overage price exists: there is no list price for one yet. Add a
`PriceSpec` here when there is.

Fixed-fee offers (docs/OFFERS.md) are invoice items an admin creates with
`scrumple billing offer invoice`; the amount is quoted per engagement inside the
offer's range. The design-partner coupon is 50% off the subscription fee for six
months; it does not discount metered usage.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from decimal import ROUND_HALF_UP, Decimal
from enum import StrEnum
from typing import Final, Literal

from scruple.ci.plans import Plan
from scruple.guard.kit.plans import DEVELOPER

CURRENCY: Final = "usd"
CENTS: Final = Decimal(100)


class UsageMeter(StrEnum):
    """The usage meters of the accounts module's `UsageSink` (`UsageEvent.meter`)."""

    CI_CASES = "ci_cases"
    GUARD_CHECKS = "guard_checks"
    REDTEAM_RUNS = "redteam_runs"
    AUDIT_RUNS = "audit_runs"


@dataclass(frozen=True)
class ProductSpec:
    id: str  # a Stripe product id we choose, so sync finds it by id
    name: str
    description: str
    metadata: dict[str, str] = field(default_factory=dict)


@dataclass(frozen=True)
class MeterSpec:
    """A Stripe billing meter: sums `value` per customer (`stripe_customer_id`)."""

    meter: UsageMeter
    event_name: str
    display_name: str
    customer_key: str = "stripe_customer_id"
    value_key: str = "value"


@dataclass(frozen=True)
class Tier:
    """A graduated tier: `unit_cents` per unit up to and including `up_to` (None: no cap)."""

    up_to: int | None
    unit_cents: Decimal


@dataclass(frozen=True)
class PriceSpec:
    lookup_key: str
    product: str
    nickname: str
    interval: Literal["month", "year"] = "month"
    unit_amount: int | None = None  # cents, for a licensed (flat) price
    tiers: tuple[Tier, ...] = ()  # for a metered, graduated price
    meter: str | None = None  # the meter's event name, for a metered price
    metadata: dict[str, str] = field(default_factory=dict)

    def __post_init__(self) -> None:
        if (self.unit_amount is None) == (not self.tiers):
            raise ValueError(f"{self.lookup_key}: give unit_amount or tiers, not both")
        if self.tiers and self.meter is None:
            raise ValueError(f"{self.lookup_key}: a tiered price here is metered")
        if self.tiers and self.tiers[-1].up_to is not None:
            raise ValueError(f"{self.lookup_key}: the last tier must be open-ended")

    @property
    def metered(self) -> bool:
        return self.meter is not None


@dataclass(frozen=True)
class CouponSpec:
    id: str
    name: str
    percent_off: Decimal
    duration_in_months: int
    applies_to_products: tuple[str, ...]


@dataclass(frozen=True)
class PlanSpec:
    plan: Plan
    name: str
    monthly_usd: int
    base_price: str  # lookup key of the subscription fee
    metered_prices: tuple[str, ...]  # lookup keys added to the subscription, no quantity
    commitment: Literal["annual"] = "annual"


@dataclass(frozen=True)
class OfferSpec:
    """A fixed-fee engagement, invoiced once at a quoted amount within its range."""

    key: str
    product: str
    name: str
    min_usd: int
    max_usd: int

    def check_amount(self, usd: int) -> None:
        if not self.min_usd <= usd <= self.max_usd:
            raise ValueError(
                f"{self.name} is quoted between ${self.min_usd:,} and ${self.max_usd:,}; "
                f"${usd:,} is outside it"
            )


# --- meters -----------------------------------------------------------------------

GUARD_METER: Final = MeterSpec(UsageMeter.GUARD_CHECKS, "scrumple_guard_checks", "Guard checks")
CI_METER: Final = MeterSpec(UsageMeter.CI_CASES, "scrumple_ci_cases", "CI cases")
METERS: Final[tuple[MeterSpec, ...]] = (GUARD_METER, CI_METER)
METER_BY_USAGE: Final[dict[UsageMeter, MeterSpec]] = {m.meter: m for m in METERS}

# --- Guard pricing ------------------------------------------------------------------

GUARD_FREE_CHECKS: Final = DEVELOPER.free_checks_per_month  # 10,000
GUARD_VOLUME_FROM: Final = 1_000_000  # checks a month after which the volume rate applies
GUARD_TIERS: Final[tuple[Tier, ...]] = (
    Tier(GUARD_FREE_CHECKS, Decimal(0)),
    Tier(GUARD_VOLUME_FROM, DEVELOPER.price_per_check_usd * CENTS),  # 1 cent
    Tier(None, Decimal("0.5")),  # half a cent
)


def graduated_cents(units: int, tiers: tuple[Tier, ...]) -> Decimal:
    """Exact charge in cents for `units` under graduated `tiers` (each unit at the rate
    of the tier it falls in)."""
    if units < 0:
        raise ValueError("units must be at least 0")
    total = Decimal(0)
    floor = 0
    for t in tiers:
        cap = units if t.up_to is None else min(units, t.up_to)
        if cap > floor:
            total += (cap - floor) * t.unit_cents
        if t.up_to is None or units <= t.up_to:
            break
        floor = t.up_to
    return total


def guard_charge_cents(checks: int) -> Decimal:
    """What `checks` Guard checks in one month cost, in cents, exactly."""
    return graduated_cents(checks, GUARD_TIERS)


def guard_charge_usd(checks: int) -> Decimal:
    """`guard_charge_cents` in dollars, rounded half up to the cent: an estimate; the
    Stripe invoice is the bill."""
    return (guard_charge_cents(checks) / CENTS).quantize(Decimal("0.01"), ROUND_HALF_UP)


# --- products and prices ------------------------------------------------------------

ANNUAL = {"commitment": "annual"}
STARTUP_PRODUCT: Final = ProductSpec(
    "scrumple_startup",
    "Scrumple Startup",
    "Startup plan: $2,000 a month on an annual commitment.",
    {"plan": Plan.STARTUP.value, **ANNUAL},
)
GROWTH_PRODUCT: Final = ProductSpec(
    "scrumple_growth",
    "Scrumple Growth",
    "Growth plan: $6,000 a month on an annual commitment.",
    {"plan": Plan.GROWTH.value, **ANNUAL},
)
GUARD_PRODUCT: Final = ProductSpec(
    "scrumple_guard_checks",
    "Scrumple Guard checks",
    "Guard pre-flight checks: 10,000 a month free, then $0.01 a check, $0.005 above "
    "1,000,000 a month.",
    {"meter": GUARD_METER.event_name},
)

STARTUP_PRICE: Final = PriceSpec(
    "scrumple_startup_monthly",
    STARTUP_PRODUCT.id,
    "Startup, monthly (annual commitment)",
    unit_amount=2_000 * 100,
    metadata={"plan": Plan.STARTUP.value, **ANNUAL},
)
GROWTH_PRICE: Final = PriceSpec(
    "scrumple_growth_monthly",
    GROWTH_PRODUCT.id,
    "Growth, monthly (annual commitment)",
    unit_amount=6_000 * 100,
    metadata={"plan": Plan.GROWTH.value, **ANNUAL},
)
GUARD_PRICE: Final = PriceSpec(
    "scrumple_guard_checks_metered",
    GUARD_PRODUCT.id,
    "Guard checks, graduated",
    tiers=GUARD_TIERS,
    meter=GUARD_METER.event_name,
)

PLAN_SPECS: Final[dict[Plan, PlanSpec]] = {
    Plan.STARTUP: PlanSpec(
        Plan.STARTUP, "Startup", 2_000, STARTUP_PRICE.lookup_key, (GUARD_PRICE.lookup_key,)
    ),
    Plan.GROWTH: PlanSpec(
        Plan.GROWTH, "Growth", 6_000, GROWTH_PRICE.lookup_key, (GUARD_PRICE.lookup_key,)
    ),
}
BASE_PRICE_PLAN: Final[dict[str, Plan]] = {s.base_price: p for p, s in PLAN_SPECS.items()}

# --- fixed-fee offers (docs/OFFERS.md) --------------------------------------------------

OFFERS: Final[dict[str, OfferSpec]] = {
    o.key: o
    for o in (
        OfferSpec("audit", "scrumple_offer_audit", "Agent audit (findings deck)", 5_000, 15_000),
        OfferSpec(
            "redteam",
            "scrumple_offer_redteam",
            "Payment-agent red-team pack",
            3_000,
            10_000,
        ),
        OfferSpec(
            "environment-sample",
            "scrumple_offer_environment_sample",
            "Environment sample",
            10_000,
            25_000,
        ),
    )
}
OFFER_PRODUCTS: Final[tuple[ProductSpec, ...]] = tuple(
    ProductSpec(
        o.product,
        f"Scrumple {o.name}",
        f"Fixed fee, quoted between ${o.min_usd:,} and ${o.max_usd:,}.",
        {"offer": o.key},
    )
    for o in OFFERS.values()
)

PRODUCTS: Final[tuple[ProductSpec, ...]] = (
    STARTUP_PRODUCT,
    GROWTH_PRODUCT,
    GUARD_PRODUCT,
    *OFFER_PRODUCTS,
)
PRICES: Final[tuple[PriceSpec, ...]] = (STARTUP_PRICE, GROWTH_PRICE, GUARD_PRICE)
PRICE_BY_KEY: Final[dict[str, PriceSpec]] = {p.lookup_key: p for p in PRICES}

DESIGN_PARTNER_COUPON: Final = CouponSpec(
    id="scrumple-design-partner-50",
    name="Design partner: 50% off for 6 months",
    percent_off=Decimal(50),
    duration_in_months=6,
    applies_to_products=(STARTUP_PRODUCT.id, GROWTH_PRODUCT.id),
)
COUPONS: Final[dict[str, CouponSpec]] = {DESIGN_PARTNER_COUPON.id: DESIGN_PARTNER_COUPON}


__all__ = [
    "BASE_PRICE_PLAN",
    "COUPONS",
    "CURRENCY",
    "DESIGN_PARTNER_COUPON",
    "GUARD_FREE_CHECKS",
    "GUARD_METER",
    "GUARD_PRICE",
    "GUARD_TIERS",
    "GUARD_VOLUME_FROM",
    "METERS",
    "METER_BY_USAGE",
    "OFFERS",
    "PLAN_SPECS",
    "PRICES",
    "PRICE_BY_KEY",
    "PRODUCTS",
    "CouponSpec",
    "MeterSpec",
    "OfferSpec",
    "PlanSpec",
    "PriceSpec",
    "ProductSpec",
    "Tier",
    "UsageMeter",
    "graduated_cents",
    "guard_charge_cents",
    "guard_charge_usd",
]
