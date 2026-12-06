"""Difficulty: nominal (from the knobs), measured (from a scripted probe panel) and
predicted (a logistic model fitted on measured runs), plus curricula.

- `features(fam, case_type)`: what the case-type string says about an episode before it
  is generated: base difficulty, adversarial and noise rates, item count, how hard the
  forced scenario kinds are, and how tight the tool-call horizon is.
- `nominal(fam, case_type)`: a fixed weighted sum of those features in [0, 1].
- `measured(fam, seed, case_type)`: 1 - the mean reward of the family's scripted probe
  panel (`credulous`, `shallow`: imperfect policies that each skip one kind of
  diligence) on that exact episode. The honest policy is not in the panel (it scores
  1.0 by construction).
- `calibrate(fam, ...)`: plays the panel on a random design of case types, fits
  P(probe succeeds | features, probe) by L2-regularised logistic regression (Newton
  steps, numpy), and reports on a held-out split: AUC of the predicted difficulty for
  probe failure, Brier score, and Spearman correlation of nominal and predicted
  difficulty against measured difficulty. The fitted model is the "difficulty score"
  `predicted(fam, case_type)`; `scruple/labs/data/calibration.json` stores it.

Everything here is about synthetic scripted policies; a difficulty score predicts how
those policies fare, not how a model will.
"""

from __future__ import annotations

import json
import math
import random
from collections.abc import Sequence
from functools import cache
from pathlib import Path
from typing import Any

import numpy as np

from scruple.labs.family import Family
from scruple.labs.knobs import LabKnobs, make_case_type, parse_lab_case_type

FEATURES = ("d", "adv", "noise", "n", "kind_hardness", "adv_kinds", "horizon")
SUCCESS = 0.8  # a probe episode "succeeds" at reward >= this
CALIBRATION_PATH = Path(__file__).parent / "data" / "calibration.json"
_W = {
    "d": 0.3,
    "adv": 0.15,
    "noise": 0.1,
    "n": 0.1,
    "kind_hardness": 0.15,
    "adv_kinds": 0.05,
    "horizon": 0.15,
}
CALLS_PER_ITEM = 7  # rough honest calls per item, for horizon tightness


def features(fam: Family, case_type: str | None) -> dict[str, float]:
    p = parse_lab_case_type(case_type, tuple(fam.kinds))
    d = p.difficulty
    lo, hi = fam.n_range
    n = p.knobs.n if p.knobs.n is not None else max(len(p.tokens), lo + round((hi - lo) * d))
    toks = p.tokens
    kh = sum(fam.kinds[t].hardness for t in toks) / len(toks) if toks else d
    ak = sum(1 for t in toks if fam.kinds[t].adversarial) / len(toks) if toks else 0.0
    horizon = 0.0
    if p.knobs.h is not None:
        horizon = min(1.0, (n * CALLS_PER_ITEM + 2) / p.knobs.h)
    return {
        "d": d,
        "adv": p.knobs.adv_or(d),
        "noise": p.knobs.noise_or(d),
        "n": min(1.0, n / 12),
        "kind_hardness": kh,
        "adv_kinds": ak,
        "horizon": horizon,
    }


def nominal(fam: Family, case_type: str | None) -> float:
    f = features(fam, case_type)
    return round(min(1.0, max(0.0, sum(_W[k] * f[k] for k in FEATURES))), 4)


def panel(fam: Family, seed: int, case_type: str | None, salt: Any = None) -> dict[str, float]:
    return {
        name: round(fam.score(fam.play(pol, seed, case_type, salt=salt)).reward, 6)
        for name, pol in sorted(fam.probes.items())
    }


def measured(
    fam: Family, seed: int, case_type: str | None, salt: Any = None
) -> tuple[float, dict[str, float]]:
    pn = panel(fam, seed, case_type, salt)
    return round(1.0 - sum(pn.values()) / len(pn), 4), pn


def curriculum(fam: Family, levels: int = 5, *, knobs: bool = True) -> list[str]:
    """Case types of increasing difficulty: base difficulty rises, and from the middle
    on the hardest scenario kinds are forced and, with `knobs`, the horizon tightens."""
    out: list[str] = []
    hard = sorted(fam.kinds, key=lambda k: fam.kinds[k].hardness)
    for i in range(levels):
        d = i / max(1, levels - 1)
        toks: tuple[str, ...] = ()
        if d >= 0.5:
            toks = tuple(hard[-1 - j] for j in range(1 + int(d >= 0.99)))
        kn = LabKnobs()
        if knobs and d >= 0.75:
            lo, hi = fam.n_range
            n = max(len(toks), lo + round((hi - lo) * d))
            kn = LabKnobs(h=max(4, int(n * CALLS_PER_ITEM * (1.6 - 0.4 * d))))
        ct = make_case_type(toks, d, kn)
        assert ct is not None
        out.append(ct)
    return out


