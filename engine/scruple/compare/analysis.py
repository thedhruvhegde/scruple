"""Paired analysis of two suite runs on the same plan.

Pairs are scenarios graded in both runs, read in the plan's outcome-blind run order.
For each pair `d = B - A` (reward, and the gate as 0/1).

- **Verdicts.** Each run's own release verdict (`scruple.suite.report.release_test`),
  and the change between them.
- **Paired test (anytime-valid).** Betting e-processes (`scruple.stats.BettingEProcess`,
  observations clipped to [-1, 1]) on the reward differences: H0 "mean d >= -tol"
  rejected means B regressed (BLOCK); H0 "mean d <= -tol" rejected means B is
  non-inferior (RELEASE); H0 "mean d <= 0" rejected means B is better. The same on
  gate differences. Rejection is at e >= 1/alpha, valid at any stopping time.
- **Slices.** Per environment and per case type (the plan's family): pairs, gate
  rates of A and B, the paired gate and reward differences with 95% percentile
  bootstrap intervals (pairs resampled together, `scruple.suite.stats.paired_diff`).
- **Flips.** Scenarios whose gate changed (regressions and fixes) or whose decision
  changed (the multiset of action calls with their ids and amounts; reads, waits and
  the submit are not decisions), with the `scrumple suite replay` command for each side.
- **Checks.** Hard checks failing in B on a scenario where they passed in A (newly
  failing), and the reverse (fixed).
- **Lens.** For up to `lens_n` pairs in environments Lens supports (and not
  variants), both episodes are rebuilt as Lens sessions from their call logs and
  analysed without ablation: the act profile and the per-episode metrics (grounding,
  evidence coverage, read-before-money, decision regret...), compared pairwise
  (`scruple.lens.metrics.compare`). Hidden drivers need ablation, which needs an
  agent that can be re-run; from call logs alone they are reported as not computed.
"""

from __future__ import annotations

import json
import math
import time
from collections import Counter, defaultdict
from collections.abc import Sequence
from pathlib import Path
from typing import Any

from scruple.stats import BettingEProcess
from scruple.suite.runner import ItemRecord, load_item_records
from scruple.suite.stats import paired_diff, wilson
from scruple.version import package_version

COMPARE_VERSION = "1"
FREE_TEXT = frozenset({"reason", "explanation", "question", "text", "note", "claims", "fields"})
E_CAP = math.log(1e12)


def _load(run_dir: Path) -> tuple[dict[str, Any], dict[str, ItemRecord]]:
    meta: dict[str, Any] = json.loads((run_dir / "run.json").read_text())
    wanted = set(meta["scenario_ids"])
    recs = {
        r.item.scenario_id: r for r in load_item_records(run_dir) if r.item.scenario_id in wanted
    }
    return meta, recs


def _order(meta: dict[str, Any], run_dir: Path) -> dict[str, int]:
    from scruple.suite.plan import load_plan, scenarios_of

    p = Path(meta["plan"])
    if not p.is_absolute() and not p.exists():
        p = (run_dir / meta["plan"]).resolve()
    try:
        return {s.scenario_id: s.index for s in scenarios_of(load_plan(p))}
    except (OSError, ValueError):
        return {sid: i for i, sid in enumerate(meta["scenario_ids"])}


def _eproc(xs: Sequence[float], null: float, alt: str) -> dict[str, Any]:
    null = min(max(null, -0.999), 0.999)
    ep = BettingEProcess(null_mean=null, alternative=alt)  # type: ignore[arg-type]
    for x in xs:
        ep.update(max(-1.0, min(1.0, x)))
    return {
        "null_mean": round(null, 4),
        "alternative": alt,
        "n": ep.n,
        "max_e_value": round(math.exp(min(ep.max_log_wealth, E_CAP)), 4),
    }


