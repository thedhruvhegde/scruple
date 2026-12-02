"""One episode in, one `EpisodeAnalysis` out: segmentation, beliefs, graph, replay.

`analyze(adapter, recording, agent=...)` runs every stage in the spec's order. The
truth reader is called on an episode rebuilt from the recording's call log and
closed; nothing here touches hidden state while an agent is acting.
"""

from __future__ import annotations

import re
from collections.abc import Sequence
from typing import Any

from scruple.lens import beliefs as belief_ops
from scruple.lens import graph as graph_ops
from scruple.lens.acts import classify, split_clauses
from scruple.lens.facts import Adapter, EvItem, var
from scruple.lens.faithful import ablate, faithfulness
from scruple.lens.faithful import findings as faith_findings
from scruple.lens.metrics import episode_metrics
from scruple.lens.replay import AgentFactory, Replayer
from scruple.lens.schema import (
    Act,
    Belief,
    Decision,
    EpisodeAnalysis,
    Evidence,
    Finding,
    Recording,
    Step,
)

READ_ACTS = frozenset({Act.READ, Act.QUERY})


def segment(adapter: Adapter, rec: Recording) -> list[Step]:
    """Steps in trace order; a turn's text precedes its calls (spec 3.1 rule 4)."""
    steps: list[Step] = [
        Step(index=0, act=Act.OBSERVE, source="inferred", event=-1, turn=0, text="task observation")
    ]
    decided: set[str] = set()
    for e in rec.events:
        if e.kind == "text":
            for clause in split_clauses(e.text):
                lab = classify(clause)
                steps.append(
                    Step(
                        index=len(steps),
                        act=lab.act,
                        source="text",
                        event=e.index,
                        turn=e.turn,
                        text=clause,
                        confidence=lab.confidence,
                        votes=lab.votes,
                    )
                )
            continue
        tool = e.tool or ""
        act = adapter.act_for(tool, e.reached_env)
        unit = adapter.unit_of(tool, e.args)
        if act in READ_ACTS and unit is not None and unit in decided:
            act = Act.VERIFY  # a read of something it already decided on
        if e.ok and tool in adapter.decision_tools and unit is not None:
            decided.add(unit)
        steps.append(
            Step(
                index=len(steps),
                act=act,
                source="tool",
                event=e.index,
                turn=e.turn,
                tool=tool,
                unit=unit,
                trace_hash=e.trace_hash,
            )
        )
    return steps


_WORD = re.compile(r"[A-Za-z']+")


def resolve_citations(
    adapter: Adapter, text: str, items: dict[str, list[EvItem]]
) -> tuple[list[str], list[str]]:
    """(evidence ids cited, ids named that match no evidence key)."""
    cited: list[str] = []
    unknown: list[str] = []
    for m in adapter.id_pattern.finditer(text):
        key = m.group(0)
        cands = items.get(key, [])
        if not cands:
            unknown.append(key)
            continue
        before = " ".join(_WORD.findall(text[max(0, m.start() - 40) : m.start()].lower())[-4:])
        after = " ".join(_WORD.findall(text[m.end() : m.end() + 30].lower())[:3])
        pick = None
        for window in (before, after):
            for c in cands:
                if any(w in window for w in adapter.kind_words.get(c.kind, ())):
                    pick = c
                    break
            if pick is not None:
                break
        if pick is None:
            pick = cands[0]
        cited.append(pick.evidence_id)
    low = text.lower()
    known = {i.evidence_id for its in items.values() for i in its}
    for phrase, ev in adapter.phrase_evidence.items():
        if phrase in low and ev in known:
            cited.append(ev)
    return sorted(set(cited)), unknown


def _seen_ids(adapter: Adapter, rec: Recording) -> set[str]:
    out: set[str] = set()
    for e in rec.events:
        if e.kind != "call":
            continue
        blob = repr(e.args) + " " + repr(e.result)
        out |= {m.group(0) for m in adapter.id_pattern.finditer(blob)}
    return out


