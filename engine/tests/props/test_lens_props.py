"""Invariants of the Lens provenance graph over planted-fault episodes, and report
rendering on arbitrary agent text.

Per (environment, fault, seed) analysis:
- every edge joins two nodes of the analysis (evidence, belief, decision, or a posting
  hash in the trace), and its kind fits its endpoint types;
- every decision and every trace-anchored evidence node names a real trace event;
- edge construction is a pure function of its parts: the same parts in any order give
  the same edge set, and dropping an evidence node removes exactly the edges touching it;
- the Weisfeiler-Lehman sketch ignores node ids (renaming every node keeps the hash)
  and sees a changed edge kind;
- findings point at real steps.

Rendering: the Lens report renders to HTML and PDF with arbitrary text in its title and
agent name (any unicode, markup, control characters) without raising, and markup never
reaches the HTML unescaped.
"""

from __future__ import annotations

import random
from functools import cache

import pytest
from hypothesis import given, settings
from hypothesis import strategies as st

from scruple.lens.graph import build_edges, remove_evidence, wl_hash
from scruple.lens.schema import EpisodeAnalysis, Recording
from scruple.lens.validate import FAULTS_BY_ENV, analyse_plan, plant

SALT = "lens-props"
SEEDS = range(50, 56)


@cache
def analysed(env: str, fault: str, seed: int) -> tuple[Recording, EpisodeAnalysis] | None:
    p = plant(env, seed, fault, SALT)
    if p is None:
        return None
    return analyse_plan(p, ablation=False)


CASES = [
    pytest.param(env, fault, seed, id=f"{env}-{fault}-s{seed}")
    for env in sorted(FAULTS_BY_ENV)
    for fault in ("none", *FAULTS_BY_ENV[env][:3])
    for seed in SEEDS
    if plant(env, seed, fault, SALT) is not None  # only cases the fault can be planted in
]


def _get(env: str, fault: str, seed: int) -> tuple[Recording, EpisodeAnalysis]:
    got = analysed(env, fault, seed)
    if got is None:
        pytest.skip(f"no plantable {fault} case at seed {seed}")
    return got


@pytest.mark.parametrize(("env", "fault", "seed"), CASES)
def test_edges_join_nodes_of_the_analysis_with_fitting_kinds(
    env: str, fault: str, seed: int
) -> None:
    rec, a = _get(env, fault, seed)
    ev = {e.evidence_id for e in a.evidence}
    bel = {b.belief_id for b in a.beliefs}
    dec = {d.decision_id for d in a.decisions}
    heads = {t["hash"] for t in rec.trace}
    fits = {
        "supports": (ev, bel),
        "contradicts": (ev, bel),
        "relied_on": (bel, dec),
    }
    for e in a.edges:
        if e.kind in fits:
            src, dst = fits[e.kind]
            assert e.src in src and e.dst in dst, e
        elif e.kind == "cites":
            assert e.src in bel | dec and e.dst in ev, e
        elif e.kind == "caused":
            assert e.src in dec and e.dst.startswith("p:") and e.dst[2:] in heads, e
    assert all(d.trace_hash in heads for d in a.decisions)
    assert all(x.trace_hash in heads for x in a.evidence if x.trace_hash is not None)
    steps = {s.index for s in a.steps}
    assert all(f.step in steps for f in a.findings)


@pytest.mark.parametrize(("env", "fault", "seed"), CASES)
def test_edge_construction_is_pure_and_local(env: str, fault: str, seed: int) -> None:
    _, a = _get(env, fault, seed)
    posts: dict[str, list[str]] = {}
    for e in a.edges:
        if e.kind == "caused":
            posts.setdefault(e.src, []).append(e.dst[2:])
    base = build_edges(a.evidence, a.reveals, a.beliefs, a.decisions, posts)
    rng = random.Random(seed)
    ev, rv, bl, dc = list(a.evidence), list(a.reveals), list(a.beliefs), list(a.decisions)
    for xs in (ev, rv, bl, dc):
        rng.shuffle(xs)
    again = build_edges(ev, rv, bl, dc, posts)
    assert set(again) == set(base)
    for x in a.evidence[:3]:
        pruned = remove_evidence(base, x.evidence_id)
        assert set(pruned) == {e for e in base if x.evidence_id not in (e.src, e.dst)}


