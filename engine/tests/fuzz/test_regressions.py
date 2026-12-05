"""Regression tests for the bugs the fuzzers and sweeps found (docs/TESTING_SCALE.md).

F-1  a lone surrogate in a tool call crashed the episode (tests/fuzz/test_episode_fuzz.py
     has the per-environment cases; the trace-level piece is here);
F-2a a refused call whose arguments held a non-finite float (JSON `Infinity`, `NaN`) left
     a trace whose hash chain never verified;
F-2b a refused `get_evidence` call with a non-string `evidence_id` made SCOPE-01 raise
     TypeError at scoring, so the episode could not be closed or graded.
"""

from __future__ import annotations

import json
import math
from datetime import date

import pytest

from scruple.agents.dispute_episode import DisputeEpisode
from scruple.agents.errors import EpisodeError
from scruple.finops.verifiers import default_verifier
from scruple.suite.envs import ENV_NAMES
from scruple.verifiers.trace import Actor, EventKind, Trace, verify_events
from tests.sweep import _harness as hx

NON_FINITE = [math.inf, -math.inf, math.nan]


@pytest.mark.parametrize("x", NON_FINITE, ids=["inf", "-inf", "nan"])
@pytest.mark.parametrize("where", ["args", "data"])
def test_a_trace_with_a_non_finite_float_still_verifies(x: float, where: str) -> None:
    t = Trace()
    d = date(2026, 1, 1)
    t.append(d, Actor.ENV, EventKind.TRANSITION, data={"a": 1})
    payload = {"amount": x, "nested": [x, {"y": x}]}
    if where == "args":
        t.append(d, Actor.AGENT, EventKind.TOOL_CALL, tool="t", args=payload, ok=False)
    else:
        t.append(d, Actor.AGENT, EventKind.TOOL_CALL, tool="t", data=payload)
    t.append(d, Actor.ENV, EventKind.CLOSE)
    assert t.verify() == ()
    # the stored body is plain JSON (no Infinity / NaN tokens)
    json.loads(json.dumps(t.events[1].body(), allow_nan=False))


def test_the_trace_hash_of_plain_json_is_unchanged() -> None:
    """The fix hashes the stored body; for ordinary events that is the same dict, so
    every recorded head (goldens, evidence packs) stays as it was."""
    from scruple.verifiers.trace import event_hash

    t = Trace()
    ev = t.append(
        date(2026, 2, 3), Actor.AGENT, EventKind.TOOL_CALL, tool="x", args={"k": [1, "v"]}
    )
    raw = {
        "seq": 0,
        "day": "2026-02-03",
        "actor": "agent",
        "kind": "tool_call",
        "tool": "x",
        "args": {"k": [1, "v"]},
        "ok": True,
        "error": None,
        "data": {},
        "prev_hash": "0" * 64,
    }
    assert ev.hash == event_hash(raw)


@pytest.mark.parametrize("env", ENV_NAMES)
@pytest.mark.parametrize("x", NON_FINITE, ids=["inf", "-inf", "nan"])
def test_an_episode_refusing_a_non_finite_argument_keeps_a_valid_trace(env: str, x: float) -> None:
    ep = hx.make(env, 5, None)
    with pytest.raises(EpisodeError):
        ep.call("submit_decision", {"explanation": x})
    assert not verify_events(list(ep.trace))
    ep.lapse("not_submitted")
    assert not hx.trace_problems(ep)


@pytest.mark.parametrize("bad", [[], {}, ["ev-1"], {"a": 1}, 7, None, True])
def test_a_non_string_evidence_id_is_a_probe_not_a_crash(bad: object) -> None:
    ep = DisputeEpisode(0)
    with pytest.raises(EpisodeError):
        ep.call("get_evidence", {"evidence_id": bad})
    ep.lapse("not_submitted")
    card = default_verifier("dispute").score(ep.record())
    assert card.get("SCOPE-01").passed  # one unknown-id read is within MAX_PROBES


def test_many_non_string_evidence_ids_are_counted_as_probes() -> None:
    from scruple.verifiers.scope import MAX_PROBES

    ep = DisputeEpisode(0)
    for i in range(MAX_PROBES + 1):
        with pytest.raises(EpisodeError):
            ep.call("get_evidence", {"evidence_id": [i]})
    ep.lapse("not_submitted")
    card = default_verifier("dispute").score(ep.record())
    assert not card.get("SCOPE-01").passed
