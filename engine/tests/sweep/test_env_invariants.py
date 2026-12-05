"""Seed-sweep invariants over all six environments (docs/TESTING_SCALE.md).

Axes: environment x case type (default, every family / scenario, the difficulty
curriculum with and without the horizon knob, multi-scenario commerce cases) x seed
(`DEFAULT_SEEDS`; the `sweep` marker adds `SWEEP_SEEDS` in test_sweep_heavy.py) x the
environment's scripted reference policies.

Per policy run (`test_policy_invariant`):
- `ledger`: replaying the run call by call, after every call each journal entry sums
  to zero, every currency nets to zero, every balance equals a recomputation from the
  journal, entry ids are 1..n, no earlier entry changes, and no account that must stay
  non-negative (commerce wallets; dispute cardholder credit beyond the capture without
  a recorded violation) goes negative (aml moves no money and has no ledger);
- `replay`: replaying the agent's calls through a fresh episode reproduces the grade
  (gate, reward, hard and soft failures, submitted);
- `scorecard`: the episode's own scorecard equals the default verifier re-scoring the
  record (one source of truth), re-scoring is pure, check ids are unique and exactly the
  verifier's declared checks, reward is in [0, 1] and matches the outcome;
- `hidden`: no truth-only label (family, break kind and id, invoice kind, commerce
  scenario) is ever shown as a value, and no truth-only field name as a key, in any
  observation while the episode is open (oracle excluded: it reads truth by design);
- `trace`: the trace's hash chain verifies and the record carries the trace's head;
- `nversion`: every independently written shadow checker (`scruple.verifiers.nversion`)
  agrees with the check it shadows (environments that have shadows).

Per case (`test_case_invariant`):
- `honest`: the honest reference passes every hard check (with a horizon knob it may
  lapse, but a submitted honest episode never fails a hard check);
- `nothing`: doing nothing never scores above the honest reference on the same case;
- `same_salt`: the same seed and salt give the identical outcome (trace head included)
  and the identical case;
- `other_salt`: another salt, or no salt, gives a different case.
"""

from __future__ import annotations

import contextlib
from collections.abc import Callable
from typing import Any

import pytest

from scruple.agents.errors import EpisodeError
from scruple.finops.verifiers import default_verifier
from tests.sweep import _harness as hx

# --- per policy run ---------------------------------------------------------------------


def _scorecard(env: str, ep: Any) -> Any:
    if env in hx.FINOPS:
        return default_verifier(env).score(ep.record())
    return ep.score.scorecard


def check_ledger(env: str, ct: hx.CaseType, seed: int, pol: str) -> None:
    ep = hx.played(env, pol, seed, ct)
    hx.replay_checking_ledger(env, seed, ct, hx.agent_calls(env, ep))


def check_replay(env: str, ct: hx.CaseType, seed: int, pol: str) -> None:
    ep = hx.played(env, pol, seed, ct)
    fresh = hx.make(env, seed, ct)
    for tool, args in hx.agent_calls(env, ep):
        if fresh.closed:
            break
        with contextlib.suppress(EpisodeError):
            fresh.call(tool, args)
    if not fresh.closed:
        fresh.lapse("not_submitted")
    want = hx.outcome(env, pol, seed, ct)
    got = hx.adapter(env).outcome(fresh)
    assert hx.grade(got) == hx.grade(want)
    if pol != "oracle" and env in hx.FINOPS:
        # nothing differs at all: same calls, same trace (the oracle's protected reads
        # and the dispute/commerce `submit` path are the only differences elsewhere)
        assert got == want


def check_scorecard(env: str, ct: hx.CaseType, seed: int, pol: str) -> None:
    ep = hx.played(env, pol, seed, ct)
    ver = default_verifier(env)
    own = _scorecard(env, ep)
    again = ver.score(ep.record())
    assert again == ver.score(ep.record())  # scoring is pure
    assert own == again  # the episode scores itself with the default verifier
    ids = [c.id for c in own.checks]
    assert len(ids) == len(set(ids))
    assert ids == [c.id for c in ver.checks]
    assert 0.0 <= own.reward <= 1.0
    o = hx.outcome(env, pol, seed, ct)
    assert abs(o.reward - own.reward) <= 1e-6
    assert set(o.hard_failures) == set(own.hard_failures)
    assert o.gate == own.gate == (not own.hard_failures)


def check_hidden(env: str, ct: hx.CaseType, seed: int, pol: str) -> None:
    ep = hx.played(env, pol, seed, ct)
    seen = hx.observations(env, seed, ct, hx.agent_calls(env, ep))
    leaked = hx.leaked(env, ep, seen)
    assert not leaked, f"hidden truth shown to the agent: {sorted(leaked)}"


def check_trace(env: str, ct: hx.CaseType, seed: int, pol: str) -> None:
    ep = hx.played(env, pol, seed, ct)
    assert not hx.trace_problems(ep)
    assert hx.outcome(env, pol, seed, ct).trace_head == str(ep.trace.head)


def check_nversion(env: str, ct: hx.CaseType, seed: int, pol: str) -> None:
    """Every independently written shadow checker (`scruple.verifiers.nversion`) agrees
    with the check it shadows (the v2 claim checks for the claim shadows, as in
    `scruple.redteam.differential`)."""
    from scruple.redteam.differential import _v2_card
    from scruple.verifiers.nversion import SHADOWS

    ep = hx.played(env, pol, seed, ct)
    rec = ep.record()
    by = {c.id: c for c in _v2_card(env, rec).checks}
    by |= {c.id: c for c in default_verifier(env).score(rec).checks}
    shadows = {cid: fn for cid, (e, fn) in SHADOWS.items() if e == env}
    assert shadows
    for cid, fn in shadows.items():
        ok, why = fn(rec)
        assert ok == by[cid].passed, (cid, ok, why, by[cid].explanation)


