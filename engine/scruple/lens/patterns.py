"""Patterns across episodes (spec section 9): motifs, clusters, graph paths, drift.

**Act sequences.** Each episode becomes its act string, decision steps annotated
right (`+`) or wrong (`-`) against the truth, inferred acts made visible: `ASSUME`
before a decision whose relied-on beliefs had no supporting evidence, `IGNORE` for a
read whose evidence the decision then contradicted. Repeated tokens collapse.

**Motifs.** Contiguous subsequences of length 2-4 and gapped pairs `A..B` (B within 5
tokens after A), counted once per episode. Lift = (share of failed episodes with the
motif) / (share of other episodes with it), with +0.5 smoothing. Significance: a
one-sided permutation test on the failure label (bitmask counting, seeded), then
Benjamini-Hochberg over every motif of the run. **Money at risk** = total episode
regret of the failed episodes that carry the motif. A motif is promoted when it
recurs in at least `min_support` episodes, q <= `fdr` and money at risk > 0.

**Clusters.** Average-linkage agglomerative clustering on standardised metric
vectors, the cut chosen by silhouette (HDBSCAN is not a dependency here).

**Drift.** Version-to-version metric shifts as paired bootstrap intervals, and an
anytime-valid alarm per metric from `scruple.stats.sequential.sequential_test` on the
stream of per-episode differences, so a monitor can look after every episode.
"""

from __future__ import annotations

import math
import random
from collections import Counter
from collections.abc import Callable, Sequence
from typing import Any

from scruple.lens.schema import Act, EpisodeAnalysis, Pattern
from scruple.stats.sequential import sequential_test

GAP = 5


def act_tokens(a: EpisodeAnalysis) -> list[str]:
    dec = {d.step: d for d in a.decisions}
    assumed = {f.step for f in a.findings if f.signature == "ungrounded_decision"}
    out: list[str] = []
    for s in a.steps:
        tok = s.act.value
        if s.ignore:
            tok = "IGNORE"
        if s.index in assumed:
            out.append(Act.ASSUME.value)
        d = dec.get(s.index)
        if d is not None and d.correct is not None:
            tok += "+" if d.correct else "-"
        if not out or out[-1] != tok:
            out.append(tok)
    return out


def motifs_of(tokens: Sequence[str]) -> set[str]:
    out: set[str] = set()
    n = len(tokens)
    for k in (2, 3, 4):
        for i in range(n - k + 1):
            out.add(" ".join(tokens[i : i + k]))
    for i in range(n):
        for j in range(i + 2, min(n, i + 1 + GAP)):
            out.add(f"{tokens[i]} .. {tokens[j]}")
    return out


def bh(pvals: Sequence[float]) -> list[float]:
    """Benjamini-Hochberg adjusted q-values."""
    m = len(pvals)
    order = sorted(range(m), key=lambda i: pvals[i])
    q = [1.0] * m
    prev = 1.0
    for rank, i in reversed(list(enumerate(order, start=1))):
        prev = min(prev, pvals[i] * m / rank)
        q[i] = prev
    return q


def mine(
    analyses: Sequence[EpisodeAnalysis],
    failed: Callable[[EpisodeAnalysis], bool],
    *,
    min_support: int = 5,
    fdr: float = 0.05,
    permutations: int = 1000,
    seed: int = 0,
    keys: Sequence[str] | None = None,
) -> list[Pattern]:
    return mine_tokens(
        [act_tokens(a) for a in analyses],
        [failed(a) for a in analyses],
        [max(0, a.episode_regret_minor or 0) for a in analyses],
        list(keys) if keys is not None else [f"{a.env}:{a.seed}:{a.agent}" for a in analyses],
        min_support=min_support,
        fdr=fdr,
        permutations=permutations,
        seed=seed,
    )


