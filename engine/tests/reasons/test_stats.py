from __future__ import annotations

import math
from itertools import pairwise

import pytest
from hypothesis import given
from hypothesis import strategies as st

from scruple.reasons.stats import boot, holm, mcnemar


@pytest.mark.parametrize(
    ("b", "c", "p"),
    [(0, 0, 1.0), (5, 0, 0.0625), (6, 0, 0.03125), (5, 2, 0.453125), (3, 3, 1.0)],
)
def test_mcnemar_known_values(b: int, c: int, p: float) -> None:
    assert mcnemar(b, c) == pytest.approx(p)
    assert mcnemar(c, b) == mcnemar(b, c)


def test_mcnemar_refuses_negative_counts() -> None:
    with pytest.raises(ValueError, match="negative"):
        mcnemar(-1, 2)


def test_holm_worked_example() -> None:
    got = holm({"a": 0.04, "b": 0.01, "c": 0.03})
    assert list(got) == ["a", "b", "c"]
    assert got == pytest.approx({"b": 0.03, "c": 0.06, "a": 0.06})


@given(st.dictionaries(st.text(max_size=4), st.floats(0, 1), max_size=8))
def test_holm_never_lowers_a_p_value_or_changes_the_order(p: dict[str, float]) -> None:
    got = holm(p)
    assert all(p[k] <= got[k] <= 1 for k in p)
    ranked = sorted(p, key=p.__getitem__)
    assert all(got[a] <= got[b] for a, b in pairwise(ranked))


def _mean(rows: list[tuple[int, float]]) -> float:
    return sum(v for _, v in rows) / len(rows)


def test_boot_is_repeatable_and_draws_whole_clusters() -> None:
    # ten sessions of ten identical rows carry ten observations, not a hundred
    rows = [(s, float(s % 2)) for s in range(10) for _ in range(10)]
    wide = boot(rows, _mean, cluster=lambda r: r[0], draws=2_000)
    assert wide == boot(rows, _mean, cluster=lambda r: r[0], draws=2_000)
    numbered = list(enumerate(v for _, v in rows))
    narrow = boot(numbered, _mean, cluster=lambda r: r[0], draws=2_000)
    assert wide[0] < 0.5 < wide[1]
    assert wide[1] - wide[0] > 2 * (narrow[1] - narrow[0])


def test_boot_refuses_data_too_thin_for_an_interval() -> None:
    with pytest.raises(ValueError, match="two clusters"):
        boot([1, 1], lambda r: 0.0, cluster=lambda r: r)

    def only_with_zero(rows: list[int]) -> float:
        return 1.0 if 0 in rows else math.nan

    assert boot(range(4), lambda r: 1.0, cluster=lambda r: r, draws=100) == (1.0, 1.0)
    with pytest.raises(ValueError, match="undefined"):
        boot(range(4), only_with_zero, cluster=lambda r: r, draws=500)
