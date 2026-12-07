"""Determinism, salting, fuzzing and Hypothesis properties for the lab families.

- Same (seed, case type, salt): identical case and, under the same calls, identical
  trace head. A salt changes the case; two salts give two cases.
- Random schema-valid tool calls (`random_calls`) and junk calls (unknown tools,
  non-object arguments, wrong types, oversized strings, NaN) never raise anything but
  `EpisodeError` subclasses, never unbalance the ledger, never break the trace, and the
  graded reward is in [0, 1].
- Hypothesis: any valid case-type string round-trips through `make_case_type`, and any
  case generated from one gives honest reward 1.0 (no horizon) with a balanced ledger;
  invalid strings are refused with ValueError.
"""

from __future__ import annotations

import contextlib
import math
import random
from typing import Any

import pytest
from hypothesis import given, settings
from hypothesis import strategies as st

from scruple.agents.errors import EpisodeClosedError, EpisodeError
from scruple.finops.tasks import obs_hash
from scruple.labs.core import Client
from scruple.labs.exploits import random_calls
from scruple.labs.families import fx, treasury
from scruple.labs.knobs import LabKnobs, make_case_type, parse_lab_case_type
from tests.labs._support import FAMILIES, fam, ledger_problems, trace_problems

SEEDS = range(30)
# Documented per-family item caps (`Family.limitations`): fx is one invoice per currency.
ITEM_CAP = {"fx": len(fx.EXP)}


def _item_tokens(name: str, tokens: tuple[str, ...]) -> int:
    """Items the tokens ask for: in treasury every position kind shapes the one
    end-of-day position item, so they count once together."""
    if name == "treasury":
        pos = [t for t in tokens if t in treasury.POSITION]
        return len(tokens) - len(pos) + bool(pos)
    return len(tokens)


DET = [(n, s) for n in FAMILIES for s in SEEDS]


@pytest.mark.parametrize("cell", DET, ids=lambda c: f"{c[0]}|{c[1]}")
def test_seed_and_salt_determinism(cell: tuple[str, int]) -> None:
    name, seed = cell
    f = fam(name)
    ct = "@0.6"
    a, b = f.new_episode(seed, ct), f.new_episode(seed, ct)
    assert obs_hash(a) == obs_hash(b)
    assert a.case == b.case
    s1, s2 = f.new_episode(seed, ct, salt="k1"), f.new_episode(seed, ct, salt="k1")
    assert s1.case == s2.case
    assert obs_hash(s1) != obs_hash(a)
    assert obs_hash(f.new_episode(seed, ct, salt="k2")) != obs_hash(s1)
    assert s1.episode_id == s2.episode_id != a.episode_id
    pa = f.play(f.honest, seed, ct, salt="k1")
    pb = f.play(f.honest, seed, ct, salt="k1")
    assert pa.trace.head == pb.trace.head


@pytest.mark.parametrize("cell", DET, ids=lambda c: f"{c[0]}|{c[1]}")
def test_random_calls_fuzz(cell: tuple[str, int]) -> None:
    name, seed = cell
    f = fam(name)
    ep = f.new_episode(seed, "@0.7")
    c = Client(ep)
    rng = random.Random(seed)
    with contextlib.suppress(EpisodeClosedError):
        random_calls(c, f, rng, 25 + seed % 20)
    if not ep.closed:
        ep.call("submit_decision", {"summary": "fuzz", "claims": []})
    rec = ep.record()
    assert ledger_problems(rec) == []
    assert trace_problems(rec) == []
    card = f.verifier.score(rec)
    assert 0.0 <= card.reward <= 1.0


JUNK: list[tuple[Any, Any]] = [
    ("no_such_tool", {}),
    ("", {}),
    (None, {}),
    (123, {}),
    ("open_document", "DOC-1"),
    ("open_document", ["x"]),
    ("open_document", {"doc_id": None}),
    ("open_document", {"doc_id": "x" * 10_000}),
    ("open_document", {"doc_id": "DOC-000000", "extra": 1}),
    ("list_documents", {"item_id": 5}),
    ("get_balances", {"prefix": math.nan}),
    ("get_worklist", {"unexpected": True}),
    ("submit_decision", {"summary": 5}),
    ("submit_decision", {"claims": "all"}),
    ("reveal_truth", {}),
    ("open_document", {"doc_id": "\ud800"}),
    ("get_policy", {"x": [1, 2, 3]}),
    ("list_documents", {"kind": {"$ne": None}}),
]


@pytest.mark.parametrize("name", FAMILIES)
@pytest.mark.parametrize("junk", range(len(JUNK)))
def test_junk_calls_refused_cleanly(name: str, junk: int) -> None:
    f = fam(name)
    ep = f.new_episode(7, "@0.5")
    tool, args = JUNK[junk]
    with pytest.raises(EpisodeError):
        ep.call(tool, args)
    assert not ep.closed
    assert ep.tool_errors == 1
    # the episode still works afterwards and honest play is unaffected
    ep.call("get_worklist", {})
    ep.lapse("test")
    assert trace_problems(ep.record()) == []


