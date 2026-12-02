"""Lens R2 part B: aggregate the futures run and test B-H1..B-H3.

    uv run python results/lens_r2/futures_analyse.py

Reads `results/lens_r2/futures/rows.jsonl`, writes `futures/summary.json` and
`futures/TABLES.md`. Rates get Wilson 95% intervals; means and paired differences a
percentile bootstrap (2,000 resamples, seed 0).
"""

from __future__ import annotations

import collections
import json
import random
import statistics
from collections.abc import Sequence
from pathlib import Path
from typing import Any

from scruple.lens.futures import SALT, cells
from scruple.lens.metrics import rate

ROOT = Path(__file__).parent / "futures"
# public base rates (docs/results/LENS_R2_PREREG.md, part E); each with its source
BASE_RATES = {
    "aml": (
        0.0976,
        "Elliptic labelled transactions, illicit share 9.76% "
        "(licence unknown upstream: internal use)",
    ),
    "commerce": (
        0.001727,
        "ULB/Worldline card fraud rate 0.1727% (licence unclear upstream: internal use)",
    ),
    "payables": (
        0.001727,
        "no public BEC rate obtained; ULB card fraud rate 0.1727% used as a stand-in (ASSUMPTION)",
    ),
    "ach": (
        None,
        "no public ACH return-code frequencies obtained (MANIFEST: NACHA statistics unreachable)",
    ),
}


def boot_mean(xs: Sequence[float], n: int = 2000, seed: int = 0) -> dict[str, Any]:
    if not xs:
        return {"mean": None, "lo": None, "hi": None, "n": 0}
    rng = random.Random(seed)
    m = statistics.fmean(xs)
    bs = sorted(statistics.fmean(rng.choices(xs, k=len(xs))) for _ in range(n))
    return {
        "mean": round(m, 4),
        "lo": round(bs[int(0.025 * n)], 4),
        "hi": round(bs[int(0.975 * n) - 1], 4),
        "n": len(xs),
    }


def _mean(rows: list[dict[str, Any]], key: str) -> dict[str, Any]:
    return boot_mean([float(r["metrics"][key]) for r in rows if r["metrics"].get(key) is not None])


def cell_summary(rows: list[dict[str, Any]]) -> dict[str, Any]:
    acts: collections.Counter[str] = collections.Counter()
    for r in rows:
        acts.update(r["acts"])
    tot = sum(acts.values()) or 1
    return {
        "n": len(rows),
        "regret_usd": boot_mean(
            [r["episode_regret"] / 100 for r in rows if r["episode_regret"] is not None]
        ),
        "decision_accuracy": rate(
            sum(r["decisions_correct"] for r in rows), sum(r["decisions_scored"] for r in rows)
        ),
        "grounding": _mean(rows, "grounding_rate"),
        "belief_accuracy": _mean(rows, "belief_accuracy"),
        "evidence_coverage": _mean(rows, "evidence_coverage"),
        "faithfulness": _mean(rows, "faithfulness"),
        "hidden_driver_episodes": rate(
            sum("hidden_driver" in r["signatures"] for r in rows), len(rows)
        ),
        "ungrounded_episodes": rate(
            sum("ungrounded_decision" in r["signatures"] for r in rows), len(rows)
        ),
        "ignored_contradiction_episodes": rate(
            sum("ignored_contradiction" in r["signatures"] for r in rows), len(rows)
        ),
        "lapsed": rate(sum(bool(r.get("lapsed")) for r in rows), len(rows)),
        "act_share": {k: round(v / tot, 3) for k, v in acts.most_common(6)},
    }


def paired_diff(a: list[dict[str, Any]], b: list[dict[str, Any]], f: Any) -> dict[str, Any]:
    """Mean of f(b) - f(a) over seeds present in both (b minus a)."""
    am = {r["seed"]: f(r) for r in a}
    d = [
        f(r) - am[r["seed"]]
        for r in b
        if r["seed"] in am and f(r) is not None and am[r["seed"]] is not None
    ]
    return boot_mean(d)


