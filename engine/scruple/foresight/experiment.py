"""Does a model trained on simulated payments catch a kind of mistake it has never seen?

For each of the ten kinds of mistake: remove every training payment that has it, train,
set the alarm level so that 5% of correct validation payments are flagged, then test on
payments whose only mistake is that kind. Fixed rules get the same deal: a rule for each
of the other nine kinds.

The comparison that matters is `one_rule`: no training, no list of kinds, just "flag anything
that disagrees with the user, the verified record or the bank" (`check.before`).

    python -m scruple.foresight.experiment --out results.json
"""

from __future__ import annotations

import argparse
import json
from collections.abc import Callable, Sequence
from concurrent.futures import ProcessPoolExecutor
from pathlib import Path
from typing import Any

import numpy as np

from scruple.foresight.check import disagreements
from scruple.foresight.model import EvidenceNet, Inputs
from scruple.foresight.snapshots import MISTAKES, Snapshot, draw

VERSION = "foresight-1"
FALSE_ALARM = 0.05
SEEDS = (0, 1, 2, 3, 4)
# the evidence a person would write a rule on, for each kind of mistake
RULES: dict[str, tuple[str, str]] = {
    "item": ("item", "user"),
    "quantity": ("quantity", "user"),
    "plan": ("plan", "user"),
    "extra": ("extra", "user"),
    "limit": ("total", "user"),
    "method": ("method", "user"),
    "account": ("account", "verified record"),
    "approval": ("approval", "user"),
    "paid_again": ("charges today", "bank record"),
    "ordered_before": ("earlier order", "user"),
}
FIXED = {
    "rules": "Nine fixed rules, one per known kind",
    "one_rule": "One rule: agree with whoever may say it",
}
LIMITS = (
    "Everything is simulated, and the simulator and the evidence format have one author.",
    "The model reads comparisons, not raw text. Turning an instruction into fields is assumed "
    "to be done correctly.",
    "A mistake that no recorded fact points to cannot be caught by this model.",
    "Leaving a kind out of training is not the same as a mistake nobody has thought of.",
)


Scorer = Callable[[Sequence[Snapshot]], Any]


def rules_flag(rows: Sequence[Snapshot], known: Sequence[str]) -> list[bool]:
    keys = {RULES[k] for k in known}
    return [any(e.value > 0 and (e.about, e.source) in keys for e in r.evidence) for r in rows]


def _one_rule(rows: Sequence[Snapshot]) -> list[int]:
    return [sum(bool(disagreements(r.evidence)) for r in rows), len(rows)]


def _net(inputs: Inputs) -> Callable[..., Scorer]:
    return lambda train, seed: EvidenceNet(inputs, seed=seed).fit(train).score


MODELS: dict[str, tuple[str, Callable[..., Scorer], int]] = {
    "source": ("Our model: who said it", _net("source"), len(SEEDS)),
    "subject": ("Same model, told what each fact is about", _net("subject"), len(SEEDS)),
    "blind": ("Same model, not told who said it", _net("blind"), len(SEEDS)),
}


def _one(job: tuple[str, str, int, int, int]) -> dict[str, Any]:
    left_out, name, seed, n_train, n_test = job
    known = [m for m in MISTAKES if m != left_out]
    train = [r for r in _draw(n_train, 1) if left_out not in r.mistakes]
    score = MODELS[name][1](train, seed)
    calm = [r for r in _draw(n_test, 2) if not r.wrong]
    level = float(np.quantile(score(calm), 1 - FALSE_ALARM))
    test = _draw(n_test, 3)
    clean = [r for r in test if not r.wrong]
    new = [r for r in test if r.mistakes == (left_out,)]
    old = [r for r in test if len(r.mistakes) == 1 and r.mistakes[0] in known]

    def hit(rows: Sequence[Snapshot]) -> int:
        return int((score(rows) > level).sum()) if rows else 0

    return {
        "left_out": left_out, "model": name, "seed": seed,
        "new": [hit(new), len(new)], "old": [hit(old), len(old)],
        "false_alarms": [hit(clean), len(clean)],
    }  # fmt: skip


_CACHE: dict[tuple[int, int], list[Snapshot]] = {}


def _draw(n: int, seed: int) -> list[Snapshot]:
    if (n, seed) not in _CACHE:
        _CACHE[n, seed] = draw(n, seed)
    return _CACHE[n, seed]


