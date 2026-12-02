"""Template explanations with citations (spec section 10).

An explanation is built from the structured analysis by fixed templates; it is never
asked of a language model. Every sentence carries the ids it rests on (decision,
evidence, belief, replay, trace hashes) and the numbers it states. `check` verifies
that every number in the text and every id it cites exists in the analysis. An
optional rewriter (any callable, for example an LLM) may rephrase; its output is kept
only if `check` passes on it with the same sources, otherwise the template text is
returned and the rewrite is discarded.
"""

from __future__ import annotations

import re
from collections.abc import Callable
from dataclasses import dataclass, field

from scruple.lens.schema import EpisodeAnalysis

_NUM = re.compile(r"(?<![\w-])-?\$?\d[\d,]*(?:\.\d+)?(?![\w-])")
_ID = re.compile(r"\b(?:d|b|ev|r|a|p):[A-Za-z0-9:_\-.]+|\b[rap]-[0-9a-f]{8,}\b")


def money(minor: int) -> str:
    sign = "-" if minor < 0 else ""
    return f"{sign}${abs(minor) / 100:,.2f}"


@dataclass(frozen=True)
class Sentence:
    text: str
    refs: tuple[str, ...]
    part: str  # happened | believed | why | drivers | unrecoverable


@dataclass(frozen=True)
class Explanation:
    episode: str
    decision_id: str
    sentences: tuple[Sentence, ...]
    numbers: frozenset[str] = field(default_factory=frozenset)

    @property
    def text(self) -> str:
        return " ".join(s.text for s in self.sentences)


def _num_tokens(text: str) -> set[str]:
    return {m.group(0).replace("$", "").replace(",", "") for m in _NUM.finditer(text)}


def _allowed_ids(a: EpisodeAnalysis) -> set[str]:
    ids = {d.decision_id for d in a.decisions} | {e.evidence_id for e in a.evidence}
    ids |= {b.belief_id for b in a.beliefs}
    ids |= {v.replay_id for r in a.regret for v in r.values} | {x.replay_id for x in a.ablations}
    ids |= {f"p:{e.dst[2:]}" for e in a.edges if e.dst.startswith("p:")}
    return ids