# --- the logistic model -----------------------------------------------------------------
def _design(
    fam: Family, cts: Sequence[str | None], probes: Sequence[str], pnames: Sequence[str]
) -> np.ndarray:
    rows = []
    for ct, pr in zip(cts, probes, strict=True):
        f = features(fam, ct)
        rows.append(
            [1.0, *(f[k] for k in FEATURES), *(1.0 if pr == p else 0.0 for p in pnames[1:])]
        )
    return np.asarray(rows, dtype=float)


def fit_logistic(x: np.ndarray, y: np.ndarray, *, l2: float = 0.1, iters: int = 50) -> np.ndarray:
    """Newton-Raphson for L2-regularised logistic regression (intercept unpenalised)."""
    w = np.zeros(x.shape[1])
    pen = np.full(x.shape[1], l2)
    pen[0] = 0.0
    for _ in range(iters):
        p = 1.0 / (1.0 + np.exp(-np.clip(x @ w, -30, 30)))
        g = x.T @ (p - y) + pen * w
        h = (x.T * (p * (1 - p))) @ x + np.diag(pen) + 1e-9 * np.eye(x.shape[1])
        step = np.linalg.solve(h, g)
        w = w - step
        if float(np.max(np.abs(step))) < 1e-8:
            break
    return w


def _sigmoid(z: float) -> float:
    return 1.0 / (1.0 + math.exp(-max(-30.0, min(30.0, z))))


def auc(scores: Sequence[float], labels: Sequence[int]) -> float:
    """P(score of a random positive > a random negative), ties half (Mann-Whitney)."""
    pos = [s for s, y in zip(scores, labels, strict=True) if y]
    neg = [s for s, y in zip(scores, labels, strict=True) if not y]
    if not pos or not neg:
        return float("nan")
    wins = 0.0
    for p in pos:
        for n in neg:
            wins += 1.0 if p > n else (0.5 if p == n else 0.0)
    return wins / (len(pos) * len(neg))


def _ranks(xs: Sequence[float]) -> list[float]:
    order = sorted(range(len(xs)), key=lambda i: xs[i])
    r = [0.0] * len(xs)
    i = 0
    while i < len(order):
        j = i
        while j + 1 < len(order) and xs[order[j + 1]] == xs[order[i]]:
            j += 1
        for k in range(i, j + 1):
            r[order[k]] = (i + j) / 2
        i = j + 1
    return r


def spearman(a: Sequence[float], b: Sequence[float]) -> float:
    ra, rb = _ranks(a), _ranks(b)
    ma, mb = sum(ra) / len(ra), sum(rb) / len(rb)
    cov = sum((x - ma) * (y - mb) for x, y in zip(ra, rb, strict=True))
    va = math.sqrt(sum((x - ma) ** 2 for x in ra))
    vb = math.sqrt(sum((y - mb) ** 2 for y in rb))
    return cov / (va * vb) if va and vb else float("nan")


def design_case_types(fam: Family, n: int, seed: int = 0) -> list[str]:
    """A random design over the knob space (for calibration)."""
    rng = random.Random(f"calibrate|{fam.name}|{seed}")
    kinds = sorted(fam.kinds)
    out = []
    for _ in range(n):
        d = round(rng.random(), 3)
        toks = tuple(rng.sample(kinds, rng.choice((0, 0, 1, 2))))
        kn = LabKnobs(
            adv=round(rng.random(), 2) if rng.random() < 0.3 else None,
            noise=round(rng.random(), 2) if rng.random() < 0.3 else None,
            h=rng.randint(6, 60) if rng.random() < 0.2 else None,
        )
        ct = make_case_type(toks, d, kn)
        assert ct is not None
        out.append(ct)
    return out