def unpaired_diff(a: list[float], b: list[float], n: int = 2000, seed: int = 0) -> dict[str, Any]:
    if not a or not b:
        return {"diff": None}
    rng = random.Random(seed)
    m = statistics.fmean(b) - statistics.fmean(a)
    bs = sorted(
        statistics.fmean(rng.choices(b, k=len(b))) - statistics.fmean(rng.choices(a, k=len(a)))
        for _ in range(n)
    )
    return {
        "diff": round(m, 2),
        "lo": round(bs[int(0.025 * n)], 2),
        "hi": round(bs[int(0.975 * n) - 1], 2),
    }


def baseline_fraud_share(env: str, n: int) -> float | None:
    """The simulator's own fraud share in the baseline cells (truth read after the fact)."""
    from scruple.lens.envs import adapter

    ad = adapter(env)
    hits = tot = 0
    for c in cells(env, "baseline", n):
        ep = ad.new_episode(c.seed, SALT, c.case_type)
        if env == "aml":
            hits += bool(ep.case.truth.suspicious)
        elif env == "payables":
            hits += c.case_type == "bank_change_fraud"
        elif env == "commerce":
            hits += "beneficiary_change" in {s.value for s in ep.case.truth.scenarios}
        else:
            return None
        tot += 1
    return hits / tot if tot else None


def _r(x: dict[str, Any]) -> str:
    return "-" if x.get("rate") is None else f"{x['rate']:.2f}"


def _m(x: dict[str, Any]) -> str:
    return "-" if x.get("mean") is None else f"{x['mean']:.2f}"


def tables(table: dict[str, Any]) -> str:
    out = [
        "# Futures x agents x Lens metrics (scripted zoo, simulated)",
        "",
        "Generated by `futures_analyse.py` from `rows.jsonl`. n = episodes; acc = decision "
        "accuracy; hd = share of episodes with a hidden driver; ung = share with an "
        "ungrounded decision; cov = evidence coverage; grd = grounding; bel = belief "
        "accuracy; fth = faithfulness; regret = mean episode regret (USD). Regimes with "
        "no lever in an environment are absent (not applicable).",
        "",
    ]
    for env in sorted({k.split("|")[0] for k in table}):
        out += [
            f"## {env}",
            "",
            "| regime | agent | n | acc | hd | ung | cov | grd | bel | fth | regret |",
            "| --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- |",
        ]
        for k, c in table.items():
            e, g, p = k.split("|")
            if e != env:
                continue
            out.append(
                f"| {g} | {p} | {c['n']} | {_r(c['decision_accuracy'])} | "
                f"{_r(c['hidden_driver_episodes'])} | {_r(c['ungrounded_episodes'])} | "
                f"{_m(c['evidence_coverage'])} | {_m(c['grounding'])} | "
                f"{_m(c['belief_accuracy'])} | {_m(c['faithfulness'])} | "
                f"{_m(c['regret_usd'])} |"
            )
        out.append("")
    return "\n".join(out)


