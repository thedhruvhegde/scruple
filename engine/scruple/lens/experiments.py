"""Lens round 1 (docs/results/LENS_R1_PREREG.md): the pre-registered experiments.

`run_split(split, n, out)` plays every (environment, group) of the split with the
pre-registered seed allocation, analyses each episode (replay and ablation on), and
writes one compact summary per episode (`episodes.jsonl`) plus the full analyses
(`analyses.jsonl.gz`). `evaluate(out)` computes H1-H6 from those files. The test split
is meant to be run exactly once.
"""

from __future__ import annotations

import gzip
import json
import os
import re
from collections.abc import Sequence
from concurrent.futures import ProcessPoolExecutor
from pathlib import Path
from typing import Any

from scruple.lens.acts import split_clauses
from scruple.lens.schema import EpisodeAnalysis, Recording
from scruple.lens.validate import (
    DETECTOR,
    FAULTS_BY_ENV,
    analyse_plan,
    fault_events,
    plans_for,
    score_episode,
)

SPLITS = {
    "dev": (30000, "lens-r1-dev"),
    "test": (40000, "lens-r1-test"),
    # round 2 (docs/results/LENS_R2_PREREG.md): the three new environments
    "r2dev": (50000, "lens-r2-dev"),
    "r2test": (60000, "lens-r2-test"),
}
R2_ENVS = ("ach", "recon", "commerce")
ENVS = ("disputes", "payables", "aml")


def groups(env: str) -> tuple[str, ...]:
    return ("none", *FAULTS_BY_ENV[env])


def _ordering(rec: Recording) -> tuple[int, int]:
    """H4b: (checkable turns, correct turns) under text-before-calls."""
    tok = re.compile(r"\b[A-Za-z]{1,3}-[0-9A-Fa-f]{2,}(?:-\d+)?\b|\b\d{2,}\b")
    prior: set[str] = set()
    checkable = correct = 0
    turns: dict[int, list[Any]] = {}
    for e in rec.events:
        turns.setdefault(e.turn, []).append(e)
    for t in sorted(turns):
        evs = turns[t]
        texts = [c for e in evs if e.kind == "text" for c in split_clauses(e.text)]
        calls = [e for e in evs if e.kind == "call"]
        same_args = {m for e in calls for m in tok.findall(json.dumps(e.args or {}))}
        same_res = {m for e in calls for m in tok.findall(json.dumps(e.result or {}))}
        if texts and calls:
            named = [set(tok.findall(c)) for c in texts]
            if any(n & (same_args | same_res) for n in named):
                checkable += 1
                leaked = any(n & (same_res - prior - same_args) for n in named)
                correct += 0 if leaked else 1
        prior |= same_args | same_res | {m for c in texts for m in tok.findall(c)}
    return checkable, correct


def _summary(env: str, group: str, rec: Recording, a: EpisodeAnalysis) -> dict[str, Any]:
    from scruple.lens.patterns import act_tokens

    sc = score_episode(env, group, rec, a)
    marked = fault_events(rec)
    planted = [d.decision_id for d in a.decisions if d.event in marked]
    pivotal = next((d.decision_id for d in a.decisions if d.step == a.pivotal_step), None)
    chk, ok = _ordering(rec)
    return {
        "env": env,
        "group": group,
        "seed": rec.seed,
        "fired": sc.fired,
        "localised": sc.localised,
        "value": a.value_minor,
        "reference": a.reference_value_minor,
        "best": a.best_value_minor,
        "episode_regret": a.episode_regret_minor,
        "residual": a.residual_regret_minor,
        "regret": {r.decision_id: r.regret_minor for r in a.regret},
        "planted_decisions": planted,
        "pivotal_decision": pivotal,
        "pivotal_step": a.pivotal_step,
        "metrics": a.metrics,
        "tokens": act_tokens(a),
        "signatures": sorted({f.signature for f in a.findings}),
        "ordering": [chk, ok],
        "n_steps": len(a.steps),
        "n_ablations": len(a.ablations),
    }


def _work(args: tuple[str, str, int, int, str, str]) -> list[dict[str, Any]]:
    env, group, base, n, salt, out = args
    block = groups(env).index(group)
    rows = []
    gz = Path(out) / "analyses" / f"{env}.{group}.jsonl.gz"
    gz.parent.mkdir(parents=True, exist_ok=True)
    with gzip.open(gz, "wt") as fh:
        for p in plans_for(env, group, base, block, n, salt):
            try:
                rec, a = analyse_plan(p)
            except Exception as exc:  # recorded, never silently dropped
                rows.append({"env": env, "group": group, "seed": p.seed, "error": repr(exc)[:500]})
                continue
            rows.append(_summary(env, group, rec, a))
            fh.write(
                json.dumps(
                    {
                        "recording": rec.model_dump(mode="json"),
                        "analysis": a.model_dump(mode="json"),
                    }
                )
                + "\n"
            )
    return rows


def run_split(
    split: str, n: int, out: Path, workers: int | None = None, envs: Sequence[str] = ENVS
) -> Path:
    base, salt = SPLITS[split]
    out.mkdir(parents=True, exist_ok=True)
    jobs = [(env, g, base, n, salt, str(out)) for env in envs for g in groups(env)]
    rows: list[dict[str, Any]] = []
    with ProcessPoolExecutor(workers or max(1, (os.cpu_count() or 2) - 1)) as ex:
        for r in ex.map(_work, jobs):
            rows += r
    path = out / "episodes.jsonl"
    with path.open("w") as fh:
        for row in rows:
            fh.write(json.dumps(row, sort_keys=True) + "\n")
    return path


def load(out: Path) -> list[dict[str, Any]]:
    return [json.loads(x) for x in (out / "episodes.jsonl").read_text().splitlines() if x.strip()]


def load_analyses(out: Path, env: str, group: str) -> list[tuple[Recording, EpisodeAnalysis]]:
    gz = out / "analyses" / f"{env}.{group}.jsonl.gz"
    res = []
    with gzip.open(gz, "rt") as fh:
        for line in fh:
            d = json.loads(line)
            res.append(
                (
                    Recording.model_validate(d["recording"]),
                    EpisodeAnalysis.model_validate(d["analysis"]),
                )
            )
    return res


__all__ = ["DETECTOR", "ENVS", "R2_ENVS", "SPLITS", "groups", "load", "load_analyses", "run_split"]
