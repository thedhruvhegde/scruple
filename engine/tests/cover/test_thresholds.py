from __future__ import annotations

import json
import math
from pathlib import Path

import numpy as np
import pytest
from hypothesis import given
from hypothesis import strategies as st

from scruple.cover.experiments import main
from scruple.cover.thresholds import conformal, learn_then_test


def test_too_little_data_is_refused() -> None:
    """The smallest sets the note gives: 999 clean cases for 10 bp, 1,999 for 5, 9,999 for 1."""
    for alpha, needed in ((1e-3, 999), (5e-4, 1_999), (1e-4, 9_999)):
        short = conformal(np.zeros(needed - 1), np.zeros(needed - 1, bool), alpha)
        assert (short.cut, short.reason) == (None, "insufficient_calibration")
        assert short.needed == needed
        assert conformal(np.zeros(needed), np.zeros(needed, bool), alpha).cut == 0.0
    assert learn_then_test([0.0] * 2_994, [False] * 2_994, 1e-3).cut is None
    assert learn_then_test([0.0] * 2_995, [False] * 2_995, 1e-3).cut == 0.0
    assert conformal([], [], 0.1).reason == "insufficient_calibration"


def test_if_the_lowest_scores_are_bad_everything_is_held() -> None:
    t = conformal([0.1] * 50 + [0.2] * 50, [True] * 10 + [False] * 90, 0.05)
    assert (t.cut, t.reason, t.approved) == (None, "too_risky", 0.0)
    assert t.binding is False


def test_ties_with_a_bad_payment_are_all_held() -> None:
    scores = [0.1] * 50 + [0.2] * 50
    bad = [False] * 50 + [True] * 5 + [False] * 45
    t = conformal(scores, bad, 0.05)
    assert t.cut == 0.1
    assert t.approved == 0.5
    assert t.risk == pytest.approx(1 / 101)


@given(
    st.lists(st.tuples(st.integers(0, 30), st.booleans()), min_size=1, max_size=200),
    st.sampled_from([0.02, 0.05, 0.1, 0.3]),
)
def test_the_cut_is_the_highest_that_keeps_the_promise(
    rows: list[tuple[int, bool]], alpha: float
) -> None:
    n = len(rows)
    scores, bad = [float(s) for s, _ in rows], [b for _, b in rows]

    def count(cut: float) -> int:
        return sum(b for s, b in zip(scores, bad, strict=True) if s <= cut)

    def tail(k: int) -> float:
        return sum(math.comb(n, i) * alpha**i * (1 - alpha) ** (n - i) for i in range(k + 1))

    for t, fine in (
        (conformal(scores, bad, alpha), lambda k: (k + 1) / (n + 1) <= alpha + 1e-9),
        (learn_then_test(scores, bad, alpha), lambda k: tail(k) <= 0.05 + 1e-9),
    ):
        expected = [s for s in scores if fine(count(s))]
        assert t.cut == (max(expected) if expected else None)


def test_the_bounds_hold_in_simulation() -> None:
    """A payment scoring u is bad with chance 0.2 u^3, so a cut c lets through 0.05 c^4."""
    rng, alpha, sets = np.random.default_rng(2), 0.01, 600
    risks: dict[str, list[float]] = {"conformal": [], "learn": []}
    for _ in range(sets):
        u = rng.random(1_000)
        bad = rng.random(1_000) < 0.2 * u**3
        risks["conformal"].append(0.05 * (conformal(u, bad, alpha).cut or 0) ** 4)
        risks["learn"].append(0.05 * (learn_then_test(u, bad, alpha).cut or 0) ** 4)
    average = np.array(risks["conformal"])
    assert average.mean() < alpha + 3 * average.std() / math.sqrt(sets)
    assert average.mean() > 0.85 * alpha
    assert np.mean(average > alpha) > 0.2  # one cut is often worse: this is not a bug
    over = float(np.mean(np.array(risks["learn"]) > alpha))
    assert over < 0.05 + 3 * math.sqrt(0.05 * 0.95 / sets)


def test_bad_input_is_refused() -> None:
    with pytest.raises(ValueError, match="alpha"):
        conformal([0.1], [False], 0)
    with pytest.raises(ValueError, match="delta"):
        learn_then_test([0.1], [False], 0.1, 1)
    with pytest.raises(ValueError, match="one score"):
        conformal([0.1, 0.2], [False], 0.1)
    with pytest.raises(ValueError, match="finite"):
        conformal([math.nan], [False], 0.9)


SLOW = ["correlation", "wrong_prior", "caps", "shock", "alarm_race"]


@pytest.mark.parametrize(
    "name",
    ["worked_case", "selection", "thresholds"]
    + [pytest.param(name, marks=pytest.mark.slow) for name in SLOW],
)
def test_experiments_write_labelled_results(name: str, tmp_path: Path) -> None:
    main([name, "--scale", "0.05", "--out", str(tmp_path)])
    got = json.loads((tmp_path / f"{name}.json").read_text())
    assert got["simulated"] is True
    assert got["notice"] == "Simulated. Not an offer of cover."
    assert got["seed"] == 20270101


def test_the_command_refuses_a_silly_scale() -> None:
    with pytest.raises(SystemExit):
        main(["caps", "--scale", "0"])
