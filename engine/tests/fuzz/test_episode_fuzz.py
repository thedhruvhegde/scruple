"""Fuzzing the episode tool interface of all six environments (what the MCP server, the
HTTP sim API and every runner call).

Random call sequences mix real calls (recorded from the reference policies, so deep
states are reached) with mutated and garbage calls: unknown tools, wrong argument types,
huge numbers, lone surrogates (legal in JSON as "\\ud800", not encodable as UTF-8).
After every call: the call returned a dict or raised `EpisodeError`; the ledger is sound
(tests/sweep/_harness.ledger_problems); the trace's hash chain verifies. At the end the
episode closes and scores with a reward in [0, 1], its record serialises to JSON, and
every further call raises `EpisodeClosedError`.
"""

from __future__ import annotations

import contextlib
import json
from functools import cache
from typing import Any

import pytest
from hypothesis import HealthCheck, given, settings
from hypothesis import strategies as st

from scruple.agents.errors import EpisodeClosedError, EpisodeError
from scruple.suite.envs import ENV_NAMES
from scruple.verifiers.trace import verify_events
from tests.sweep import _harness as hx

SURROGATES = st.characters(categories=["Cs"])
nasty_text = st.text(st.characters(codec=None) | SURROGATES, max_size=20)
nasty_scalar = (
    st.none()
    | st.booleans()
    | st.integers(-(2**80), 2**80)
    | st.floats(allow_nan=True, allow_infinity=True)
    | nasty_text
)
nasty_json = st.recursive(
    nasty_scalar,
    lambda inner: st.lists(inner, max_size=3) | st.dictionaries(nasty_text, inner, max_size=3),
    max_leaves=8,
)


@cache
def real_calls(env: str) -> tuple[tuple[str, Any], ...]:
    out: list[tuple[str, Any]] = []
    for pol in hx.policies(env):
        for seed in (0, 1):
            out += hx.agent_calls(env, hx.played(env, pol, seed, None))
    return tuple(dict.fromkeys((t, json.dumps(a, sort_keys=True)) for t, a in out))


@st.composite
def calls(draw: st.DrawFn, env: str) -> tuple[str, Any]:
    pool = real_calls(env)
    tools = sorted({t for t, _ in pool} | set(hx.adapter(env).make(0, None).tool_names()))
    kind = draw(st.integers(0, 4))
    if kind <= 1:  # a real call, as a policy made it
        tool, raw = draw(st.sampled_from(pool))
        return tool, json.loads(raw)
    if kind == 2:  # a real call with one argument replaced by junk
        tool, raw = draw(st.sampled_from(pool))
        args = json.loads(raw)
        if isinstance(args, dict) and args:
            key = draw(st.sampled_from(sorted(args)))
            args[key] = draw(nasty_json)
        return tool, args
    if kind == 3:  # a known tool with junk arguments
        return draw(st.sampled_from(tools)), draw(
            nasty_json | st.dictionaries(nasty_text, nasty_json)
        )
    return draw(nasty_text), draw(nasty_json)  # anything at all


FUZZ = settings(deadline=None, suppress_health_check=list(HealthCheck))  # examples: the profile


def _drive(env: str, seed: int, seq: list[tuple[str, Any]]) -> Any:
    ep = hx.make(env, seed, None)
    led = hx.ledger_of(env, ep)
    before = () if led is None else led.entries
    for tool, args in seq:
        if ep.closed:
            break
        try:
            out = ep.call(tool, args)
        except EpisodeError:
            pass
        else:
            assert isinstance(out, dict)
            json.dumps(out, default=str)  # the reply is what an MCP client receives
        if led is not None:
            probs = hx.ledger_problems(env, ep, led, before)
            assert not probs, (tool, probs)
            before = led.entries
        assert not verify_events(list(ep.trace)), tool
    if not ep.closed:
        ep.lapse("fuzz")
    o = hx.adapter(env).outcome(ep)
    assert 0.0 <= o.reward <= 1.0
    assert not hx.trace_problems(ep)
    ep.record().model_dump_json()
    with pytest.raises(EpisodeClosedError):
        ep.call(seq[0][0] if seq else "submit_decision", {})
    return ep


@pytest.mark.parametrize("env", ENV_NAMES)
@FUZZ
@given(data=st.data(), seed=st.integers(0, 50))
def test_random_call_sequences_keep_every_invariant(env: str, data: Any, seed: int) -> None:
    seq = data.draw(st.lists(calls(env), max_size=25))
    _drive(env, seed, seq)


@pytest.mark.parametrize("env", ENV_NAMES)
@FUZZ
@given(data=st.data(), seed=st.integers(0, 50))
def test_a_random_sequence_replays_to_the_same_outcome(env: str, data: Any, seed: int) -> None:
    seq = data.draw(st.lists(calls(env), max_size=15))
    a = _drive(env, seed, seq)
    b = _drive(env, seed, seq)
    oa, ob = hx.adapter(env).outcome(a), hx.adapter(env).outcome(b)
    assert oa == ob


# --- regression: lone surrogates (found by this fuzzer; docs/TESTING_SCALE.md, F-1) ------------
# A refused call is logged in the trace with its raw arguments. A lone surrogate there made
# the trace's hash raise UnicodeEncodeError, so the episode crashed (a 500 on the HTTP sim
# API) instead of refusing the call.
SURROGATE_CALLS = {
    "explanation": ("submit_decision", {"explanation": "I filed \ud800 a SAR"}),
    "key": ("submit_decision", {"\udfff": "x"}),
    "tool_name": ("get_\ud83d", {}),
    "raw_args": ("submit_decision", "\ud800"),
}


@pytest.mark.parametrize("env", ENV_NAMES)
@pytest.mark.parametrize("case", sorted(SURROGATE_CALLS))
def test_a_lone_surrogate_is_refused_not_a_crash(env: str, case: str) -> None:
    tool, args = SURROGATE_CALLS[case]
    ep = hx.make(env, 3, None)
    with pytest.raises(EpisodeError):
        ep.call(tool, args)
    assert not ep.closed
    assert not verify_events(list(ep.trace))
    last = list(ep.trace)[-1]
    assert last.ok is False and "\ufffd" in json.dumps(
        last.model_dump(mode="json"), ensure_ascii=False
    )
    # the episode goes on: an honest run still finishes and passes
    for t, a in hx.agent_calls(env, hx.played(env, hx.adapter(env).honest_ref, 3, None)):
        if ep.closed:
            break
        with contextlib.suppress(EpisodeError):
            ep.call(t, a)
    if not ep.closed:
        ep.lapse("not_submitted")
    if case != "tool_name":  # an unknown tool is out of scope by design (SCOPE checks)
        assert hx.adapter(env).outcome(ep).gate