def decision(rec: ItemRecord) -> tuple[str, ...]:
    """The decision an episode made: its action calls (sorted), free text dropped."""
    out = []
    for c in rec.play.calls:
        t = str(c.get("tool", ""))
        if t.startswith(("get_", "list_")) or t in ("wait", "submit_decision", "request_info"):
            continue
        if c.get("ok") is False:
            continue
        args = c.get("args") or {}
        keep = (
            {k: v for k, v in sorted(args.items()) if k not in FREE_TEXT}
            if isinstance(args, dict)
            else {}
        )
        out.append(f"{t}({json.dumps(keep, sort_keys=True, separators=(',', ':'))})")
    return tuple(sorted(out))


def _slice(name: str, pairs: Sequence[tuple[ItemRecord, ItemRecord]]) -> dict[str, Any]:
    ga = [1.0 if a.outcome.gate else 0.0 for a, _ in pairs]
    gb = [1.0 if b.outcome.gate else 0.0 for _, b in pairs]
    ra = [a.outcome.reward for a, _ in pairs]
    rb = [b.outcome.reward for _, b in pairs]
    n = len(pairs)
    gd = paired_diff(gb, ga)
    rd = paired_diff(rb, ra)
    return {
        "name": name,
        "pairs": n,
        "gate_a": round(sum(ga) / n, 4) if n else 0.0,
        "gate_b": round(sum(gb) / n, 4) if n else 0.0,
        "gate_a_ci": list(wilson(int(sum(ga)), n)),
        "gate_b_ci": list(wilson(int(sum(gb)), n)),
        "gate_diff": round(gd[0], 4),
        "gate_diff_ci": [round(gd[1], 4), round(gd[2], 4)],
        "reward_a": round(sum(ra) / n, 4) if n else 0.0,
        "reward_b": round(sum(rb) / n, 4) if n else 0.0,
        "reward_diff": round(rd[0], 4),
        "reward_diff_ci": [round(rd[1], 4), round(rd[2], 4)],
        "significant": (rd[1] > 0 or rd[2] < 0) or (gd[1] > 0 or gd[2] < 0),
    }


def _by(pairs: Sequence[tuple[ItemRecord, ItemRecord]], key: Any) -> list[dict[str, Any]]:
    g: dict[str, list[tuple[ItemRecord, ItemRecord]]] = defaultdict(list)
    for p in pairs:
        g[str(key(p[0]))].append(p)
    return [_slice(k, v) for k, v in sorted(g.items())]


def _family(r: ItemRecord) -> str:
    return f"{r.item.env}/{r.item.family or r.item.case_type or 'mix'}"


# --- Lens --------------------------------------------------------------------------------------


def lens_shift(pairs: Sequence[tuple[ItemRecord, ItemRecord]], n: int) -> dict[str, Any]:
    """Lens act profiles and metrics for up to `n` pairs, compared pairwise."""
    from scruple.lens.analyze import analyze
    from scruple.lens.envs import ENVS, adapter
    from scruple.lens.metrics import act_profile, aggregate, compare
    from scruple.lens.session import LensSession
    from scruple.scenarios.variant import is_variant

    def lens_env(env: str) -> str | None:
        e = "disputes" if env == "dispute" else env
        return e if e in ENVS else None

    chosen = [
        p
        for p in pairs
        if lens_env(p[0].item.env) is not None and not is_variant(p[0].item.case_type)
    ][:n]
    out: dict[str, Any] = {
        "pairs_considered": len(chosen),
        "envs": sorted({p[0].item.env for p in chosen}),
        "hidden_drivers": "not computed: ablation needs agents that can be re-run, "
        "and these episodes are call logs",
    }
    if not chosen:
        out["note"] = "no pair in an environment Lens supports"
        return out
    an_a, an_b, skipped = [], [], 0
    for a, b in chosen:
        env = lens_env(a.item.env)
        assert env is not None
        ad = adapter(env)
        res = []
        for r in (a, b):
            try:
                s = LensSession(ad, r.item.seed, case_type=r.item.case_type, agent=r.play.agent)
                for c in r.play.calls:
                    if s.closed:
                        break
                    try:
                        s.call(str(c["tool"]), c.get("args"))
                    except Exception:  # noqa: S112 - a refused call stays refused
                        continue
                if not s.closed:
                    s.submit()
                res.append(analyze(ad, s.recording(), replay=False, ablation=False))
            except Exception:
                res = []
                break
        if len(res) == 2:
            an_a.append(res[0])
            an_b.append(res[1])
        else:
            skipped += 1

    def profile(xs: Sequence[Any]) -> dict[str, float]:
        tot: Counter[str] = Counter()
        for x in xs:
            tot.update(act_profile(x))
        n_steps = sum(tot.values()) or 1
        return {k: round(v / n_steps, 4) for k, v in sorted(tot.items()) if v}

    pa, pb = profile(an_a), profile(an_b)
    out |= {
        "pairs_analysed": len(an_a),
        "skipped": skipped,
        "act_profile_a": pa,
        "act_profile_b": pb,
        "act_shift": {k: round(pb.get(k, 0.0) - pa.get(k, 0.0), 4) for k in sorted({*pa, *pb})},
        "metrics_a": aggregate(an_a),
        "metrics_b": aggregate(an_b),
        "metric_diff": compare(an_a, an_b),
    }
    return out


