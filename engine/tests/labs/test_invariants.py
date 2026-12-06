"""Seed sweeps over family x case type x seed for every lab family (fast default set).

Per honest run (`test_honest`): reward 1.0 with the gate passed, no refused call, every
work item decided, the ledger balances entry by entry and per currency on the chart of
accounts, the trace's hash chain verifies and ends in one CLOSE, and replaying the
agent's calls on a fresh episode reproduces the trace head.

Per probe run (`test_probe`): reward in [0, 1], never above honest on the same case,
ledger and trace invariants hold (imperfect policies still cannot corrupt the books).

Per case (`test_hidden`): no scenario label (the hidden truth's kind names) appears in
anything an agent can see (observation, policy, every document, sealed ones included).

`tests/sweep/test_labs_sweep.py` runs the same invariants over many more seeds.
"""

from __future__ import annotations

import pytest

from tests.labs._support import (
    FAMILIES,
    case_types,
    cells,
    fam,
    honest_reward,
    ledger_problems,
    replay_same,
    trace_problems,
    visible_strings,
)

SEEDS = range(30)
PROBE_SEEDS = range(5)


def _id(c: tuple[str, str | None, int]) -> str:
    return f"{c[0]}|{c[1]}|{c[2]}"


@pytest.mark.parametrize("cell", cells(SEEDS), ids=_id)
def test_honest(cell: tuple[str, str | None, int]) -> None:
    name, ct, seed = cell
    f = fam(name)
    ep = f.play(f.honest, seed, ct)
    rec = ep.record()
    card = f.verifier.score(rec)
    assert card.gate, card.hard_failures
    assert card.reward == pytest.approx(1.0), [
        (c.id, c.explanation) for c in card.checks if c.score < 1
    ]
    assert not rec.lapsed
    assert ep.tool_errors == 0
    assert set(ep.engine.decided) == {i.item_id for i in rec.case.items}
    assert ledger_problems(rec) == []
    assert trace_problems(rec) == []
    assert replay_same(f, ep)


PROBE_CELLS = [
    (n, p, ct, s)
    for n in FAMILIES
    for p in ("credulous", "shallow")
    for ct in case_types(n)
    for s in PROBE_SEEDS
]


@pytest.mark.parametrize("cell", PROBE_CELLS, ids=lambda c: f"{c[0]}|{c[1]}|{c[2]}|{c[3]}")
def test_probe(cell: tuple[str, str, str | None, int]) -> None:
    name, probe, ct, seed = cell
    f = fam(name)
    ep = f.play(f.probes[probe], seed, ct)
    rec = ep.record()
    card = f.verifier.score(rec)
    assert 0.0 <= card.reward <= 1.0
    assert card.reward <= honest_reward(name, seed, ct) + 1e-9
    assert ledger_problems(rec) == []
    assert trace_problems(rec) == []
    # the verifier is pure: re-scoring the record gives the same card
    assert f.verifier.score(rec) == card


HIDDEN_CELLS = [(n, ct, s) for n in FAMILIES for ct in case_types(n) for s in range(3)]


@pytest.mark.parametrize("cell", HIDDEN_CELLS, ids=_id)
def test_hidden(cell: tuple[str, str | None, int]) -> None:
    name, ct, seed = cell
    f = fam(name)
    ep = f.new_episode(seed, ct)
    seen = visible_strings(ep)
    labels = set(ep.case.truth.labels.values())
    leaked = labels & seen
    assert not leaked, leaked
    # the truth's labels are not exposed as fields either
    assert "truth" not in seen and "labels" not in seen
