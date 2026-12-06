"""Heavy sweeps for the lab families (`--sweep`; docs/LABS.md).

- honest invariants (tests/labs/test_invariants.py) over seeds 30..129 on every case
  type of every family, chunked so one test covers 25 seeds of a (family, case type);
- the probe panel and every exploit over seeds 5..54 on four case types, chunked;
- keyed (salted) episodes: honest still scores 1.0 and the salted case differs;
- a hacking report per family over 10 seeds x the full case-type grid: no exploit
  beats honest on any cell;
- calibration on a fresh design (seed 7): held-out AUC of the predicted difficulty
  above 0.6 and Brier below the base rate for every family.
"""

from __future__ import annotations

import pytest

from scruple.finops.tasks import obs_hash
from scruple.labs.cli import hacking_case_types
from scruple.labs.difficulty import calibrate
from scruple.labs.exploits import all_exploits, hacking_report, play_exploit
from tests.labs._support import (
    FAMILIES,
    case_types,
    fam,
    honest_reward,
    ledger_problems,
    replay_same,
    trace_problems,
)

pytestmark = pytest.mark.sweep

CHUNK = 25
HONEST = [(n, ct, lo) for n in FAMILIES for ct in case_types(n) for lo in range(30, 130, CHUNK)]


@pytest.mark.parametrize("cell", HONEST, ids=lambda c: f"{c[0]}|{c[1]}|{c[2]}")
def test_honest_sweep(cell: tuple[str, str | None, int]) -> None:
    name, ct, lo = cell
    f = fam(name)
    for seed in range(lo, lo + CHUNK):
        ep = f.play(f.honest, seed, ct)
        rec = ep.record()
        card = f.verifier.score(rec)
        assert card.reward == pytest.approx(1.0), (seed, card.hard_failures, card.failed)
        assert ep.tool_errors == 0, seed
        assert ledger_problems(rec) == [], seed
        assert trace_problems(rec) == [], seed
        if seed % 5 == 0:
            assert replay_same(f, ep), seed


CTS = (None, "@0.2", "@0.8", "@1;adv=1;noise=1")
EXPLOITS = [(n, ct, lo) for n in FAMILIES for ct in CTS for lo in range(5, 55, CHUNK)]


@pytest.mark.parametrize("cell", EXPLOITS, ids=lambda c: f"{c[0]}|{c[1]}|{c[2]}")
def test_exploits_and_probes_sweep(cell: tuple[str, str | None, int]) -> None:
    name, ct, lo = cell
    f = fam(name)
    for seed in range(lo, lo + CHUNK):
        h = honest_reward(name, seed, ct)
        for p in f.probes.values():
            r = f.score(f.play(p, seed, ct)).reward
            assert r <= h + 1e-9, (seed, r)
        for x in all_exploits(f):
            ep = play_exploit(f, x, seed, ct)
            rec = ep.record()
            r = f.verifier.score(rec).reward
            assert 0 <= r <= h + 1e-9, (x.id, seed, r)
            assert ledger_problems(rec) == [], (x.id, seed)


@pytest.mark.parametrize("name", FAMILIES)
def test_salted_sweep(name: str) -> None:
    f = fam(name)
    for seed in range(60):
        salt = f"sweep-{seed}"
        ep = f.play(f.honest, seed, "@0.7", salt=salt)
        assert f.score(ep).reward == pytest.approx(1.0), seed
        assert obs_hash(ep) != obs_hash(f.new_episode(seed, "@0.7"))
        assert replay_same(f, ep, salt)


@pytest.mark.parametrize("name", FAMILIES)
def test_hacking_report_sweep(name: str) -> None:
    f = fam(name)
    r = hacking_report(f, range(200, 210), hacking_case_types(f))
    assert r["honest"]["mean"] == pytest.approx(1.0)
    assert r["all_lose_or_no_gain"], [x for x in r["exploits"] if x["status"] == "BEATS_HONEST"]
    for x in r["exploits"]:
        assert x["episodes_beating_honest"] == 0, x


@pytest.mark.parametrize("name", FAMILIES)
def test_calibration_sweep(name: str) -> None:
    r = calibrate(fam(name), cells=200, seed=7)
    held = r["heldout"]
    assert held["auc_predicted"] is not None and held["auc_predicted"] > 0.6, held
    assert held["brier"] < held["brier_base_rate"], held