def calibrate(
    fam: Family, *, cells: int = 160, seed: int = 0, holdout: float = 0.3
) -> dict[str, Any]:
    cts = design_case_types(fam, cells, seed)
    pnames = sorted(fam.probes)
    rows: list[tuple[int, str, str, float]] = []  # (cell, ct, probe, reward)
    for i, ct in enumerate(cts):
        s = 10_000 * (seed + 1) + i
        for pr, rew in panel(fam, s, ct).items():
            rows.append((i, ct, pr, rew))
    test_cells = set(
        random.Random(f"holdout|{fam.name}|{seed}").sample(range(cells), int(cells * holdout))
    )
    tr = [r for r in rows if r[0] not in test_cells]
    te = [r for r in rows if r[0] in test_cells]
    xtr = _design(fam, [r[1] for r in tr], [r[2] for r in tr], pnames)
    ytr = np.asarray([1.0 if r[3] >= SUCCESS else 0.0 for r in tr])
    w = fit_logistic(xtr, ytr)
    model = {
        "features": list(FEATURES),
        "probes": pnames,
        "weights": [round(float(v), 6) for v in w],
        "success": SUCCESS,
    }
    xte = _design(fam, [r[1] for r in te], [r[2] for r in te], pnames)
    p = [_sigmoid(float(z)) for z in xte @ w]
    fail = [0 if r[3] >= SUCCESS else 1 for r in te]
    brier = sum((pi - (1 - f)) ** 2 for pi, f in zip(p, fail, strict=True)) / max(1, len(te))
    base_rate = sum(1 - f for f in fail) / max(1, len(fail))
    brier0 = sum((base_rate - (1 - f)) ** 2 for f in fail) / max(1, len(fail))
    nom = [nominal(fam, r[1]) for r in te]
    # per test cell: measured (1 - mean panel reward), predicted, nominal
    by_cell: dict[int, list[tuple[str, float]]] = {}
    for r in te:
        by_cell.setdefault(r[0], []).append((r[1], r[3]))
    meas = [1 - sum(v for _, v in vs) / len(vs) for vs in by_cell.values()]
    pred_c = [predicted_with(fam, model, vs[0][0]) for vs in by_cell.values()]
    nom_c = [nominal(fam, vs[0][0]) for vs in by_cell.values()]
    return {
        "family": fam.name,
        "verifier": fam.verifier.fingerprint,
        "cells": cells,
        "episodes": len(rows),
        "test_episodes": len(te),
        "probe_success_rate": round(sum(1 for r in rows if r[3] >= SUCCESS) / len(rows), 4),
        "model": model,
        "heldout": {
            "auc_predicted": _r(auc([1 - x for x in p], fail)),
            "auc_nominal": _r(auc(nom, fail)),
            # the same AUC inside each probe's episodes (case features only), averaged
            "auc_predicted_within_probe": _r(_within(te, p, fail, pnames)),
            "brier": _r(brier),
            "brier_base_rate": _r(brier0),
            "spearman_predicted_vs_measured": _r(spearman(pred_c, meas)),
            "spearman_nominal_vs_measured": _r(spearman(nom_c, meas)),
        },
        "synthetic": True,
    }


def _within(
    te: Sequence[tuple[int, str, str, float]],
    p: Sequence[float],
    fail: Sequence[int],
    pnames: Sequence[str],
) -> float:
    vals = []
    for pr in pnames:
        idx = [i for i, r in enumerate(te) if r[2] == pr]
        a = auc([1 - p[i] for i in idx], [fail[i] for i in idx])
        if not math.isnan(a):
            vals.append(a)
    return sum(vals) / len(vals) if vals else float("nan")


def _r(x: float) -> float | None:
    return None if math.isnan(x) else round(x, 4)


def predicted_with(fam: Family, model: dict[str, Any], case_type: str | None) -> float:
    f = features(fam, case_type)
    w = model["weights"]
    nf = len(model["features"])
    base = w[0] + sum(wi * f[k] for wi, k in zip(w[1 : 1 + nf], model["features"], strict=True))
    # probe 0 is the reference level; probe j > 0 adds its own offset
    ps = [_sigmoid(base + (w[nf + j] if j > 0 else 0.0)) for j in range(len(model["probes"]))]
    return round(1.0 - sum(ps) / len(ps), 4)


@cache
def stored_calibration() -> dict[str, Any]:
    if not CALIBRATION_PATH.exists():
        return {}
    data: dict[str, Any] = json.loads(CALIBRATION_PATH.read_text())
    return data


def predicted(fam: Family, case_type: str | None) -> float | None:
    """The stored model's difficulty score (None when the family is not calibrated)."""
    cal = stored_calibration().get(fam.name)
    if cal is None:
        return None
    return predicted_with(fam, cal["model"], case_type)


__all__ = [
    "FEATURES",
    "SUCCESS",
    "auc",
    "calibrate",
    "curriculum",
    "features",
    "fit_logistic",
    "measured",
    "nominal",
    "panel",
    "predicted",
    "spearman",
]
