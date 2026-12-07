"""Business-day calendar and regulatory clocks: every day of 2024-2027 against a brute
force reference, the published 2025-2026 Federal Reserve holiday lists, and the
standalone verifier's own calendar (a differential check)."""

from __future__ import annotations

from datetime import date, timedelta

import pytest
from hypothesis import given
from hypothesis import strategies as st

from scruple.bank import verify as vfy
from scruple.bank.regcal import (
    CLOCKS,
    add_business_days,
    business_days_between,
    federal_reserve_holidays,
    is_business_day,
)

# Federal Reserve holidays observed (federalreserve.gov/aboutthefed/k8.htm). July 4
# 2026 is a Saturday: the Reserve Banks do not move a Saturday holiday.
FED_2025 = {
    date(2025, 1, 1),
    date(2025, 1, 20),
    date(2025, 2, 17),
    date(2025, 5, 26),
    date(2025, 6, 19),
    date(2025, 7, 4),
    date(2025, 9, 1),
    date(2025, 10, 13),
    date(2025, 11, 11),
    date(2025, 11, 27),
    date(2025, 12, 25),
}
FED_2026 = {
    date(2026, 1, 1),
    date(2026, 1, 19),
    date(2026, 2, 16),
    date(2026, 5, 25),
    date(2026, 6, 19),
    date(2026, 9, 7),
    date(2026, 10, 12),
    date(2026, 11, 11),
    date(2026, 11, 26),
    date(2026, 12, 25),
}
START = date(2024, 1, 1)
DAYS = [START + timedelta(days=i) for i in range((date(2027, 12, 31) - START).days + 1)]


def _brute_bday(d: date) -> bool:
    return d.weekday() < 5 and d not in federal_reserve_holidays(d.year)


def _brute_add(d: date, n: int) -> date:
    while not _brute_bday(d):
        d += timedelta(days=1)
    k = 0
    while k < n:
        d += timedelta(days=1)
        if _brute_bday(d):
            k += 1
    return d


def test_published_holidays() -> None:
    assert federal_reserve_holidays(2025) == FED_2025
    assert federal_reserve_holidays(2026) == FED_2026


@pytest.mark.parametrize("year", range(1990, 2101))
def test_holiday_list_shape(year: int) -> None:
    h = federal_reserve_holidays(year)
    assert all(d.weekday() < 5 for d in h)
    assert 8 <= len(h) <= 11  # 10 or 11 holidays, minus any on a Saturday
    assert h == vfy._holidays(year)
    assert (date(year, 6, 19) in h or date(year, 6, 20) in h) == (
        year >= 2022 and date(year, 6, 19).weekday() != 5
    )


@pytest.mark.parametrize("day", DAYS, ids=str)
def test_every_day(day: date) -> None:
    b = is_business_day(day)
    assert b == _brute_bday(day) == vfy._bday(day)
    ten = add_business_days(day, 10)
    assert ten == _brute_add(day, 10) == vfy._plus_bdays(day, 10)
    assert business_days_between(day, ten) == (10 if b else 11)
    for cid, clock in CLOCKS.items():
        assert clock.due(day) == vfy._due(cid, day)
        assert clock.met(day, clock.due(day)) and not clock.met(day, clock.due(day) + timedelta(1))


@given(st.dates(date(1990, 1, 1), date(2199, 6, 1)), st.integers(0, 60))
def test_add_business_days_property(d: date, n: int) -> None:
    out = add_business_days(d, n)
    assert is_business_day(out)
    assert out >= d
    first = add_business_days(d, 0)
    assert business_days_between(first, out) == n
    assert out == vfy._plus_bdays(d, n)


@given(st.dates(date(1990, 1, 1), date(2199, 1, 1)), st.dates(date(1990, 1, 1), date(2199, 1, 1)))
def test_between_is_antisymmetric(a: date, b: date) -> None:
    if abs((a - b).days) > 3_000:
        return
    assert business_days_between(a, b) == -business_days_between(b, a)


def test_invalid_inputs() -> None:
    with pytest.raises(ValueError):
        add_business_days(date(2026, 1, 1), -1)
    with pytest.raises(ValueError):
        federal_reserve_holidays(1800)


@pytest.mark.parametrize("cid", sorted(CLOCKS))
def test_clocks_cite_sources(cid: str) -> None:
    c = CLOCKS[cid]
    assert c.source and c.title
    assert (c.business_days is not None) or (c.calendar_days is not None)
    if cid == "network-30d":
        assert c.illustrative
