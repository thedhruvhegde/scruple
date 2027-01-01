"""The load harness counts honestly. Tiny runs: nothing here depends on how fast we are."""

from __future__ import annotations

import json
from itertools import pairwise
from pathlib import Path

import pytest

from scruple.leases import load


def test_percentiles_are_nearest_rank() -> None:
    assert load.spread([0] * 1000, [n * 1000 for n in range(1, 1001)]) == {
        "p50": 500, "p99": 990, "p99.9": 999, "max": 1000,
    }  # fmt: skip
    assert load.spread([5], [1005]) == {"p50": 1, "p99": 1, "p99.9": 1, "max": 1}


def test_a_stall_counts_against_the_payments_behind_it(monkeypatch: pytest.MonkeyPatch) -> None:
    """One slow call in an open loop: later payments were due while it ran."""
    now = 0

    def tick() -> int:
        nonlocal now
        now += 1_000
        return now

    def call(i: int) -> bool:
        nonlocal now
        now += 1_000_000 if i == 2 else 0
        return True

    monkeypatch.setattr(load, "ns", tick)
    monkeypatch.setattr("time.sleep", lambda s: None)
    due, start, end, ok = load.drive([call], 10, 100_000)
    assert sum(ok) == 10
    assert [b - a for a, b in pairwise(due)] == [10_000] * 9
    late = [s - d for s, d in zip(start, due, strict=True)]
    assert max(late[:3]) < 10_000
    assert min(late[3:]) > 900_000
    assert sorted(e - s for s, e in zip(start, end, strict=True))[-2] < 10_000


def test_many_workers_share_one_schedule_and_report_their_errors() -> None:
    *_, ok = load.drive([lambda i: True] * 8, 400, 4_000)
    assert sum(ok) == 400

    def broken(i: int) -> bool:
        raise OSError("connection lost")

    with pytest.raises(OSError, match="connection lost"):
        load.drive([lambda i: True, broken], 200, 4_000)


@pytest.mark.parametrize("name", ["lease_20000", "lease_max", "authorize_200", "sqlite_max",
                                  "http_max", "stale_20000"])  # fmt: skip
def test_every_case_pays_every_payment(name: str, tmp_path: Path) -> None:
    run = load.measure(name, tmp_path, 40)
    assert run["approved"] == run["n"] == 40
    assert ("from_schedule_us" in run) == (not name.endswith("max"))
    if name == "lease_20000":
        assert run["records_on_disk"] == 40
        assert run["until_durable_us"]["p50"] >= run["service_us"]["p50"]


@pytest.mark.postgres
def test_the_postgres_baseline_pays_every_payment(tmp_path: Path) -> None:
    if not list(Path("/usr/lib/postgresql").glob("*/bin")):
        pytest.skip("needs the PostgreSQL programs")
    for name in ("postgres_one_max", "postgres_many_max"):
        assert load.measure(name, tmp_path, 40)["approved"] == 40


def test_stale_totals_overspend_and_one_holder_does_not() -> None:
    assert load.overspend(1, 100, 1_000, 1_050) == 0
    # the last exchange leaves 25 of 1,025 unspent, and each of four holders spends that 25
    assert load.overspend(4, 100, 1_000, 1_025) == 75
    assert load.overspend(4, 100, 1_000, 1_000) == 0  # ran out exactly at an exchange
    worst = load.overspends(rate=1_000, total=1_000)["payments_past_total_by_share_ms"]
    assert worst["100"]["worst"] <= 75 < worst["1000"]["worst"] <= 750


def test_results_add_up_in_one_file(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    out = tmp_path / "r"
    for _ in range(2):
        load.main(["stale_max", "-n", "50", "--out", str(out), "--dir", str(tmp_path)])
    got = json.loads((out / "load.json").read_text())
    assert [x["n"] for x in got["cases"]["stale_max"]] == [50, 50]
    assert got["machine"]["cores"]
    assert capsys.readouterr().out.count("stale_max") == 2
