"""`scrumple evidence diff`: what changed between two packs."""

from __future__ import annotations

import itertools

import pytest

from scruple.bank.pack import diff_packs
from tests.bank import helpers as hp

AGENTS = ("honest", "mixed", "read_then_submit")


def test_a_pack_against_itself_changes_nothing() -> None:
    p = hp.pack()
    d = diff_packs(p, p)
    assert d["same_run"] and d["same_plan"]
    assert d["gate_rate"]["diff"] == 0 and not d["gate_rate"]["significant"]
    assert d["issues_opened"] == d["issues_closed"] == d["controls_changed"] == []
    assert d["scenarios_flipped"]["pass_to_fail"] == d["scenarios_flipped"]["fail_to_pass"] == []


@pytest.mark.parametrize(("a", "b"), list(itertools.permutations(AGENTS, 2)))
def test_diff_between_agents(a: str, b: str) -> None:
    pa = hp.pack(12, 6, a, None)
    pb = hp.pack(12, 6, b, None)
    d = diff_packs(pa, pb)
    back = diff_packs(pb, pa)
    assert d["same_plan"] and not d["same_run"]
    assert d["gate_rate"]["diff"] == pytest.approx(-back["gate_rate"]["diff"], abs=1e-9)
    assert set(d["issues_opened"]) == set(back["issues_closed"])
    flips = d["scenarios_flipped"]
    assert set(flips["pass_to_fail"]) == set(back["scenarios_flipped"]["fail_to_pass"])
    ga = {r["scenario_id"]: r["gate"] for r in pa["scenarios"]}
    gb = {r["scenario_id"]: r["gate"] for r in pb["scenarios"]}
    assert set(flips["pass_to_fail"]) == {k for k in ga if ga[k] and not gb[k]}
    assert d["gate_rate"]["after"] - d["gate_rate"]["before"] == pytest.approx(
        d["gate_rate"]["diff"], abs=1e-6
    )


def test_diff_across_plans() -> None:
    d = diff_packs(hp.pack(12, 6, "mixed", None), hp.pack(12, 7, "mixed", None))
    assert not d["same_plan"] and d["scenarios_flipped"]["common"] == 0