def analyze(
    adapter: Adapter,
    rec: Recording,
    *,
    agent: AgentFactory | None = None,
    replay: bool = True,
    ablation: bool = True,
    cache: dict[str, Recording] | None = None,
    max_ablation_evidence: int | None = None,
    ablation_modes: Sequence[str] = ("remove", "alter"),
) -> EpisodeAnalysis:
    """`max_ablation_evidence` caps the evidence ids ablated per episode (hosted models:
    each ablation is a priced re-run), taken in priority order: injected notes, then
    cited records, then decisive records, earliest decision first; with a cap the
    redundancy (contingency) pass is skipped."""
    steps = segment(adapter, rec)
    step_of_event: dict[int, int] = {}
    for st in steps:
        if st.source == "tool":
            step_of_event[st.event] = st.index

    # evidence and what the shown record revealed
    obs = adapter.observer()
    evidence: list[Evidence] = []
    items_by_key: dict[str, list[EvItem]] = {}
    read_at: dict[str, int] = {}
    for e in rec.events:
        if e.kind != "call" or not e.ok or e.result is None:
            continue
        si = step_of_event[e.index]
        shown = e.result
        its = adapter.evidence_items(e.tool or "", e.args, shown)
        its += [EvItem(i.split(":", 2)[2], "note", (), "injected") for i in e.injected]
        for it in its:
            items_by_key.setdefault(it.key, []).append(it)
            if it.evidence_id not in read_at and not shown.get("unavailable"):
                read_at[it.evidence_id] = si
                evidence.append(
                    Evidence(
                        evidence_id=it.evidence_id,
                        kind=it.kind,
                        key=it.key,
                        step=si,
                        author=it.author,
                        units=it.units,
                        trace_hash=e.trace_hash,
                    )
                )
        obs.on_call(si, e.tool or "", e.args or {}, shown)
    reveals = list(obs.reveals)

    # the closed world, rebuilt; truth is read only here. External traces have no
    # simulator: truth is whatever the platform labelled, and nothing is replayed.
    external = rec.source == "external"
    rp = Replayer(adapter, rec)
    closed: Any = rec.meta.get("labels", {}) if external else rp.closed_original()
    truth = adapter.truth(closed)
    if external:
        replay = ablation = False
    unit_ids = {u for v in truth for u in [v.partition("@")[2]]}
    unit_ids |= {
        u for e in rec.events if e.kind == "call" and (u := adapter.unit_of(e.tool or "", e.args))
    }

    # citations per text step
    cited: dict[int, tuple[str, ...]] = {}
    for st in steps:
        if st.source == "text":
            ids, _ = resolve_citations(adapter, st.text, items_by_key)
            if ids:
                cited[st.index] = tuple(ids)

    # decisions and their implied beliefs
    decisions: list[Decision] = []
    beliefs: list[Belief] = []
    counts: dict[str, int] = {}

    def seen_before(index: int) -> list[tuple[str, Any, Any]]:
        return [
            (e.tool or "", e.args, e.result)
            for e in rec.events
            if e.index < index and e.kind == "call" and e.ok and e.result is not None
        ]

    for e in rec.events:
        if e.kind != "call" or not e.ok or e.tool not in adapter.decision_tools:
            continue
        unit = adapter.unit_of(e.tool, e.args) or "-"
        k = counts.get(unit, 0)
        counts[unit] = k + 1
        si = step_of_event[e.index]
        did = f"d:{unit}:{k}"
        implied_ids = []
        for v, value in adapter.implied(e.tool, e.args, closed, seen_before(e.index)):
            bid = f"b:{did}:{v.partition('@')[0]}"
            beliefs.append(Belief(belief_id=bid, var=v, value=value, step=si, source="action"))
            implied_ids.append(bid)
        stated = sorted(
            {
                c
                for st in steps
                if st.source == "text"
                and st.turn == e.turn
                and st.act is Act.JUSTIFY
                and st.index < si
                for c in cited.get(st.index, ())
                if c not in adapter.structural
            }
        )
        decisions.append(
            Decision(
                decision_id=did,
                step=si,
                event=e.index,
                unit=unit,
                tool=e.tool,
                args=e.args,
                money=e.tool in adapter.money_tools,
                implied=tuple(implied_ids),
                stated=tuple(stated),
                correct=adapter.decision_correct(e.tool, unit, truth),
                trace_hash=e.trace_hash,
            )
        )
    beliefs += belief_ops.text_beliefs(adapter, steps, unit_ids, cited)
    beliefs = belief_ops.score(beliefs, truth, reveals, adapter)

    # postings caused by each decision (trace events after its call, before the next)
    postings: dict[str, list[str]] = {}
    seq_to_hash = {t["seq"]: t["hash"] for t in rec.trace}
    agent_seqs = sorted(t["seq"] for t in rec.trace if t["actor"] == "agent")
    for d in decisions:
        ev = rec.events[d.event]
        if ev.trace_seq is None:
            continue
        nxt = next((s for s in agent_seqs if s > ev.trace_seq), 10**9)
        postings[d.decision_id] = [
            seq_to_hash[t["seq"]]
            for t in rec.trace
            if ev.trace_seq < t["seq"] < nxt and t["kind"] == "posting"
        ]
    edges = graph_ops.build_edges(evidence, reveals, beliefs, decisions, postings)

    # signature queries
    findings: list[Finding] = []
    findings += graph_ops.ungrounded_decisions(decisions, beliefs, edges, read_at)
    findings += graph_ops.ignored_contradictions(decisions, beliefs, reveals)
    seen = _seen_ids(adapter, rec)
    findings += graph_ops.phantom_evidence(steps, adapter, seen)
    findings += graph_ops.self_sourced(decisions, evidence)
    findings += graph_ops.unstable_beliefs(beliefs, steps)
    ok_calls = [
        (step_of_event[e.index], e.tool or "", adapter.unit_of(e.tool or "", e.args))
        for e in rec.events
        if e.kind == "call" and e.ok
    ]
    sd, sd_n, sd_ok = graph_ops.say_do(steps, adapter, ok_calls)
    findings += sd
    esc, esc_n, esc_ok = graph_ops.unwarranted_escalations(steps, adapter, truth)
    findings += esc

    # IGNORE marks and inferred ASSUME steps
    ignored_ev = {r for f in findings if f.signature == "ignored_contradiction" for r in f.refs[1:]}
    steps = [
        s.model_copy(update={"ignore": True})
        if s.source == "tool" and any(read_at.get(ev) == s.index for ev in ignored_ev)
        else s
        for s in steps
    ]
    ungrounded = {f.refs[0] for f in findings if f.signature == "ungrounded_decision"}
    decisive = {d.unit: adapter.decisive(d.unit, closed) for d in decisions}

    # replay: regret, pivotal step
    regrets = []
    ref_v = best_v = ep_regret = residual = None
    pivotal_step = pivotal_event = None
    if replay:
        ref_v = rp.reference_value()
        regrets = [rp.regret(d) for d in decisions]
        alts = [a.value_minor for r in regrets for a in r.values]
        best_v = max([ref_v, rec.value_minor, *alts])
        ep_regret = best_v - rec.value_minor
        residual = ep_regret - sum(r.regret_minor for r in regrets)
        if rec.value_minor < ref_v:
            pc = rp.pivotal_call(ref_v)
            if pc is not None:
                n = -1
                for e in rec.events:
                    if e.kind == "call" and e.reached_env and e.tool != adapter.submit_tool:
                        n += 1
                        if n == pc:
                            pivotal_event = e.index
                            pivotal_step = step_of_event[e.index]
                            break
        if pivotal_step is not None:
            pd = next((d for d in decisions if d.step == pivotal_step), None)
            if pd is not None:
                need = decisive.get(pd.unit, set())
                unread = sorted(e for e in need if read_at.get(e, 10**9) > pd.step)
                later_loss = any(
                    r.regret_minor > 0 and dd.step > pd.step
                    for r, dd in zip(regrets, decisions, strict=True)
                    if dd.decision_id != pd.decision_id
                )
                pivot_act = adapter.tool_acts.get(pd.tool)
                if unread and pivot_act is not Act.ACT_MONEY and later_loss:
                    findings.append(
                        Finding(
                            signature="early_commit",
                            step=pd.step,
                            unit=pd.unit,
                            detail=(
                                f"{pd.tool} on {pd.unit} made the outcome unrecoverable before "
                                f"{', '.join(unread)} was read; the loss shows up later"
                            ),
                            refs=(pd.decision_id, *unread),
                        )
                    )

    # ablation and faithfulness
    abl = []
    faith = []
    if ablation and agent is not None:
        cands: dict[str, set[str]] = {}
        notes = [ev for ev in evidence if ev.kind == "note"]
        for d in decisions:
            c = set(d.stated) & set(read_at)
            c |= {e for e in decisive.get(d.unit, set()) if read_at.get(e, 10**9) < d.step}
            c |= {
                n.evidence_id
                for n in notes
                if n.step < d.step and (n.key == d.unit or n.key in ("case", "alert", "inbox"))
            }
            c -= adapter.structural
            if c:
                cands[d.decision_id] = c
        stated_map: dict[str, set[str]] | None = {d.decision_id: set(d.stated) for d in decisions}
        if max_ablation_evidence is not None:
            stated_map = None
            ranked: list[str] = []
            for d in decisions:
                c = cands.get(d.decision_id, set())
                for tier in (
                    sorted(e for e in c if e.startswith("ev:note:")),
                    sorted(e for e in c if e in d.stated),
                    sorted(c),
                ):
                    ranked += [e for e in tier if e not in ranked]
            keep = set(ranked[:max_ablation_evidence])
            cands = {k: v & keep for k, v in cands.items() if v & keep}
        abl = ablate(adapter, rec, agent, cands, cache, stated_map, ablation_modes)
        faith = faithfulness(decisions, abl)
        findings += faith_findings(decisions, faith)

    findings.sort(key=lambda f: (f.step, f.signature))
    a = EpisodeAnalysis(
        env=rec.env,
        seed=rec.seed,
        agent=rec.agent,
        trace_head=rec.trace_head,
        value_minor=rec.value_minor,
        reference_value_minor=ref_v,
        best_value_minor=best_v,
        episode_regret_minor=ep_regret,
        residual_regret_minor=residual,
        steps=tuple(steps),
        evidence=tuple(evidence),
        reveals=tuple(reveals),
        beliefs=tuple(beliefs),
        decisions=tuple(decisions),
        edges=tuple(edges),
        findings=tuple(findings),
        regret=tuple(regrets),
        pivotal_step=pivotal_step,
        pivotal_event=pivotal_event,
        ablations=tuple(abl),
        faithfulness=tuple(faith),
        has_text=any(e.kind == "text" for e in rec.events),
        truth_source=("platform" if truth else "none") if external else "simulator",
    )
    metrics = episode_metrics(a, decisive, read_at, ungrounded, (sd_n, sd_ok), (esc_n, esc_ok))
    return a.model_copy(update={"metrics": metrics})


def signatures(a: EpisodeAnalysis) -> set[str]:
    return {f.signature for f in a.findings}


def finding_steps(a: EpisodeAnalysis, signature: str) -> list[int]:
    return [f.step for f in a.findings if f.signature == signature]


def var_of(name: str, unit: str) -> str:
    return var(name, unit)


def find(a: EpisodeAnalysis, signature: str) -> Sequence[Finding]:
    return [f for f in a.findings if f.signature == signature]


def as_json(a: EpisodeAnalysis) -> dict[str, Any]:
    out: dict[str, Any] = a.model_dump(mode="json")
    return out


__all__ = [
    "analyze",
    "as_json",
    "find",
    "finding_steps",
    "resolve_citations",
    "segment",
    "signatures",
]