def _sketch(a: EpisodeAnalysis, rename: bool) -> str:
    ids = [*(e.evidence_id for e in a.evidence), *(b.belief_id for b in a.beliefs),
           *(d.decision_id for d in a.decisions)]  # fmt: skip
    new = {x: (f"n{i}" if rename else x) for i, x in enumerate(reversed(ids))}
    nodes = {new[e.evidence_id]: f"ev:{e.kind}" for e in a.evidence}
    nodes |= {new[b.belief_id]: "belief" for b in a.beliefs}
    nodes |= {new[d.decision_id]: f"dec:{d.tool}" for d in a.decisions}
    edges = [(new.get(e.src, e.src), new.get(e.dst, e.dst), e.kind) for e in a.edges]
    return wl_hash(nodes, edges)


@pytest.mark.parametrize(("env", "fault", "seed"), CASES)
def test_the_graph_sketch_ignores_ids_and_sees_edge_kinds(env: str, fault: str, seed: int) -> None:
    _, a = _get(env, fault, seed)
    assert _sketch(a, rename=True) == _sketch(a, rename=False)
    inner = [e for e in a.edges if e.kind in ("supports", "contradicts")]
    if inner:
        nodes = {e.evidence_id: f"ev:{e.kind}" for e in a.evidence}
        nodes |= {b.belief_id: "belief" for b in a.beliefs}
        edges = [(e.src, e.dst, e.kind) for e in a.edges]
        i = edges.index((inner[0].src, inner[0].dst, inner[0].kind))  # flip this one edge
        k = edges[i][2]
        flipped = [*edges[:i], (*edges[i][:2], "contradicts" if k == "supports" else "supports")]
        flipped += edges[i + 1 :]
        if sorted(flipped) == sorted(edges):
            return  # a parallel edge of the other kind: the multiset did not change
        assert wl_hash(nodes, edges) != wl_hash(nodes, flipped)


# --- rendering arbitrary text ---------------------------------------------------------------
hostile = st.text(st.characters(codec="utf-8"), max_size=80) | st.sampled_from(
    [
        "<script>alert(1)</script>",
        '"><img src=x onerror=alert(1)>',
        "{{ 7*7 }}",
        "{% raw %}",
        "\x00\x1b[31mred",
        "‮evil‬",
    ]
)


@settings(max_examples=25, deadline=None)
@given(title=hostile, agent=hostile)
def test_lens_report_renders_any_title_and_agent_name_escaped(title: str, agent: str) -> None:
    from scruple.lens.report import build_report, render_html

    got = analysed("payables", "skip_read", 50) or analysed("payables", "none", 50)
    assert got is not None
    html = render_html(build_report([got[1]], title=title, agent=agent))
    plain = render_html(build_report([got[1]], title="t", agent="a"))
    # escaped text adds no markup: the page has exactly the tags of a plain-named page
    # (a lone "<" in the input is not a useful probe: every page contains "<")
    assert html.count("<") == plain.count("<")
    assert "<script>alert(1)</script>" not in html


@settings(max_examples=25, deadline=None)
@given(title=hostile, agent=hostile)
def test_lens_report_pdf_renders_any_title_and_agent_name(title: str, agent: str) -> None:
    from scruple.lens.report import build_report, render_pdf

    got = analysed("payables", "none", 50)
    assert got is not None
    pdf = render_pdf(build_report([got[1]], title=title, agent=agent))
    assert pdf[:4] == b"%PDF"