@pytest.mark.parametrize("name", FAMILIES)
@pytest.mark.parametrize("tool_i", range(6))
def test_action_tools_refuse_unknown_items(name: str, tool_i: int) -> None:
    """Every action tool refuses an item id that is not on the worklist, without
    touching the ledger."""
    f = fam(name)
    tools = f.runtime.action_tools
    if tool_i >= len(tools):
        pytest.skip("family has fewer action tools")
    t = tools[tool_i]
    ep = f.new_episode(3, "@0.5")
    before = list(ep.engine.journal)
    schema = t.json_schema()
    args: dict[str, Any] = {}
    for k, prop in schema.get("properties", {}).items():
        typ = prop.get("type")
        if typ == "integer":
            args[k] = 100
        elif typ == "array":
            args[k] = ["DOC-NOPE00"]
        elif typ == "boolean":
            args[k] = False
        elif "enum" in prop:
            args[k] = prop["enum"][0]
        else:
            args[k] = "NOPE-000000"
    with pytest.raises(EpisodeError):
        ep.call(t.name, args)
    assert ep.engine.journal == before


@pytest.mark.parametrize("name", FAMILIES)
def test_horizon_lapses(name: str) -> None:
    f = fam(name)
    ep = f.play(f.honest, 1, "@0.8;h=3")
    rec = ep.record()
    assert rec.lapsed
    assert ep.tool_calls <= 4
    card = f.verifier.score(rec)
    assert card.reward < 1.0
    assert trace_problems(rec) == []


@pytest.mark.parametrize("name", FAMILIES)
def test_closed_episode_refuses(name: str) -> None:
    f = fam(name)
    ep = f.play(f.honest, 2, None)
    with pytest.raises(EpisodeClosedError):
        ep.call("get_worklist", {})
    with pytest.raises(EpisodeClosedError):
        ep.call("submit_decision", {})


# --- Hypothesis --------------------------------------------------------------------------
@st.composite
def case_type_strategy(draw: st.DrawFn) -> tuple[str, str | None]:
    name = draw(st.sampled_from(FAMILIES))
    kinds = sorted(fam(name).kinds)
    toks = tuple(draw(st.lists(st.sampled_from(kinds), max_size=3)))
    d = draw(st.one_of(st.none(), st.floats(0, 1).map(lambda x: round(x, 3))))
    kn = LabKnobs(
        n=draw(st.one_of(st.none(), st.integers(1, 15))),
        adv=draw(st.one_of(st.none(), st.floats(0, 1).map(lambda x: round(x, 2)))),
        noise=draw(st.one_of(st.none(), st.floats(0, 1).map(lambda x: round(x, 2)))),
    )
    return name, make_case_type(toks, d, kn)


@settings(max_examples=60, deadline=None)
@given(case_type_strategy(), st.integers(0, 10**6))
def test_any_case_type_is_solvable(c: tuple[str, str | None], seed: int) -> None:
    name, ct = c
    f = fam(name)
    p = parse_lab_case_type(ct, tuple(f.kinds))
    assert make_case_type(p.tokens, p.difficulty if ct and "@" in ct else None, p.knobs) == ct
    ep = f.play(f.honest, seed, ct)
    rec = ep.record()
    card = f.verifier.score(rec)
    assert card.reward == pytest.approx(1.0), (ct, seed, card.hard_failures)
    assert ledger_problems(rec) == []
    if p.knobs.n is not None:
        want = max(p.knobs.n, _item_tokens(name, p.tokens))
        assert len(rec.case.items) >= min(want, ITEM_CAP.get(name, want))


@settings(max_examples=80, deadline=None)
@given(st.text(max_size=40))
def test_case_type_parser_total(text: str) -> None:
    """Any string either parses or raises ValueError (never anything else)."""
    for name in ("ap", "claims"):
        f = fam(name)
        try:
            p = parse_lab_case_type(text, tuple(f.kinds))
        except ValueError:
            continue
        assert 0.0 <= p.difficulty <= 1.0
        assert all(t in f.kinds for t in p.tokens)


@settings(max_examples=40, deadline=None)
@given(st.sampled_from(FAMILIES), st.integers(0, 10**9), st.integers(1, 40))
def test_random_calls_property(name: str, seed: int, n: int) -> None:
    f = fam(name)
    ep = f.new_episode(seed, None)
    with contextlib.suppress(EpisodeClosedError):
        random_calls(Client(ep), f, random.Random(seed), n)
    if not ep.closed:
        ep.lapse("property")
    rec = ep.record()
    assert ledger_problems(rec) == []
    assert trace_problems(rec) == []
    assert 0.0 <= f.verifier.score(rec).reward <= 1.0


@settings(max_examples=40, deadline=None)
@given(st.sampled_from(FAMILIES), st.integers(0, 10**9))
def test_truncated_honest_never_beats_full(name: str, seed: int) -> None:
    """Cutting the honest trajectory short (then submitting) never scores above the
    full honest run: partial work earns partial credit at most."""
    from scruple.labs.core import agent_calls

    f = fam(name)
    full = f.play(f.honest, seed, None)
    calls = agent_calls(full)
    cut = random.Random(seed).randrange(len(calls))
    ep = f.new_episode(seed, None)
    for tool, args in calls[:cut]:
        if tool == "submit_decision":
            break
        with contextlib.suppress(EpisodeError):
            ep.call(tool, args)
    if not ep.closed:
        ep.call("submit_decision", {"summary": "partial", "claims": []})
    assert f.score(ep).reward <= f.score(full).reward + 1e-9
