"""Monthly usage statements: a month's usage per meter, priced from the billing catalogue.

    statement(service, "acme", "2026-12")   # -> UsageStatement (GET /v1/usage/statement)

Per meter: the quantity used in the calendar month (UTC), the plan's allowance, the
overage past it, and a list-price estimate:

- `guard_checks`: the catalogue's graduated Guard tiers (`scruple.billing.catalog`:
  10,000 a month free, then $0.01 a check, $0.005 above 1,000,000), exactly as
  `guard_charge_usd` computes them, on every plan with the standard Guard allowance.
- `ci_cases`: metered, but no overage list price exists yet: not priced.
- `redteam_runs`, `audit_runs`: fixed-fee engagements invoiced on their own: not priced.

The plan's own fee is the catalogue's monthly price (Startup $2,000, Growth $6,000;
free $0). Enterprise is priced by agreement: no estimate. Free accounts have no
Stripe subscription, so their Guard overage is shown at list price but not invoiced.
Everything here is an estimate; the Stripe invoice, or the customer agreement, is the
bill.
"""

from __future__ import annotations

from decimal import Decimal
from typing import TYPE_CHECKING

from scruple.accounts.models import StatementLine, UsageStatement, month_of
from scruple.accounts.plans import Meter, PlanName, plan_spec

if TYPE_CHECKING:
    from scruple.accounts.service import AccountService

NOTE = (
    "An estimate at list prices from the billing catalogue; the Stripe invoice (or the "
    "customer agreement) is the bill."
)


def _guard_tiers_text() -> str:
    from scruple.billing.catalog import GUARD_TIERS

    parts = []
    floor = 0
    for t in GUARD_TIERS:
        rate = "free" if t.unit_cents == 0 else f"${t.unit_cents / 100:f}".rstrip("0") + " each"
        span = f"{floor + 1:,}+" if t.up_to is None else f"{floor + 1:,} to {t.up_to:,}"
        parts.append(f"{span}: {rate}")
        floor = t.up_to or floor
    return "graduated per month: " + "; ".join(parts)


def statement(service: AccountService, account_id: str, month: str | None = None) -> UsageStatement:
    """The month's statement for `account_id` on its current plan (`UnknownAccountError`
    when there is no such account)."""
    from scruple.billing.catalog import GUARD_FREE_CHECKS, PLAN_SPECS, guard_charge_usd
    from scruple.ci.plans import Plan

    report = service.usage(account_id, month or month_of(service.now()))
    spec = plan_spec(report.plan)
    enterprise = report.plan is PlanName.ENTERPRISE
    if enterprise:
        base: Decimal | None = None
    elif report.plan is PlanName.FREE:
        base = Decimal("0.00")
    else:
        base = Decimal(PLAN_SPECS[Plan(report.plan.value)].monthly_usd).quantize(Decimal("0.01"))
    lines: list[StatementLine] = []
    for u in report.meters:
        estimate: Decimal | None = None
        priced = False
        if u.meter is Meter.GUARD_CHECKS:
            if spec.included(u.meter) == GUARD_FREE_CHECKS:
                priced, estimate, pricing = True, guard_charge_usd(u.used), _guard_tiers_text()
            else:
                pricing = "by agreement"
        elif u.meter is Meter.CI_CASES:
            pricing = "by agreement" if enterprise else "metered; no overage list price yet"
        elif u.meter is Meter.RATINGS:
            pricing = "included in plan; more by agreement"
        else:
            pricing = "fixed-fee engagement, invoiced separately"
        lines.append(
            StatementLine(
                meter=u.meter,
                quantity=u.used,
                included=u.included,
                overage=u.over,
                priced=priced,
                estimate_usd=estimate,
                pricing=pricing,
            )
        )
    total = (
        None
        if base is None
        else base + sum((x.estimate_usd or Decimal(0) for x in lines), Decimal("0.00"))
    )
    note = NOTE
    if report.plan is PlanName.FREE:
        note += " Free accounts have no subscription: overage is shown, not invoiced."
    return UsageStatement(
        account_id=report.account_id,
        plan=report.plan,
        month=report.month,
        currency="usd",
        base_fee_usd=base,
        lines=tuple(lines),
        total_estimate_usd=total,
        note=note,
    )


__all__ = ["NOTE", "statement"]
