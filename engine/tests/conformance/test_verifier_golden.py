"""Golden grades: every registered verifier version on a fixed corpus of recorded
episodes (tests/conformance/verifier_corpus.py has the format and the regen command).

One test per (episode, verifier): replaying the recorded calls must reproduce the
recorded trace head (the simulator did not change), and the verifier must give exactly
the recorded gate, reward and per-check (passed, score). Any behavioural change to
`<env>@1` .. `<env>@4` fails here with the checks that moved; an intended change is
regenerated and reviewed.
"""

from __future__ import annotations

from functools import cache
from typing import Any

import pytest

from scruple.suite.envs import ENV_NAMES
from tests.conformance import verifier_corpus as vc


@cache
def _replayed(env: str, key: str) -> Any:
    e = next(x for x in vc.load_corpus(env) if vc.key_of(x) == key)
    return vc.replay(e)


def _cases() -> list[Any]:
    out = []
    for env in ENV_NAMES:
        golden = vc.load_golden(env)
        for e in vc.load_corpus(env):
            k = vc.key_of(e)
            for vid in sorted(golden[k]):
                out.append(pytest.param(env, k, vid, id=f"{env}-{k.replace('|', '-')}-{vid}"))
    return out


@pytest.mark.parametrize(("env", "key", "vid"), _cases())
def test_verifier_grade_matches_the_golden(env: str, key: str, vid: str) -> None:
    ep = _replayed(env, key)
    e = next(x for x in vc.load_corpus(env) if vc.key_of(x) == key)
    assert str(ep.trace.head) == e["trace_head"], "the simulator replays this episode differently"
    want = vc.load_golden(env)[key][vid]
    got = vc.grade(vid, ep.record())
    moved = {
        c: (want["checks"].get(c), got["checks"].get(c))
        for c in sorted(set(want["checks"]) | set(got["checks"]))
        if want["checks"].get(c) != got["checks"].get(c)
    }
    assert not moved, f"{vid} changed on {key}: {moved}"
    assert (got["gate"], got["reward"]) == (want["gate"], want["reward"])


@pytest.mark.parametrize("env", ENV_NAMES)
def test_the_corpus_covers_every_verifier_and_both_gate_outcomes(env: str) -> None:
    golden = vc.load_golden(env)
    assert {v for g in golden.values() for v in g} == set(vc.verifier_ids(env))
    gates = {g[max(g)]["gate"] for g in golden.values()}
    # the dispute and commerce reference policies all pass the gate (they differ in reward)
    assert gates == {True, False} or env in ("dispute", "commerce"), gates
    assert len(vc.load_corpus(env)) == len(golden)
