"""Local metering: monthly counts (UTC), the free allowance, one warning, never blocking."""

from __future__ import annotations

import json
import logging
from datetime import UTC, datetime, timedelta, timezone
from decimal import Decimal
from pathlib import Path

import pytest

from scruple.guard.kit.metering import (
    API_KEY_ENV,
    USAGE_FILE_ENV,
    FileUsageStore,
    MemoryUsageStore,
    Meter,
    api_key_looks_valid,
    default_usage_path,
    month_of,
)
from scruple.guard.kit.plans import Plan

VALID_KEY = "scr_0123456789abcdef_" + "A" * 43
T = datetime(2026, 12, 31, 23, 59, tzinfo=UTC)


def _plan(free: int) -> Plan:
    return Plan("test", free, Decimal("0.01"))


def test_month_of_is_utc() -> None:
    assert month_of(T) == "2026-12"
    # 23:30 on 31 Dec in New York is already January in UTC
    ny = datetime(2026, 12, 31, 23, 30, tzinfo=timezone(timedelta(hours=-5)))
    assert month_of(ny) == "2027-01"
    with pytest.raises(ValueError):
        month_of(datetime(2026, 12, 1))


def test_api_key_shape_stub() -> None:
    assert api_key_looks_valid(VALID_KEY)
    assert not api_key_looks_valid(None)
    assert not api_key_looks_valid("")
    assert not api_key_looks_valid("sk_live_whatever")


def test_memory_store_counts_per_month() -> None:
    s = MemoryUsageStore()
    assert [s.increment("2026-12") for _ in range(3)] == [1, 2, 3]
    assert s.increment("2027-01") == 1
    assert s.count("2026-12") == 3 and s.count("2026-11") == 0


def test_file_store_round_trip(tmp_path: Path) -> None:
    path = tmp_path / "sub" / "usage.json"
    s = FileUsageStore(path)
    assert s.count("2026-12") == 0
    assert [s.increment("2026-12") for _ in range(2)] == [1, 2]
    # a second store on the same file sees the counts
    assert FileUsageStore(path).increment("2026-12") == 3
    assert json.loads(path.read_text()) == {"version": 1, "months": {"2026-12": 3}}
    assert [p.name for p in path.parent.iterdir()] == ["usage.json"]  # no temp files left


def test_default_usage_path(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    monkeypatch.setenv(USAGE_FILE_ENV, str(tmp_path / "u.json"))
    assert default_usage_path() == tmp_path / "u.json"
    monkeypatch.delenv(USAGE_FILE_ENV)
    assert default_usage_path().name == "guard-usage.json"


def test_free_then_over_free_tier_warns_once(caplog: pytest.LogCaptureFixture) -> None:
    m = Meter(_plan(2), MemoryUsageStore(), api_key=None, clock=lambda: T)
    with caplog.at_level(logging.WARNING, logger="scruple.guard.kit"):
        statuses = [m.record().status for _ in range(5)]
    assert statuses == [
        "free_tier",
        "free_tier",
        "over_free_tier",
        "over_free_tier",
        "over_free_tier",
    ]
    warnings = [r for r in caplog.records if "past the test plan's free 2" in r.getMessage()]
    assert len(warnings) == 1
    assert API_KEY_ENV in warnings[0].getMessage()
    u = m.usage()
    assert (u.month, u.checks, u.free_remaining) == ("2026-12", 5, 0)


def test_api_key_makes_overage_metered(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    monkeypatch.setenv(API_KEY_ENV, VALID_KEY)
    m = Meter(_plan(1), MemoryUsageStore(), clock=lambda: T)  # key read from the env
    with caplog.at_level(logging.WARNING, logger="scruple.guard.kit"):
        assert [m.record().status for _ in range(3)] == ["free_tier", "metered", "metered"]
    assert not caplog.records
    monkeypatch.setenv(API_KEY_ENV, "not-a-key")
    assert not Meter(_plan(1), MemoryUsageStore(), clock=lambda: T).has_api_key


def test_new_month_resets_the_allowance() -> None:
    now = [T]
    m = Meter(_plan(1), MemoryUsageStore(), api_key=None, clock=lambda: now[0])
    assert [m.record().status for _ in range(2)] == ["free_tier", "over_free_tier"]
    now[0] = T + timedelta(minutes=2)  # 2027-01
    u = m.record()
    assert (u.month, u.checks, u.status) == ("2027-01", 1, "free_tier")


class _Broken:
    def increment(self, month: str) -> int:
        raise OSError("read-only file system")

    def count(self, month: str) -> int:
        raise OSError("read-only file system")


def test_broken_store_never_raises(caplog: pytest.LogCaptureFixture) -> None:
    m = Meter(_plan(2), _Broken(), api_key=None, clock=lambda: T)
    with caplog.at_level(logging.WARNING, logger="scruple.guard.kit"):
        counts = [m.record().checks for _ in range(4)]
    assert counts == [1, 2, 3, 4]  # counted in memory
    assert sum("usage store unavailable" in r.getMessage() for r in caplog.records) == 1
    assert m.usage().checks == 4


def test_corrupt_file_falls_back(tmp_path: Path) -> None:
    path = tmp_path / "usage.json"
    path.write_text("{not json")
    m = Meter(_plan(10), FileUsageStore(path), api_key=None, clock=lambda: T)
    assert m.record().status == "free_tier"
