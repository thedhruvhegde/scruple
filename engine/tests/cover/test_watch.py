from __future__ import annotations

import math

import numpy as np
import pytest
from hypothesis import given, settings
from hypothesis import strategies as st

from scruple.cover.experiments import _events, _path
from scruple.cover.watch import BLOCK, Watch, score


def _run(w: Watch, payments: int, lose: set[int], start: int = 0) -> None:
    for i in range(start, start + payments):
        w.paid("acme", "v1", i)
        if i in lose:
            w.lost("acme", "v1", i)


def test_a_clean_run_never_stops_cover() -> None:
    w = Watch()
    _run(w, 5_000, {2_000})
    assert w.stopped("acme", "v1") == ()
    assert w.stopped("nobody", "v9") == ()


def test_a_bad_run_stops_the_customer_and_the_version() -> None:
    w = Watch()
    _run(w, 300, set(range(0, 300, 20)))
    codes = {r.code for r in w.stopped("acme", "v1")}
    assert codes == {"loss_alarm_customer", "loss_alarm_version"}
    assert "of 3" not in w.stopped("acme", "v2")[0].text
    assert [r.code for r in w.stopped("other", "v1")] == ["loss_alarm_version"]
    assert w.stopped("other", "v2") == ()
    # how many payments the version lost is another customer's business
    assert not any(ch.isdigit() for ch in w.stopped("other", "v1")[0].text)
    assert "A named person has to look" in w.stopped("acme", "v1")[0].text


def test_shared_faults_show_on_the_version_first() -> None:
    """Forty customers, one loss each. Nobody stands out, the version does."""
    w = Watch()
    for i in range(800):
        w.paid(f"c{i % 40}", "v1", i)
    for i in range(40):
        w.lost(f"c{i}", "v1", i)
    assert set(w.alarms) == {"version:v1"}


def test_a_fault_after_a_long_clean_run_is_seen_quickly() -> None:
    w = Watch()
    _run(w, 30_000, set())
    needed = 0
    while not w.stopped("acme", "v1"):
        w.paid("acme", "v1", 30_000 + needed)
        w.lost("acme", "v1", 30_000 + needed)
        needed += 1
    # one score that never restarted would be 135 in the log down by now: 60 losses
    assert needed <= 7


def test_an_alarm_stays_until_a_named_person_reopens() -> None:
    w = Watch()
    _run(w, 300, set(range(0, 300, 10)))
    _run(w, 5_000, set(), 300)
    assert w.stopped("acme", "v1")
    with pytest.raises(ValueError, match="who"):
        w.reopen("customer:acme", " ", 5_300)
    with pytest.raises(ValueError, match="no alarm"):
        w.reopen("customer:other", "Dana", 5_300)
    w.reopen("customer:acme", "Dana", 5_300)
    w.reopen("version:v1", "Dana", 5_300)
    assert w.stopped("acme", "v1") == ()
    for i in range(300, 340):  # old losses, told late, belong to the spell already looked at
        w.lost("acme", "v1", i)
    assert w.stopped("acme", "v1") == ()
    _run(w, 300, set(range(6_000, 6_300, 10)), 6_000)
    assert w.stopped("acme", "v1")


@settings(max_examples=30, deadline=None)
@given(
    lose=st.sets(st.integers(0, 3_499), max_size=12),
    delays=st.randoms(use_true_random=False),
)
def test_a_late_report_never_raises_the_score_early(lose: set[int], delays: object) -> None:
    """After every report the score is what it would be if the rest had really ended well, and
    at the end it does not matter when or in what order the reports came."""
    w = Watch(alpha=1e-12)
    _run(w, 3_500, set())
    order = sorted(lose)
    delays.shuffle(order)  # type: ignore[attr-defined]
    last = 0.0
    for i in order:
        w.lost("acme", "v1", i)
        s = w._streams["customer:acme"]
        now = score(s.payments, s.hits, w.p0, w.p1)
        assert now > last
        last = now
    prompt = Watch(alpha=1e-12)
    _run(prompt, 3_500, lose)
    assert prompt._streams["customer:acme"].hits == w._streams["customer:acme"].hits


@settings(max_examples=20, deadline=None)
@given(st.integers(0, 2**32 - 1))
def test_a_loss_counts_only_in_scores_running_before_it(seed: int) -> None:
    rng = np.random.default_rng(seed)
    times = np.sort(rng.integers(0, 50, 2 * BLOCK + 10)).tolist()  # many ties
    w = Watch(alpha=1e-12)
    for t in times:
        w.paid("a", "v", t)
    i = int(rng.integers(len(times)))
    w.lost("a", "v", times[i])
    for k, n in enumerate(w._streams["customer:a"].hits):
        assert not (n and i < k * BLOCK)  # never in a block that began after the payment


def test_the_score_is_a_fair_bet_when_losses_come_at_p0() -> None:
    """Its mean is exactly 1 after any number of payments: add up every outcome."""
    p0, p1 = 0.01, 0.02
    odds = [math.comb(BLOCK, a) * p0**a * (1 - p0) ** (BLOCK - a) for a in range(80)]
    mean = sum(
        odds[a] * odds[b] * score(2 * BLOCK, [a + b, b], p0, p1)
        for a in range(80)  # losses in the first block and in the second
        for b in range(80)
    )
    assert mean == pytest.approx(1, abs=1e-9)


def test_false_alarms_stay_below_alpha() -> None:
    """Eager settings so that alarms are common enough to count: 400 streams of 4,000."""
    p0, p1, alpha, runs = 0.01, 0.02, 0.3, 400
    rng = np.random.default_rng(5)
    alarms = 0
    for _ in range(runs):
        events = _events(rng, 4_000, 1, 0, 1, p0, "exponential", 0.1)
        alarms += float(_path("restarts", events, p0, p1).max(initial=-9)) >= math.log(1 / alpha)
    assert alarms / runs <= alpha + 3 * math.sqrt(alpha * (1 - alpha) / runs)
    assert alarms > 0


def test_the_experiments_use_the_same_score_as_the_watch() -> None:
    rng = np.random.default_rng(9)
    p0, p1 = 5e-4, 5e-3
    events = _events(rng, 1_000, 4, 2, 40, p0, "exponential", 0.5)
    path = _path("restarts", events, p0, p1)
    assert path.size > 30
    w = Watch(p0, p1, 1e-300)
    made = 0
    for j, (i, seen) in enumerate(zip(*events, strict=True)):
        while made < seen:
            w.paid("a", "v", made)
            made += 1
        w.lost("a", "v", int(i))
        s = w._streams["version:v"]
        assert math.log(score(s.payments, s.hits, p0, p1)) == pytest.approx(path[j], abs=1e-6)


def test_bad_calls_are_refused() -> None:
    with pytest.raises(ValueError, match="p0"):
        Watch(p0=0.01, p1=0.001)
    with pytest.raises(ValueError, match="no payments"):
        Watch().lost("acme", "v1", 0)