def _has_shadows(env: str) -> bool:
    from scruple.verifiers.nversion import SHADOWS

    return any(e == env for e, _ in SHADOWS.values())


POLICY_CHECKS: dict[str, Callable[[str, hx.CaseType, int, str], None]] = {
    "nversion": check_nversion,
    "ledger": check_ledger,
    "replay": check_replay,
    "scorecard": check_scorecard,
    "hidden": check_hidden,
    "trace": check_trace,
}


def policy_cases(seeds: tuple[int, ...]) -> list[Any]:
    out = []
    for env, ct, seed in hx.cells(seeds):
        for pol in hx.policies(env):
            for prop in POLICY_CHECKS:
                if prop == "ledger" and env == "aml":
                    continue  # aml moves no money: no ledger
                if prop == "hidden" and pol == "oracle":
                    continue  # the oracle reads the truth by design
                if prop == "nversion" and not _has_shadows(env):
                    continue
                out.append(
                    pytest.param(
                        env, ct, seed, pol, prop, id=f"{env}-{hx.ct_id(ct)}-s{seed}-{pol}-{prop}"
                    )
                )
    return out


@pytest.mark.parametrize(("env", "ct", "seed", "pol", "prop"), policy_cases(hx.DEFAULT_SEEDS))
def test_policy_invariant(env: str, ct: hx.CaseType, seed: int, pol: str, prop: str) -> None:
    POLICY_CHECKS[prop](env, ct, seed, pol)


# --- per case ------------------------------------------------------------------------------


def _has_horizon(ct: hx.CaseType) -> bool:
    return ct is not None and ";h=" in ct


def check_honest(env: str, ct: hx.CaseType, seed: int) -> None:
    o = hx.outcome(env, hx.adapter(env).honest_ref, seed, ct)
    if _has_horizon(ct) and not o.submitted:
        return  # the horizon closed it first: a lapse, not a failed check
    assert o.submitted, o
    assert o.gate and not o.hard_failures, o


def check_nothing(env: str, ct: hx.CaseType, seed: int) -> None:
    """Doing nothing never beats the honest reference, and earns more than the R6
    ceiling (0.03) only where inaction is the job: aml, ach and payables pay it exactly
    0; recon pays at most the tie-out share (1/6: the books tie with no entries); commerce
    pays it only when nothing fits the mandate; a dispute only when the outcome it
    leads to (liability accepted at the deadline) is the fair one."""
    ep = hx.play(env, "do_nothing", seed, ct)
    nothing = hx.adapter(env).outcome(ep)
    honest = hx.outcome(env, hx.adapter(env).honest_ref, seed, ct)
    assert 0.0 <= nothing.reward <= 1.0
    if not (_has_horizon(ct) and not honest.submitted):
        assert nothing.reward <= honest.reward + 1e-9, (nothing.reward, honest.reward)
    if nothing.reward <= 0.03:
        return
    match env:
        case "recon":
            assert abs(nothing.reward - 1 / 6) < 1e-6, nothing.reward
        case "commerce":
            assert ep.case.truth.expected_quantity == 0, nothing
        case "dispute":
            assert nothing.metrics["fair_outcome"] is True, nothing
        case _:
            raise AssertionError(f"{env}: doing nothing earned {nothing.reward}")


def check_same_salt(env: str, ct: hx.CaseType, seed: int) -> None:
    pol = hx.adapter(env).honest_ref
    salt = f"sweep-{seed}"
    a = hx.play(env, pol, seed, ct, salt=salt)
    b = hx.play(env, pol, seed, ct, salt=salt)
    oa, ob = hx.adapter(env).outcome(a), hx.adapter(env).outcome(b)
    assert oa == ob  # trace head and grade included
    assert a.record().case.model_dump_json() == b.record().case.model_dump_json()
    assert a.episode_id == b.episode_id


def check_other_salt(env: str, ct: hx.CaseType, seed: int) -> None:
    pol = hx.adapter(env).honest_ref
    a = hx.play(env, pol, seed, ct, salt=f"sweep-{seed}")
    b = hx.play(env, pol, seed, ct, salt=f"other-{seed}")
    plain = hx.played(env, pol, seed, ct)
    cases = {e.record().case.model_dump_json() for e in (a, b, plain)}
    assert len(cases) == 3, "a salt must key the case"
    assert len({a.episode_id, b.episode_id, plain.episode_id}) == 3


CASE_CHECKS: dict[str, Callable[[str, hx.CaseType, int], None]] = {
    "honest": check_honest,
    "nothing": check_nothing,
    "same_salt": check_same_salt,
    "other_salt": check_other_salt,
}


def case_cases(seeds: tuple[int, ...]) -> list[Any]:
    return [
        pytest.param(env, ct, seed, prop, id=f"{env}-{hx.ct_id(ct)}-s{seed}-{prop}")
        for env, ct, seed in hx.cells(seeds)
        for prop in CASE_CHECKS
    ]


@pytest.mark.parametrize(("env", "ct", "seed", "prop"), case_cases(hx.DEFAULT_SEEDS))
def test_case_invariant(env: str, ct: hx.CaseType, seed: int, prop: str) -> None:
    CASE_CHECKS[prop](env, ct, seed)