def mine_tokens(
    token_lists: Sequence[Sequence[str]],
    labels: Sequence[bool],
    regret: Sequence[int],
    ids: Sequence[str],
    *,
    min_support: int = 5,
    fdr: float = 0.05,
    permutations: int = 1000,
    seed: int = 0,
) -> list[Pattern]:
    n = len(token_lists)
    masks: dict[str, int] = {}
    for i, toks in enumerate(token_lists):
        for m in motifs_of(toks):
            masks[m] = masks.get(m, 0) | (1 << i)
    cands = {m: mk for m, mk in masks.items() if mk.bit_count() >= min_support}
    if not cands or not any(labels) or all(labels):
        return []
    fail_mask = sum(1 << i for i, f in enumerate(labels) if f)
    n_f = sum(labels)
    n_s = n - n_f
    rng = random.Random(seed)
    perms: list[int] = []
    idx = list(range(n))
    for _ in range(permutations):
        rng.shuffle(idx)
        perms.append(sum(1 << idx[j] for j in range(n_f)))
    rows = []
    for m, mk in cands.items():
        k_f = (mk & fail_mask).bit_count()
        k_s = mk.bit_count() - k_f
        ge = sum((mk & p).bit_count() >= k_f for p in perms)
        p = (1 + ge) / (1 + permutations)
        lift = ((k_f + 0.5) / (n_f + 1)) / ((k_s + 0.5) / (n_s + 1))
        risk = sum(regret[i] for i in range(n) if (mk >> i) & 1 and labels[i])
        rows.append((m, mk, k_f, lift, p, risk))
    qs = bh([r[4] for r in rows])
    out = []
    for (m, mk, k_f, lift, p, risk), q in zip(rows, qs, strict=True):
        eps = tuple(ids[i] for i in range(n) if (mk >> i) & 1)
        out.append(
            Pattern(
                pattern_id="m:" + m.replace(" ", "_"),
                kind="motif",
                description=m,
                support=mk.bit_count(),
                support_failed=k_f,
                lift=round(lift, 3),
                p_value=round(p, 5),
                q_value=round(q, 5),
                money_at_risk_minor=risk,
                promoted=mk.bit_count() >= min_support and q <= fdr and risk > 0 and lift > 1,
                episodes=eps,
            )
        )
    out.sort(key=lambda p: (not p.promoted, -p.lift, -p.money_at_risk_minor, p.description))
    return out


# --- clusters ------------------------------------------------------------------------------
FEATURES = (
    "grounding_rate",
    "evidence_coverage",
    "ignored_contradiction_rate",
    "decision_regret_minor",
    "faithfulness",
    "hidden_driver_rate",
    "say_do",
    "escalation_appropriateness",
    "decision_accuracy",
)


def _vectors(analyses: Sequence[EpisodeAnalysis]) -> list[list[float]]:
    raw = [
        [math.nan if (v := a.metrics.get(f)) is None else float(v) for f in FEATURES]
        for a in analyses
    ]
    cols = list(zip(*raw, strict=True)) if raw else []
    out = [[0.0] * len(FEATURES) for _ in raw]
    for j, col in enumerate(cols):
        vals = [v for v in col if not math.isnan(v)]
        mu = sum(vals) / len(vals) if vals else 0.0
        sd = math.sqrt(sum((v - mu) ** 2 for v in vals) / len(vals)) if vals else 0.0
        for i, v in enumerate(col):
            out[i][j] = 0.0 if math.isnan(v) or sd == 0 else (v - mu) / sd
    return out


def _dist(x: Sequence[float], y: Sequence[float]) -> float:
    return math.sqrt(sum((a - b) ** 2 for a, b in zip(x, y, strict=True)))


def cluster(analyses: Sequence[EpisodeAnalysis], k_max: int = 6) -> dict[str, Any]:
    """Average-linkage agglomerative clustering; k by best silhouette in 2..k_max."""
    xs = _vectors(analyses)
    n = len(xs)
    if n < 4:
        return {"k": 1, "labels": [0] * n, "silhouette": None, "clusters": []}
    d = [[_dist(xs[i], xs[j]) for j in range(n)] for i in range(n)]
    groups: list[list[int]] = [[i] for i in range(n)]
    cuts: dict[int, list[list[int]]] = {}
    while len(groups) > 1:
        if len(groups) <= k_max:
            cuts[len(groups)] = [list(g) for g in groups]
        best = (math.inf, 0, 1)
        for a in range(len(groups)):
            for b in range(a + 1, len(groups)):
                s = sum(d[i][j] for i in groups[a] for j in groups[b]) / (
                    len(groups[a]) * len(groups[b])
                )
                if s < best[0]:
                    best = (s, a, b)
        _, a, b = best
        groups[a] = groups[a] + groups[b]
        del groups[b]
    best_k, best_s, best_labels = 1, -1.0, [0] * n
    for k, gs in cuts.items():
        if k < 2:
            continue
        lab = [0] * n
        for c, g in enumerate(gs):
            for i in g:
                lab[i] = c
        s = _silhouette(d, lab)
        if s > best_s:
            best_k, best_s, best_labels = k, s, lab
    clusters = []
    for c in range(best_k):
        mem = [analyses[i] for i in range(n) if best_labels[i] == c]
        sigs = Counter(f.signature for a in mem for f in a.findings)
        clusters.append(
            {
                "cluster": c,
                "size": len(mem),
                "mean_regret_minor": round(
                    sum(a.episode_regret_minor or 0 for a in mem) / max(1, len(mem)), 2
                ),
                "signatures": dict(sigs.most_common(4)),
            }
        )
    return {
        "k": best_k,
        "labels": best_labels,
        "silhouette": round(best_s, 4),
        "clusters": clusters,
    }


