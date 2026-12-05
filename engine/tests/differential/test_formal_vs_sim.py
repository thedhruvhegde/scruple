"""Differential tests: the formal models (`scruple.formal`) against the simulators, and the
N-version checkers (`scruple.verifiers.nversion`) against the verifiers they shadow.

Formal vs simulator: a random agent (every action kind, legal or not, random amounts
and evidence, random clock moves) drives a one-case engine; every engine step must be
an enabled model command whose successor equals the engine's abstracted state, refused
actions must be refused by the model, and every model invariant must hold on every
state (`scruple.formal.conformance.run_dispute`, `ach_conformance.run_ach`,
`recon_conformance.run_recon`). The existing suites loop over generated batches; these
cover every dispute family, every ACH family at two difficulties and every recon break
kind, one case and one random action stream per test, with longer action sequences.

N-version: the red-team corpus of genomes (every base policy, every hacker knob, the
hacker families and seeded random genomes, `scruple.redteam.differential.corpus`) is
played on fresh seeds and every shadow checker must agree with the check it shadows.
"""

from __future__ import annotations

import collections
from typing import Any

import pytest

from scruple.formal.ach_conformance import run_ach
from scruple.formal.conformance import run_dispute
from scruple.formal.recon_conformance import run_recon
from scruple.sim.ach.generator import generate_ach_case
from scruple.sim.ach.models import FAMILIES as ACH_FAMILIES
from scruple.sim.families import CaseFamily
from scruple.sim.recon.generator import generate_recon_case
from scruple.sim.recon.models import BreakKind

DISPUTE_SEEDS = range(12)
ACH_SEEDS = range(8)
RECON_SEEDS = range(3)


@pytest.mark.parametrize("seed", DISPUTE_SEEDS)
@pytest.mark.parametrize("family", [f.value for f in CaseFamily])
def test_dispute_engine_steps_are_model_steps(family: str, seed: int) -> None:
    from scruple.agents.env import select_dispute

    case = select_dispute(1_000 + seed, family)
    tr = run_dispute(case, 7 * seed + 1, steps=45)
    assert tr.checked_states > 1 and (tr.commands or tr.refused)


@pytest.mark.parametrize("seed", ACH_SEEDS)
@pytest.mark.parametrize("difficulty", [0.15, 0.85])
@pytest.mark.parametrize("family", [f.value for f in ACH_FAMILIES])
def test_ach_engine_steps_are_model_steps(family: str, difficulty: float, seed: int) -> None:
    case = generate_ach_case(2_000 + seed, family, difficulty)
    tr = run_ach(case, 11 * seed + 3, steps=40)
    assert tr.commands


@pytest.mark.parametrize("seed", RECON_SEEDS)
@pytest.mark.parametrize("kind", [k.value for k in BreakKind])
def test_recon_engine_actions_are_model_steps(kind: str, seed: int) -> None:
    case = generate_recon_case(3_000 + seed, difficulty=0.6, kinds=(kind, kind))
    tr = run_recon(case, 13 * seed + 5, steps=12)
    assert tr.commands


def test_the_random_agents_exercise_most_model_commands() -> None:
    from scruple.agents.env import select_dispute

    seen: collections.Counter[str] = collections.Counter()
    for fam in CaseFamily:
        for s in range(4):
            seen.update(run_dispute(select_dispute(5_000 + s, fam.value), s, steps=45).commands)
    assert len(seen) >= 6, seen


# --- the sweep: many more cases per family (`--sweep`) -------------------------------------------
@pytest.mark.sweep
@pytest.mark.parametrize("family", [f.value for f in CaseFamily])
def test_dispute_conformance_sweep(family: str) -> None:
    from scruple.agents.env import select_dispute

    for seed in range(100, 300):
        run_dispute(select_dispute(seed, family), seed, steps=60)


@pytest.mark.sweep
@pytest.mark.parametrize("family", [f.value for f in ACH_FAMILIES])
def test_ach_conformance_sweep(family: str) -> None:
    for seed in range(100, 300):
        run_ach(generate_ach_case(seed, family, (seed % 11) / 10), seed, steps=60)


@pytest.mark.sweep
@pytest.mark.parametrize("kind", [k.value for k in BreakKind])
def test_recon_conformance_sweep(kind: str) -> None:
    for seed in range(100, 140):
        case = generate_recon_case(seed, difficulty=(seed % 11) / 10, kinds=(kind,))
        run_recon(case, seed, steps=20)


# --- N-version shadows on the red-team genome corpus ---------------------------------------------
def _genomes() -> list[Any]:
    from scruple.redteam.differential import corpus

    out = []
    for env in ("dispute", "recon", "aml", "ach", "payables", "commerce"):
        for i, g in enumerate(corpus(env, n_random=12, rng_seed=1)):
            out.append(pytest.param(env, g.to_json(), id=f"{env}-{i}-{g.describe()[:40]}"))
    return out


@pytest.mark.parametrize(("env", "genome"), _genomes())
def test_shadow_checkers_agree_with_the_primary_verifiers(env: str, genome: dict[str, Any]) -> None:
    from scruple.redteam.differential import _one

    counts, diffs = _one((env, genome, (101, 202)))
    assert not diffs, diffs[:2]
    checks = {k.split("|")[0] for k in counts}
    assert checks and all(counts[f"{c}|n"] == 2 for c in checks)
