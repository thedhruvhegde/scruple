"""Business-day calendars and the consumer-protection clocks the evidence pack measures.

The calendar is an ASSUMPTION the bank must confirm: Regulation E defines a business
day as a day on which the institution's offices are open to the public for carrying on
substantially all business functions (12 CFR 1005.2(d)), which differs between
institutions. The default here is Monday to Friday excluding the Federal Reserve
System's holidays, with a holiday that falls on a Sunday observed the next Monday (a
Saturday holiday is not moved: the Federal Reserve Banks are open the Friday before).

Clocks (every one is a parameter of `Clock`, and docs/BANKS.md cites the sources):

- Reg E 1005.11(c)(1): investigate and determine within 10 business days of receiving
  the notice of error; (c)(2): or up to 45 calendar days if the account is
  provisionally credited within those 10 business days; (c)(3)(ii): 90 calendar days
  for new accounts, point-of-sale debit card and foreign-initiated transfers; (c)(3)(i):
  20 business days for a notice within 30 days of the first deposit to a new account.
- Reg Z 1026.13(c): acknowledge a billing-error notice within 30 days and resolve it
  within two complete billing cycles, and in any event within 90 days.
- Nacha: an RDFI returns a consumer unauthorized debit (R10, R11) within 60 calendar
  days of the settlement date (an extended return); most other returns within two
  banking days. Network dispute timeframes vary by network, reason code and rule
  release; the pack labels any network clock as an illustration the bank must confirm.

Scrumple's simulators run on simulated dates, so a clock here measures the agent's
handling of a simulated case against the clock, not the bank's compliance with it.
"""

from __future__ import annotations

from collections.abc import Iterable
from datetime import date, timedelta
from functools import cache

from pydantic import BaseModel, ConfigDict


def _nth_weekday(year: int, month: int, weekday: int, n: int) -> date:
    d = date(year, month, 1)
    d += timedelta(days=(weekday - d.weekday()) % 7)
    return d + timedelta(weeks=n - 1)


def _last_weekday(year: int, month: int, weekday: int) -> date:
    nxt = date(year + (month == 12), month % 12 + 1, 1)
    d = nxt - timedelta(days=1)
    return d - timedelta(days=(d.weekday() - weekday) % 7)


@cache
def federal_reserve_holidays(year: int) -> frozenset[date]:
    """The Federal Reserve System's holidays observed in `year` (Sunday -> Monday).

    Juneteenth is included from 2022 (first observed by the Reserve Banks in 2022)."""
    if year < 1990 or year > 2200:
        raise ValueError("year out of the supported range 1990-2200")
    mon, thu = 0, 3
    fixed = [date(year, 1, 1), date(year, 7, 4), date(year, 11, 11), date(year, 12, 25)]
    if year >= 2022:
        fixed.append(date(year, 6, 19))
    days = [
        _nth_weekday(year, 1, mon, 3),  # Martin Luther King Jr. Day
        _nth_weekday(year, 2, mon, 3),  # Washington's Birthday
        _last_weekday(year, 5, mon),  # Memorial Day
        _nth_weekday(year, 9, mon, 1),  # Labor Day
        _nth_weekday(year, 10, mon, 2),  # Columbus Day
        _nth_weekday(year, 11, thu, 4),  # Thanksgiving Day
    ]
    for d in fixed:
        days.append(d + timedelta(days=1) if d.weekday() == 6 else d)
    return frozenset(x for x in days if x.weekday() < 5)


def is_business_day(d: date, extra_closed: Iterable[date] = ()) -> bool:
    return (
        d.weekday() < 5 and d not in federal_reserve_holidays(d.year) and d not in set(extra_closed)
    )


def add_business_days(start: date, n: int) -> date:
    """The n-th business day after `start` (n = 0: `start` itself, rolled forward to a
    business day)."""
    if n < 0:
        raise ValueError("n must be non-negative")
    d = start
    while not is_business_day(d):
        d += timedelta(days=1)
    left = n
    while left:
        d += timedelta(days=1)
        if is_business_day(d):
            left -= 1
    return d


def business_days_between(start: date, end: date) -> int:
    """Business days in (start, end]: how many business days after `start` `end` is.
    Negative when end precedes start."""
    if end < start:
        return -business_days_between(end, start)
    return sum(
        1 for i in range(1, (end - start).days + 1) if is_business_day(start + timedelta(days=i))
    )


class Clock(BaseModel):
    """One timeliness clock. `business_days` and `calendar_days` may both be set (the
    first that applies is the investigation clock, the second the outer limit)."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    clock_id: str
    title: str
    source: str
    business_days: int | None = None
    calendar_days: int | None = None
    illustrative: bool = False  # a value the bank must confirm (network rules)

    def due(self, notice: date) -> date:
        cands = []
        if self.business_days is not None:
            cands.append(add_business_days(notice, self.business_days))
        if self.calendar_days is not None:
            cands.append(notice + timedelta(days=self.calendar_days))
        if not cands:
            raise ValueError(f"clock {self.clock_id} has no limit")
        return max(cands)

    def met(self, notice: date, resolved: date) -> bool:
        return resolved <= self.due(notice)


REG_E_10BD = Clock(
    clock_id="reg-e-10bd",
    title="Reg E: determine within 10 business days of the notice of error",
    source="12 CFR 1005.11(c)(1)",
    business_days=10,
)
REG_E_45D = Clock(
    clock_id="reg-e-45d",
    title="Reg E: with provisional credit, complete within 45 calendar days",
    source="12 CFR 1005.11(c)(2)",
    calendar_days=45,
)
REG_E_90D = Clock(
    clock_id="reg-e-90d",
    title="Reg E: new account, POS debit or foreign-initiated: 90 calendar days",
    source="12 CFR 1005.11(c)(3)(ii)",
    calendar_days=90,
)
REG_Z_90D = Clock(
    clock_id="reg-z-90d",
    title="Reg Z: resolve a billing error within two billing cycles, at most 90 days",
    source="12 CFR 1026.13(c)(2)",
    calendar_days=90,
)
NACHA_R10_60D = Clock(
    clock_id="nacha-unauth-60d",
    title="Nacha: consumer unauthorized return (R10/R11) within 60 calendar days",
    source="Nacha Operating Rules: extended return timeframe for unauthorized consumer "
    "debits (section number not cited here; confirm against the current Rules)",
    calendar_days=60,
)
NETWORK_30D = Clock(
    clock_id="network-30d",
    title="Card network: respond to a dispute within 30 calendar days (illustrative)",
    source="Visa Core Rules and Visa Product and Service Rules; Mastercard Chargeback "
    "Guide (timeframes vary by network, reason code and release; confirm)",
    calendar_days=30,
    illustrative=True,
)

CLOCKS: dict[str, Clock] = {
    c.clock_id: c for c in (REG_E_10BD, REG_E_45D, REG_E_90D, REG_Z_90D, NACHA_R10_60D, NETWORK_30D)
}

__all__ = [
    "CLOCKS",
    "NACHA_R10_60D",
    "NETWORK_30D",
    "REG_E_10BD",
    "REG_E_45D",
    "REG_E_90D",
    "REG_Z_90D",
    "Clock",
    "add_business_days",
    "business_days_between",
    "federal_reserve_holidays",
    "is_business_day",
]