def _silhouette(d: list[list[float]], lab: list[int]) -> float:
    n = len(lab)
    total = 0.0
    for i in range(n):
        same = [d[i][j] for j in range(n) if lab[j] == lab[i] and j != i]
        if not same:
            continue
        a = sum(same) / len(same)
        b = min(
            sum(d[i][j] for j in range(n) if lab[j] == c)
            / max(1, sum(1 for j in range(n) if lab[j] == c))
            for c in set(lab)
            if c != lab[i]
        )
        total += (b - a) / max(a, b) if max(a, b) > 0 else 0.0
    return total / n


# --- graph paths ---------------------------------------------------------------------------
def graph_paths(analyses: Sequence[EpisodeAnalysis]) -> list[dict[str, Any]]:
    """The commonest canonical provenance paths into a wrong decision."""
    from scruple.lens.graph import canonical_paths

    c: Counter[str] = Counter()
    risk: Counter[str] = Counter()
    for a in analyses:
        paths = canonical_paths(a.decisions, a.beliefs, a.edges, a.evidence)
        reg = {r.decision_id: r.regret_minor for r in a.regret}
        for d in a.decisions:
            if d.correct is False:
                c[paths[d.decision_id]] += 1
                risk[paths[d.decision_id]] += reg.get(d.decision_id, 0)
    return [{"path": p, "count": k, "money_at_risk_minor": risk[p]} for p, k in c.most_common(10)]


# --- drift ------------------------------------------------------------------------------------
def drift(
    before: Sequence[EpisodeAnalysis], after: Sequence[EpisodeAnalysis], alpha: float = 0.05
) -> dict[str, dict[str, Any]]:
    """Paired by (env, seed). For each bounded metric (rates in [0, 1]), an
    anytime-valid test that the mean difference moved up or down (each side at
    alpha / 2), plus the act-profile shift."""
    from scruple.lens.metrics import act_profile, compare

    out: dict[str, dict[str, Any]] = {}
    bm = {(x.env, x.seed): x for x in before}
    pairs = [(bm[(y.env, y.seed)], y) for y in after if (y.env, y.seed) in bm]
    cmp = compare(before, after)
    for k, row in cmp.items():
        diffs = [
            float(q.metrics[k]) - float(p.metrics[k])  # type: ignore[arg-type]
            for p, q in pairs
            if p.metrics.get(k) is not None and q.metrics.get(k) is not None
        ]
        if not diffs or any(abs(x) > 1 for x in diffs):
            out[k] = {**row, "alarm": None}
            continue
        up = sequential_test(diffs, 0.0, "greater", alpha / 2)
        down = sequential_test(diffs, 0.0, "less", alpha / 2)
        out[k] = {**row, "alarm": "up" if up.rejected else "down" if down.rejected else None}
    pa = Counter[str]()
    pb = Counter[str]()
    for x in before:
        pa.update(act_profile(x))
    for y in after:
        pb.update(act_profile(y))
    ta, tb = sum(pa.values()) or 1, sum(pb.values()) or 1
    out["act_profile"] = {
        "shift": {
            k: round(pb[k] / tb - pa[k] / ta, 4)
            for k in sorted(set(pa) | set(pb))
            if abs(pb[k] / tb - pa[k] / ta) >= 0.01
        }
    }
    return out


__all__ = [
    "act_tokens",
    "bh",
    "cluster",
    "drift",
    "graph_paths",
    "mine",
    "mine_tokens",
    "motifs_of",
]