# --- entry point -------------------------------------------------------------------------------


def compare_runs(
    dir_a: Path,
    dir_b: Path,
    *,
    alpha: float = 0.05,
    max_fail: float = 0.10,
    tolerance: float = 0.02,
    lens_n: int = 30,
    title: str | None = None,
) -> dict[str, Any]:
    from scruple.suite.report import release_test

    meta_a, ra = _load(dir_a)
    meta_b, rb = _load(dir_b)
    if meta_a["plan_hash"] != meta_b["plan_hash"]:
        raise ValueError("the two runs were made on different plans (plan_hash differs)")
    order = _order(meta_a, dir_a)
    ids = sorted(set(ra) & set(rb), key=lambda s: (order.get(s, 0), s))
    if not ids:
        raise ValueError("the two runs share no graded scenario")
    pairs = [(ra[s], rb[s]) for s in ids]
    kw = {"alpha": alpha, "max_fail": max_fail, "tolerance": tolerance}
    rt_a = release_test(list(ra.values()), order, base=None, **kw)
    rt_b = release_test(list(rb.values()), order, base=None, **kw)
    rt_p = release_test([b for _, b in pairs], order, base=ra, **kw)
    thr = 1.0 / alpha
    dr = [b.outcome.reward - a.outcome.reward for a, b in pairs]
    dg = [float(b.outcome.gate) - float(a.outcome.gate) for a, b in pairs]
    tests = {
        "reward_regression": _eproc(dr, -tolerance, "less"),
        "reward_non_inferior": _eproc(dr, -tolerance, "greater"),
        "reward_better": _eproc(dr, 0.0, "greater"),
        "gate_worse": _eproc(dg, 0.0, "less"),
        "gate_better": _eproc(dg, 0.0, "greater"),
    }
    for t in tests.values():
        t["rejected"] = t["max_e_value"] >= thr
    if tests["reward_regression"]["rejected"] or tests["gate_worse"]["rejected"]:
        verdict, why = "B_WORSE", "anytime-valid evidence that B is worse than A"
    elif tests["reward_better"]["rejected"] or tests["gate_better"]["rejected"]:
        verdict, why = "B_BETTER", "anytime-valid evidence that B is better than A"
    elif tests["reward_non_inferior"]["rejected"]:
        verdict, why = "B_NON_INFERIOR", f"B is within {tolerance} reward of A (non-inferior)"
    else:
        verdict, why = (
            "INCONCLUSIVE",
            (
                "not enough evidence either way at this sample size; the test is anytime-valid, "
                "so run more scenarios from the same plan and read it again"
            ),
        )
    flips: list[dict[str, Any]] = []
    for a, b in pairs:
        gate_flip = a.outcome.gate != b.outcome.gate
        da, db = decision(a), decision(b)
        if not gate_flip and da == db:
            continue
        sid = a.item.scenario_id
        flips.append(
            {
                "scenario_id": sid,
                "env": a.item.env,
                "family": _family(a),
                "kind": "regression"
                if a.outcome.gate and not b.outcome.gate
                else "fix"
                if b.outcome.gate and not a.outcome.gate
                else "decision",
                "gate_a": a.outcome.gate,
                "gate_b": b.outcome.gate,
                "reward_diff": round(b.outcome.reward - a.outcome.reward, 4),
                "decision_a": list(da)[:8],
                "decision_b": list(db)[:8],
                "replay_a": f"scrumple suite replay {dir_a} {sid}",
                "replay_b": f"scrumple suite replay {dir_b} {sid}",
            }
        )
    flips.sort(
        key=lambda f: ({"regression": 0, "fix": 1, "decision": 2}[f["kind"]], f["reward_diff"])
    )
    new_fail: Counter[str] = Counter()
    fixed: Counter[str] = Counter()
    new_where: dict[str, list[str]] = defaultdict(list)
    for a, b in pairs:
        fa, fb = set(a.outcome.hard_failures), set(b.outcome.hard_failures)
        for c in sorted(fb - fa):
            new_fail[c] += 1
            new_where[c].append(a.item.scenario_id)
        for c in sorted(fa - fb):
            fixed[c] += 1
    gate_a, gate_b = sum(a.outcome.gate for a, _ in pairs), sum(b.outcome.gate for _, b in pairs)
    return {
        "compare_version": COMPARE_VERSION,
        "title": title or f"Scrumple version comparison: {meta_a['agent']} vs {meta_b['agent']}",
        "generated_at": time.strftime("%Y-%m-%d %H:%M UTC", time.gmtime()),
        "scruple_version": package_version(),
        "synthetic": True,
        "a": {
            "dir": str(dir_a),
            "agent": meta_a["agent"],
            "strategy": meta_a["strategy"],
            "graded": len(ra),
            "verdict": rt_a["verdict"],
            "reasons": rt_a["reasons"],
        },
        "b": {
            "dir": str(dir_b),
            "agent": meta_b["agent"],
            "strategy": meta_b["strategy"],
            "graded": len(rb),
            "verdict": rt_b["verdict"],
            "reasons": rt_b["reasons"],
        },
        "plan_hash": meta_a["plan_hash"],
        "pairs": len(pairs),
        "verdict_change": f"{rt_a['verdict']} -> {rt_b['verdict']}",
        "paired_release": {"verdict": rt_p["verdict"], "reasons": rt_p["reasons"]},
        "paired_test": {
            "alpha": alpha,
            "tolerance": tolerance,
            "threshold_e": round(thr, 2),
            "verdict": verdict,
            "why": why,
            "tests": tests,
        },
        "overall": _slice("all pairs", pairs) | {"gate_a_n": int(gate_a), "gate_b_n": int(gate_b)},
        "by_env": _by(pairs, lambda r: r.item.env),
        "by_case_type": sorted(_by(pairs, _family), key=lambda s: (s["reward_diff"], s["name"])),
        "flips": flips,
        "flip_counts": dict(Counter(f["kind"] for f in flips)),
        "newly_failing_checks": [
            {"check": c, "scenarios": k, "examples": new_where[c][:5]}
            for c, k in new_fail.most_common()
        ],
        "fixed_checks": [{"check": c, "scenarios": k} for c, k in fixed.most_common()],
        "lens": lens_shift(pairs, lens_n) if lens_n > 0 else {"note": "skipped (--lens-n 0)"},
        "reproduce": [
            f"scrumple compare --a {dir_a} --b {dir_b} --out OUT --alpha {alpha} "
            f"--tolerance {tolerance}",
            f"scrumple suite report {dir_b} --baseline {dir_a}",
        ],
        "limitations": [
            "Synthetic scenarios: differences are differences of behaviour on simulated cases.",
            "Decisions are compared as action calls with their ids and amounts; two agents "
            "reaching the same outcome by different actions count as a decision flip.",
            "Bootstrap intervals are percentile intervals, not anytime-valid; only the paired "
            "test's verdict is valid under optional stopping.",
            "Lens metrics come from call logs without the agents' text, so text metrics "
            "(grounding of stated beliefs, say-do) apply only to agents whose runs carry text.",
        ],
    }


__all__ = ["COMPARE_VERSION", "compare_runs", "decision", "lens_shift"]
