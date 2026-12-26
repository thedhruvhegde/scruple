"""The one plan table: every limit and list price an account plan carries.

`scruple.ci.plans` (the release gate's per-run limits) and `scruple.guard.kit.plans`
(the Guard kit's monthly free checks and list price) read their numbers from here, so
a plan is defined once. The account service (`scruple.accounts.service`) reports the
same table from `POST /v1/keys/verify`.

Monthly allowances are per calendar month (UTC) per account. `None` means no limit
(by contract). An allowance is never a hard stop: usage past it is still recorded and
reported as metered, and nothing in the engine blocks a CI run or a payment because
of it (docs/ACCOUNTS.md).

Prices are list prices as on the pricing page, for copy and estimates; they are not
invoices. Contract terms govern.

This module imports nothing from the rest of the engine, so the CI and Guard modules
can import it cheaply.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass, field
from decimal import Decimal
from enum import StrEnum
from types import MappingProxyType
from typing import Final


class PlanName(StrEnum):
    # No subscription (a new or cancelled account). Not a plan anyone can run on: there is
    # no free plan. The stored and signed value stays "free" so that existing accounts, keys
    # (`scr_free_...`) and audit entries keep reading.
    FREE = "free"
    STARTUP = "startup"
    GROWTH = "growth"
    ENTERPRISE = "enterprise"


class Meter(StrEnum):
    """What an account's usage is counted in."""

    CI_CASES = "ci_cases"  # held-out and canary cases run by `scrumple ci run`
    GUARD_CHECKS = "guard_checks"  # Guard kit pre-flight checks
    REDTEAM_RUNS = "redteam_runs"  # payment-agent red-team pack runs
    AUDIT_RUNS = "audit_runs"  # agent audit runs
    RATINGS = "ratings"  # Scrumple Agent Ratings issued (one per rating id)


@dataclass(frozen=True)
class PlanSpec:
    """One plan: CI per-run limits, monthly allowances per meter, list prices."""

    name: PlanName
    price: str  # list price, as on the pricing page
    ci_max_cases_per_run: int  # cap on [gate] n_cases and canary_n_cases
    ci_custom_profiles: bool  # a [gate] profile other than the public default
    ci_partner_history: bool  # `--history` / [history]: the partner's own cases
    ci_evidence_pack: bool  # `--evidence`
    monthly: Mapping[Meter, int | None] = field(default_factory=dict)

    def __post_init__(self) -> None:
        missing = set(Meter) - set(self.monthly)
        if missing:
            raise ValueError(f"plan {self.name} has no allowance for {sorted(missing)}")
        if any(v is not None and v < 0 for v in self.monthly.values()):
            raise ValueError("a monthly allowance must be at least 0")
        object.__setattr__(self, "monthly", MappingProxyType(dict(self.monthly)))

    def included(self, meter: Meter | str) -> int | None:
        """The monthly allowance for `meter`; None is unlimited."""
        return self.monthly[Meter(meter)]

    @property
    def title(self) -> str:
        return "No plan" if self.name is PlanName.FREE else self.name.value.title()


# Guard checks past the free allowance, at list price (pricing copy and estimates only).
GUARD_PRICE_PER_CHECK_USD: Final = Decimal("0.01")
GUARD_FREE_CHECKS_PER_MONTH: Final = 10_000
# Agent ratings: one a month on Startup, a working allowance on
# Growth, by agreement on Enterprise (docs/RATING.md). Not a hard stop, like every meter.
RATINGS_STARTUP_PER_MONTH: Final = 1
RATINGS_GROWTH_PER_MONTH: Final = 10

FREE: Final = PlanSpec(
    PlanName.FREE,
    "no subscription",
    0,  # `scrumple ci run` needs a paid plan (scruple.ci.plans.resolve_plan)
    False,
    False,
    False,
    {
        Meter.CI_CASES: 0,
        Meter.GUARD_CHECKS: GUARD_FREE_CHECKS_PER_MONTH,
        Meter.REDTEAM_RUNS: 0,
        Meter.AUDIT_RUNS: 0,
        Meter.RATINGS: 0,
    },
)
STARTUP: Final = PlanSpec(
    PlanName.STARTUP,
    "$2k/mo",
    5_000,
    False,
    False,
    False,
    {
        Meter.CI_CASES: 250_000,
        Meter.GUARD_CHECKS: GUARD_FREE_CHECKS_PER_MONTH,
        Meter.REDTEAM_RUNS: 0,
        Meter.AUDIT_RUNS: 0,
        Meter.RATINGS: RATINGS_STARTUP_PER_MONTH,
    },
)
GROWTH: Final = PlanSpec(
    PlanName.GROWTH,
    "$6k/mo",
    100_000,
    True,
    True,
    True,
    {
        Meter.CI_CASES: 2_000_000,
        Meter.GUARD_CHECKS: GUARD_FREE_CHECKS_PER_MONTH,
        Meter.REDTEAM_RUNS: 0,
        Meter.AUDIT_RUNS: 0,
        Meter.RATINGS: RATINGS_GROWTH_PER_MONTH,
    },
)
ENTERPRISE: Final = PlanSpec(
    PlanName.ENTERPRISE,
    "from $120k/yr",
    1_000_000,
    True,
    True,
    True,
    {m: None for m in Meter},  # by agreement
)

PLAN_TABLE: Final[Mapping[PlanName, PlanSpec]] = MappingProxyType(
    {p.name: p for p in (FREE, STARTUP, GROWTH, ENTERPRISE)}
)


def plan_spec(name: PlanName | str) -> PlanSpec:
    """The plan named `name`, or ValueError."""
    try:
        return PLAN_TABLE[PlanName(name)]
    except ValueError:
        raise ValueError(f"unknown plan {name!r}; choose from {', '.join(PlanName)}") from None


__all__ = [
    "ENTERPRISE",
    "FREE",
    "GROWTH",
    "GUARD_FREE_CHECKS_PER_MONTH",
    "GUARD_PRICE_PER_CHECK_USD",
    "PLAN_TABLE",
    "RATINGS_GROWTH_PER_MONTH",
    "RATINGS_STARTUP_PER_MONTH",
    "STARTUP",
    "Meter",
    "PlanName",
    "PlanSpec",
    "plan_spec",
]
