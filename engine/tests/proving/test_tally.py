from __future__ import annotations

import json
from math import isclose
from statistics import variance
from typing import cast

from hypothesis import given
from hypothesis import strategies as st

from scruple.proving.cases import BLOCK, case
from scruple.proving.tally import Cells, Paid, WorldResult, add, merge, ratio, size
from scruple.proving.types import End

CASE = case(900 * BLOCK)
ENDS = ("right_paid", "right_late", "right_stopped", "wrong_paid", "wrong_stopped")


def world(names: list[str], loss: int = 0) -> WorldResult:
    paid = tuple(Paid(str(n), cast(End, e), "ach", 20_000, late_ms=5 * (e == "right_late"))
                 for n, e in enumerate(names))  # fmt: skip
    return WorldResult(1, "check", CASE, paid, len(paid), loss, 0, 1, 2, 0, 0)


worlds = st.lists(st.builds(world, st.lists(st.sampled_from(ENDS), max_size=6),
                            st.integers(0, 10**9)), min_size=2, max_size=12)  # fmt: skip


@given(worlds, st.integers(0, 12))
def test_two_halves_added_are_the_whole(ws: list[WorldResult], cut: int) -> None:
    whole, a, b = ({} for _ in range(3))  # type: tuple[Cells, Cells, Cells]
    for n, w in enumerate(ws):
        add(whole, w)
        add(a if n < cut else b, w)
    merge(a, json.loads(json.dumps(b)))
    assert a == whole


@given(worlds)
def test_a_mean_has_the_usual_interval(ws: list[WorldResult]) -> None:
    cells: Cells = {}
    for w in ws:
        add(cells, w)
    r = ratio(cells["check|all|"], "loss", share=False)
    x = [w.loss_minor for w in ws]
    assert r is not None
    assert isclose(r.value, sum(x) / len(x), abs_tol=1e-6)
    half = 1.96 * (variance(x) / len(x)) ** 0.5
    assert isclose((r.high - r.low) / 2, half, rel_tol=1e-4, abs_tol=1)


def test_no_error_seen_is_never_reported_as_no_risk() -> None:
    cells: Cells = {}
    for _ in range(288):
        add(cells, world(["wrong_stopped", "right_paid", "right_paid"]))
    r = ratio(cells["check|all|"], "through")
    assert r is not None and r.low == r.value == 0
    assert isclose((1 - r.high) ** 288, 0.025)  # the exact binomial limit, over worlds
    assert ratio(cells["check|all|"], "late_ms") is None


def test_payments_in_one_world_are_not_independent() -> None:
    """Ten errors in one world say less than one error in each of ten."""
    one, ten = ({}, {})  # type: tuple[Cells, Cells]
    for n in range(100):
        add(one, world(["wrong_paid" if n == 0 else "wrong_stopped"] * 10))
        add(ten, world(["wrong_paid" if n < 10 else "wrong_stopped"] + ["wrong_stopped"] * 9))
    a, b = ratio(one["check|all|"], "through"), ratio(ten["check|all|"], "through")
    assert a is not None and b is not None and a.value == b.value
    assert a.high - a.low > 2 * (b.high - b.low)


def test_sizes() -> None:
    assert [size(x) for x in (9_999, 10_000, 99_999, 100_000)] == [
        "under 100", "100 to 1,000", "100 to 1,000", "1,000 and over"]  # fmt: skip