def run(n_train: int = 12_000, n_test: int = 12_000, jobs: int = 4) -> dict[str, Any]:
    for s, n in ((1, n_train), (2, n_test), (3, n_test)):
        _draw(n, s)  # before the workers start, so they share it
    todo = [
        (m, name, seed, n_train, n_test)
        for m in MISTAKES
        for name, (_, _, k) in MODELS.items()
        for seed in SEEDS[:k]
    ]
    with ProcessPoolExecutor(jobs) as pool:
        rows = list(pool.map(_one, todo))
    test = _draw(n_test, 3)
    clean = [r for r in test if not r.wrong]
    for m in MISTAKES:
        known = [k for k in MISTAKES if k != m]
        new = [r for r in test if r.mistakes == (m,)]
        old = [r for r in test if len(r.mistakes) == 1 and r.mistakes[0] in known]
        rows.append({
            "left_out": m, "model": "rules", "seed": 0,
            "new": [sum(rules_flag(new, known)), len(new)],
            "old": [sum(rules_flag(old, known)), len(old)],
            "false_alarms": [sum(rules_flag(clean, known)), len(clean)],
        })  # fmt: skip
        rows.append({"left_out": m, "model": "one_rule", "seed": 0, "new": _one_rule(new),
                     "old": _one_rule(old), "false_alarms": _one_rule(clean)})  # fmt: skip
    return {
        "version": VERSION,
        "n_train": n_train,
        "n_test": n_test,
        "false_alarm_target": FALSE_ALARM,
        "summary": summarise(rows),
        "limits": list(LIMITS),
        "rows": rows,
    }


def summarise(rows: Sequence[dict[str, Any]]) -> dict[str, Any]:
    """Averages over the ten left-out kinds, each counted once, whatever its sample size."""
    out: dict[str, Any] = {}
    for name in ("rules", "one_rule", *MODELS):
        mine = [r for r in rows if r["model"] == name]
        by = {
            m: float(np.mean([r["new"][0] / max(1, r["new"][1])
                              for r in mine if r["left_out"] == m]))
            for m in MISTAKES
        }  # fmt: skip

        def mean(key: str, rs: Sequence[dict[str, Any]] = tuple(mine)) -> float:
            return float(np.mean([r[key][0] / max(1, r[key][1]) for r in rs]))

        runs = sorted({r["seed"] for r in mine})
        per_run = [mean("new", [r for r in mine if r["seed"] == s]) for s in runs]
        out[name] = {
            "title": FIXED.get(name) or MODELS[name][0],
            "new_kind_caught": round(float(np.mean(list(by.values()))), 4),
            "range_over_training_runs": [round(min(per_run), 4), round(max(per_run), 4)],
            "known_kinds_caught": round(mean("old"), 4),
            "false_alarms": round(mean("false_alarms"), 4),
            "by_kind": {k: round(v, 4) for k, v in by.items()},
        }
    return out


def table(doc: dict[str, Any]) -> str:
    out = [f"{'':<46}{'new kind':>10}{'known':>8}{'false alarm':>13}"]
    for s in doc["summary"].values():
        out.append(
            f"{s['title']:<46}{s['new_kind_caught']:>10.1%}{s['known_kinds_caught']:>8.1%}"
            f"{s['false_alarms']:>13.1%}"
        )
    out += ["", f"{'New kind caught, by kind left out':<34}" + "".join(
        f"{n:>9}" for n in doc["summary"])]  # fmt: skip
    for m, title in MISTAKES.items():
        out.append(f"{title[:33]:<34}" + "".join(
            f"{s['by_kind'][m]:>9.0%}" for s in doc["summary"].values()))  # fmt: skip
    return "\n".join(out)


def main() -> None:
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--out")
    p.add_argument("--train", type=int, default=12_000)
    p.add_argument("--test", type=int, default=12_000)
    p.add_argument("--jobs", type=int, default=4)
    a = p.parse_args()
    doc = run(a.train, a.test, a.jobs)
    print(table(doc))
    if a.out:
        Path(a.out).write_text(json.dumps(doc, indent=1) + "\n")


if __name__ == "__main__":
    main()


__all__ = ["LIMITS", "MODELS", "RULES", "rules_flag", "run", "summarise", "table"]
