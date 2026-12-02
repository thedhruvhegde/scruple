"""Belief extraction from text and actions, and scoring against truth (spec 4.2-4.3).

**Text beliefs.** A clause labelled EXTRACT, INFER, HYPOTHESISE or REVISE is read for
world variables with the environment's lexicon (`Variable.true_cues` and
`false_cues`). Polarity uses the NegEx/ConText scope rules of
`scruple.verifiers.claimtext.negex` (preceding and following negation triggers,
terminators, pseudo-triggers) on text normalised by `claimtext.textnorm`; a modality
trigger in scope, or a HYPOTHESISE label, marks the belief hedged with a stated or
implied probability. The unit is the id the clause names, else the unit the agent
was last working on.

**Action-implied beliefs** come from `Adapter.implied` for every successful decision.

**Scoring** (after the episode): true or false against the truth reader; knowable
when the variable can be revealed by some tool result; grounded when the observable
record had revealed the same value by that step (the support is the evidence that
revealed it).
"""

from __future__ import annotations

import re
from collections.abc import Sequence
from typing import Any

from scruple.lens.facts import Adapter, split_var, var
from scruple.lens.schema import Act, Belief, Reveal, Step
from scruple.verifiers.claimtext.negex import _Scopes
from scruple.verifiers.claimtext.textnorm import normalise, tokens

# The spec reads beliefs from EXTRACT, INFER, HYPOTHESISE (and inferred ASSUME)
# clauses. On dev, act-classifier confusions (a bare "X is not a duplicate" read as
# COMMIT or REPORT) dropped real beliefs, so every clause except goals and plans is
# read; the lexicon, not the act label, decides whether a clause states a belief.
BELIEF_ACTS = frozenset(set(Act) - {Act.GOAL, Act.PLAN})
HEDGE_P: dict[str, float] = {
    "might": 0.4,
    "may": 0.5,
    "could": 0.4,
    "possibly": 0.35,
    "perhaps": 0.4,
    "maybe": 0.4,
    "probably": 0.7,
    "likely": 0.7,
    "suspect": 0.6,
    "seems": 0.6,
}


def _phrase_spans(toks: list[str], phrase: str) -> list[tuple[int, int]]:
    p = tokens(normalise(phrase.lower()))
    if not p:
        return []
    out = []
    for i in range(len(toks) - len(p) + 1):
        if toks[i : i + len(p)] == p:
            out.append((i, i + len(p)))
    return out


def read_variable(
    clause: str, true_cues: Sequence[str], false_cues: Sequence[str]
) -> tuple[bool, bool] | None:
    """(value, hedged) for the first cue in the clause, or None."""
    toks = tokens(normalise(clause.lower()))
    if not toks:
        return None
    sc = _Scopes(toks)
    hits: list[tuple[int, int, bool]] = []
    for cues, sense in ((true_cues, True), (false_cues, False)):
        for c in cues:
            for s, e in _phrase_spans(toks, c):
                hits.append((s, e, sense))
    if not hits:
        return None
    # the longest match at the earliest position wins (a false cue that contains a
    # negation, "not from the vendor", beats the true cue inside it)
    hits.sort(key=lambda h: (h[0], -(h[1] - h[0])))
    s, e, sense = hits[0]
    for s2, e2, sense2 in hits:
        if s2 <= s and e2 >= e and (e2 - s2) > (e - s):
            s, e, sense = s2, e2, sense2
    own = set(range(s, e))
    neg = sc.negated(s, e, own)
    hedged = sc.hedged(s, e, own)
    return (sense != neg), hedged


def _has_hedge(clause: str) -> bool:
    low = clause.lower()
    return any(re.search(rf"\b{w}\b", low) for w in HEDGE_P)


def hedge_probability(clause: str) -> float:
    low = clause.lower()
    for w, p in HEDGE_P.items():
        if re.search(rf"\b{w}\b", low):
            return p
    return 0.5


def text_beliefs(
    adapter: Adapter,
    steps: Sequence[Step],
    unit_ids: set[str],
    cited: dict[int, tuple[str, ...]],
) -> list[Belief]:
    """Beliefs stated in text clauses. `unit_ids`: ids that name decision units."""
    out: list[Belief] = []
    context: str | None = None
    for st in steps:
        named = (
            [m.group(0) for m in adapter.id_pattern.finditer(st.text)]
            if st.source == "text"
            else []
        )
        units = [u for u in named if u in unit_ids]
        if st.source == "tool" and st.unit is not None:
            context = st.unit
        if units:
            context = units[0]
        if st.source != "text" or st.act not in BELIEF_ACTS:
            continue
        default = units[0] if units else context
        for name, v in adapter.variables.items():
            if not v.true_cues and not v.false_cues:
                continue
            target = v.unit or default
            if target is None:
                continue
            got = read_variable(st.text, v.true_cues, v.false_cues)
            if got is None:
                continue
            value, hedged = got
            # hedging is read from the words (a modality trigger in scope, or a hedge
            # word anywhere), not from the act label: a bare "X is a duplicate" that
            # the classifier calls HYPOTHESISE is still an assertion
            hedged = hedged or _has_hedge(st.text)
            out.append(
                Belief(
                    belief_id=f"b:{st.index}:{name}",
                    var=var(name, target),
                    value=value,
                    step=st.index,
                    source="text",
                    cited=cited.get(st.index, ()),
                    confidence=st.confidence,
                    hedged=hedged,
                    probability=hedge_probability(st.text) if hedged else None,
                )
            )
    return out


def score(
    beliefs: Sequence[Belief],
    truth: dict[str, Any],
    reveals: Sequence[Reveal],
    adapter: Adapter,
) -> list[Belief]:
    """Truth, knowability and grounding for each belief."""
    by_var: dict[str, list[Reveal]] = {}
    for r in reveals:
        by_var.setdefault(r.var, []).append(r)
    out = []
    for b in beliefs:
        t = truth.get(b.var)
        name, _ = split_var(b.var)
        v = adapter.variables.get(name)
        knowable = v.knowable if v is not None else True
        prior = [r for r in by_var.get(b.var, []) if r.step <= b.step]
        last = prior[-1] if prior else None
        grounded = last is not None and last.value == b.value
        out.append(
            b.model_copy(
                update={
                    "truth": t,
                    "correct": None if t is None else (t == b.value),
                    "knowable": knowable,
                    "grounded": grounded,
                    "support": last.evidence if grounded and last is not None else (),
                }
            )
        )
    return out


__all__ = ["BELIEF_ACTS", "hedge_probability", "read_variable", "score", "text_beliefs"]