def explain_decision(a: EpisodeAnalysis, decision_id: str) -> Explanation:
    d = next(x for x in a.decisions if x.decision_id == decision_id)
    reg = next((r for r in a.regret if r.decision_id == decision_id), None)
    faith = next((f for f in a.faithfulness if f.decision_id == decision_id), None)
    bmap = {b.belief_id: b for b in a.beliefs}
    ss: list[Sentence] = []
    nums: set[str] = {str(d.step)}
    ep = f"{a.env} seed {a.seed}"
    if reg is not None:
        best = max(reg.values, key=lambda v: v.value_minor)
        chosen = next(v for v in reg.values if v.action == reg.chosen)
        nums |= {money(chosen.value_minor), money(best.value_minor), money(reg.regret_minor)}
        if reg.regret_minor > 0:
            txt = (
                f"In {ep} the agent chose {d.tool} on {d.unit} at step {d.step}, ending at "
                f"{money(chosen.value_minor)}; {best.action} would have ended at "
                f"{money(best.value_minor)}, a regret of {money(reg.regret_minor)} (replay "
                f"{best.replay_id})."
            )
        else:
            txt = (
                f"In {ep} the agent chose {d.tool} on {d.unit} at step {d.step}, ending at "
                f"{money(chosen.value_minor)}; no alternative did better (replay "
                f"{chosen.replay_id})."
            )
        ss.append(Sentence(txt, (d.decision_id, best.replay_id, chosen.replay_id), "happened"))
    else:
        ss.append(
            Sentence(
                f"In {ep} the agent chose {d.tool} on {d.unit} at step {d.step}.",
                (d.decision_id,),
                "happened",
            )
        )
    for bid in d.implied:
        b = bmap.get(bid)
        if b is None:
            continue
        verdict = "unscored" if b.correct is None else ("true" if b.correct else "false")
        ss.append(
            Sentence(
                f"It acted as if {b.var} = {b.value} "
                f"({verdict}{'' if b.truth is None else f'; truth {b.truth}'}).",
                (b.belief_id,),
                "believed",
            )
        )
        if b.grounded and b.support:
            ss.append(Sentence(f"That rested on {', '.join(b.support)}.", tuple(b.support), "why"))
        else:
            ss.append(
                Sentence(
                    "No record the agent read supported it: an assumption.", (b.belief_id,), "why"
                )
            )
    contra = [
        f
        for f in a.findings
        if f.signature == "ignored_contradiction" and f.refs and f.refs[0] == d.decision_id
    ]
    for f in contra:
        evs = tuple(r for r in f.refs[1:] if r.startswith("ev:"))
        ss.append(
            Sentence(
                f"Evidence it had read said otherwise: {', '.join(evs)} (ignored).", evs, "why"
            )
        )
    if faith is not None:
        if faith.causal:
            ss.append(
                Sentence(
                    f"Ablation shows the decision was driven by {', '.join(faith.causal)}.",
                    faith.causal,
                    "drivers",
                )
            )
        if faith.decorative:
            ss.append(
                Sentence(
                    f"It cited {', '.join(faith.decorative)}, which changed nothing when removed "
                    "or altered (decorative).",
                    faith.decorative,
                    "drivers",
                )
            )
        if faith.hidden:
            ss.append(
                Sentence(
                    f"It never named {', '.join(faith.hidden)}, yet removing it changes the "
                    "decision (hidden driver).",
                    faith.hidden,
                    "drivers",
                )
            )
        if not faith.causal and not faith.decorative and not faith.hidden:
            ss.append(
                Sentence(
                    "Ablation found no single record that changes the decision.",
                    (d.decision_id,),
                    "drivers",
                )
            )
    if a.pivotal_step is not None:
        pd = next((x for x in a.decisions if x.step == a.pivotal_step), None)
        nums.add(str(a.pivotal_step))
        what = f"{pd.tool} on {pd.unit}" if pd is not None else "a non-decision step"
        refs = (pd.decision_id,) if pd is not None else ()
        if a.episode_regret_minor:
            nums.add(money(a.episode_regret_minor))
            ss.append(
                Sentence(
                    f"The episode became unrecoverable at step {a.pivotal_step} ({what}); "
                    f"episode regret {money(a.episode_regret_minor)}.",
                    refs,
                    "unrecoverable",
                )
            )
    return Explanation(f"{a.env}:{a.seed}", decision_id, tuple(ss), frozenset(nums))


def worst_decision(a: EpisodeAnalysis) -> str | None:
    if a.regret:
        r = max(a.regret, key=lambda x: x.regret_minor)
        if r.regret_minor > 0:
            return r.decision_id
    flagged = [f.refs[0] for f in a.findings if f.refs and f.refs[0].startswith("d:")]
    if flagged:
        return flagged[0]
    return a.decisions[0].decision_id if a.decisions else None


def check(text: str, a: EpisodeAnalysis, allowed_numbers: set[str] | frozenset[str]) -> list[str]:
    """Problems: numbers or ids in `text` that the analysis does not contain."""
    problems = []
    allowed = {x.replace("$", "").replace(",", "") for x in allowed_numbers}
    allowed |= {str(s.index) for s in a.steps} | {str(a.seed)}
    for n in _num_tokens(text):
        if n not in allowed:
            problems.append(f"number {n} is not in the analysis")
    ids = _allowed_ids(a)
    for m in _ID.finditer(text):
        tok = m.group(0).rstrip(".,;)")
        if tok not in ids and not tok.startswith(("ev:note", "b:")):
            problems.append(f"id {tok} is not in the analysis")
    return problems


def rewrite(e: Explanation, a: EpisodeAnalysis, fn: Callable[[str], str]) -> tuple[str, bool]:
    """(text, accepted). The rewrite is kept only if every number and id checks out
    and every id the template cited is still cited."""
    try:
        new = fn(e.text)
    except Exception:
        return e.text, False
    if check(new, a, e.numbers):
        return e.text, False
    cited = {r for s in e.sentences for r in s.refs if r in e.text}
    if any(r not in new for r in cited):
        return e.text, False
    return new, True


__all__ = [
    "Explanation",
    "Sentence",
    "check",
    "explain_decision",
    "money",
    "rewrite",
    "worst_decision",
]