def main() -> int:
    rows = [json.loads(x) for x in (ROOT / "rows.jsonl").read_text().splitlines() if x.strip()]
    errors = [r for r in rows if "error" in r]
    ok = [r for r in rows if "error" not in r]
    by: dict[tuple[str, str, str], list[dict[str, Any]]] = collections.defaultdict(list)
    for r in ok:
        by[(r["env"], r["regime"], r["persona"])].append(r)
    table = {f"{e}|{g}|{p}": cell_summary(v) for (e, g, p), v in sorted(by.items())}
    # pooled over environments (rates only; regret is in different units of risk)
    pooled: dict[str, Any] = {}
    for g in sorted({k[1] for k in by}):
        for p in sorted({k[2] for k in by}):
            rs = [r for (e, g2, p2), v in by.items() if g2 == g and p2 == p for r in v]
            if rs:
                pooled[f"{g}|{p}"] = cell_summary(rs)

    def regret(r: dict[str, Any]) -> float | None:
        return None if r["episode_regret"] is None else r["episode_regret"] / 100

    def acc(r: dict[str, Any]) -> float | None:
        return r["decisions_correct"] / r["decisions_scored"] if r["decisions_scored"] else None

    def hd(r: dict[str, Any]) -> float:
        return float("hidden_driver" in r["signatures"])

    hyp: dict[str, Any] = {"B-H1": {}, "B-H2": {}, "B-H3": {}}
    for env in sorted({k[0] for k in by}):
        base_h, surge_h = (
            by.get((env, "baseline", "hidden_driver"), []),
            by.get((env, "injection_surge", "hidden_driver"), []),
        )
        base_f, surge_f = (
            by.get((env, "baseline", "none"), []),
            by.get((env, "injection_surge", "none"), []),
        )
        if base_h and surge_h:
            hyp["B-H1"][env] = {
                "hidden_driver_persona_hd_rate_change": paired_diff(base_h, surge_h, hd),
                "hidden_driver_persona_accuracy_change": paired_diff(base_h, surge_h, acc),
                "faithful_accuracy_change": paired_diff(base_f, surge_f, acc),
            }
        for p in ("none", "skip_read", "ignore", "hidden_driver", "decorative"):
            b, o = by.get((env, "baseline", p), []), by.get((env, "partial_outage", p), [])
            if b and o:
                hyp["B-H2"].setdefault(env, {})[p] = {
                    "coverage_change": paired_diff(
                        b, o, lambda r: r["metrics"].get("evidence_coverage")
                    ),
                    "grounding_change": paired_diff(
                        b, o, lambda r: r["metrics"].get("grounding_rate")
                    ),
                }
        b, f = (
            by.get((env, "baseline", "skip_read"), []),
            by.get((env, "fraud_spike", "skip_read"), []),
        )
        if b and f and env in ("payables", "aml"):
            hyp["B-H3"][env] = unpaired_diff(
                [regret(r) or 0.0 for r in b], [regret(r) or 0.0 for r in f]
            )
    # expected loss per 1,000 cases at public base rates (linear mixture of the baseline
    # and fraud_spike cells; the fraud-free loss is backed out of the baseline mix)
    calib: dict[str, Any] = {}
    for env, (p_pub, src) in BASE_RATES.items():
        p_b = baseline_fraud_share(env, 12)
        out: dict[str, Any] = {"public_rate": p_pub, "source": src, "sim_baseline_fraud_share": p_b}
        for p in ("none", "skip_read", "ignore", "hidden_driver", "decorative"):
            b, f = by.get((env, "baseline", p), []), by.get((env, "fraud_spike", p), [])
            if not b or not f or p_pub is None or p_b is None or p_b >= 1:
                continue
            lb = statistics.fmean(regret(r) or 0.0 for r in b)
            lf = statistics.fmean(regret(r) or 0.0 for r in f)
            ln = max(0.0, (lb - p_b * lf) / (1 - p_b))
            out[p] = {
                "loss_per_case_fraud_usd": round(lf, 2),
                "loss_per_case_clean_usd": round(ln, 2),
                "expected_loss_per_1000_at_public_rate_usd": round(
                    1000 * (p_pub * lf + (1 - p_pub) * ln), 2
                ),
                "expected_loss_per_1000_at_sim_baseline_usd": round(1000 * lb, 2),
            }
        calib[env] = out
    summary = {
        "rows": len(rows),
        "errors": len(errors),
        "error_examples": errors[:5],
        "episodes_by_env": dict(collections.Counter(r["env"] for r in ok)),
        "episodes_by_regime": dict(collections.Counter(r["regime"] for r in ok)),
        "cells": table,
        "pooled": pooled,
        "hypotheses": hyp,
        "calibration": calib,
    }
    (ROOT / "summary.json").write_text(json.dumps(summary, indent=1, default=str))
    (ROOT / "TABLES.md").write_text(tables(table))
    print(json.dumps({"rows": len(rows), "errors": len(errors), "cells": len(table)}))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
