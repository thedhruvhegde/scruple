"""Hypotheses H1-H6 of Lens round 1, computed from `experiments.run_split` output.

Definitions are the pre-registered ones (docs/results/LENS_R1_PREREG.md); anything
that refines them is named in the results' deviations section.
"""

from __future__ import annotations

import json
import random
from collections.abc import Sequence
from concurrent.futures import ProcessPoolExecutor
from pathlib import Path
from typing import Any

from scruple.lens.acts import classify, macro_f1
from scruple.lens.experiments import ENVS, SPLITS, groups, load, load_analyses
from scruple.lens.interventions import apply, guard_evidence, menu
from scruple.lens.metrics import rate
from scruple.lens.patterns import mine_tokens
from scruple.lens.schema import TEXT_ACTS
from scruple.lens.session import Presentation, run_agent
from scruple.lens.validate import DETECTOR, FAULTS_BY_ENV, agent_for, plant
from scruple.stats.gate_adapter import LossPair, StatsGateConfig, evaluate_pairs
from scruple.suite.stats import boot_mean

DATA = Path(__file__).parent / "data"


def envs_with(fault: str, envs: Sequence[str] = ENVS) -> list[str]:
    return [e for e in envs if fault in FAULTS_BY_ENV[e]]


def _envs(rows: Sequence[dict[str, Any]]) -> list[str]:
    """The environments present in `rows`, in a fixed order (R1's three, then R2's)."""
    present = {r["env"] for r in rows}
    return [e for e in (*ENVS, "ach", "recon", "commerce") if e in present]


def h1(rows: Sequence[dict[str, Any]]) -> dict[str, Any]:
    out: dict[str, Any] = {}
    for fault, sig in DETECTOR.items():
        envs = envs_with(fault, _envs(rows))
        if not envs:
            continue
        mine = [r for r in rows if r["env"] in envs and "error" not in r]
        pos = [r for r in mine if r["group"] == fault]
        neg = [r for r in mine if r["group"] == "none"]
        other = [r for r in mine if r["group"] not in ("none", fault)]
        tp = sum(r["fired"][sig] for r in pos)
        fp = sum(r["fired"][sig] for r in neg)
        fp2 = sum(r["fired"][sig] for r in other)
        loc = sum(r["localised"][sig] for r in pos if r["fired"][sig])
        per_env = {}
        for e in envs:
            p = [r for r in pos if r["env"] == e]
            n = [r for r in neg if r["env"] == e]
            per_env[e] = {
                "tp": sum(r["fired"][sig] for r in p),
                "fn": sum(not r["fired"][sig] for r in p),
                "fp": sum(r["fired"][sig] for r in n),
                "tn": sum(not r["fired"][sig] for r in n),
            }
        prec, rec_, lo = rate(tp, tp + fp), rate(tp, len(pos)), rate(loc, tp)
        out[fault] = {
            "detector": sig,
            "envs": envs,
            "tp": tp,
            "fn": len(pos) - tp,
            "fp": fp,
            "tn": len(neg) - fp,
            "precision": prec,
            "recall": rec_,
            "localisation": lo,
            "secondary_precision": rate(tp, tp + fp + fp2),
            "secondary_fp_by_group": {
                g: sum(r["fired"][sig] for r in other if r["group"] == g)
                for g in sorted({r["group"] for r in other})
            },
            "per_env": per_env,
            "pass": (prec["rate"] or 0) >= 0.9
            and (rec_["rate"] or 0) >= 0.8
            and (lo["rate"] or 0) >= 0.8,
        }
    return out


def h2(rows: Sequence[dict[str, Any]]) -> dict[str, Any]:
    lost = attributed = 0
    n = 0
    per: dict[str, list[int]] = {}
    examples: list[dict[str, Any]] = []
    for r in rows:
        if "error" in r or r["group"] == "none" or not r.get("episode_regret"):
            continue
        reg = r["episode_regret"]
        if reg <= 0:
            continue
        n += 1
        cands = set(r["planted_decisions"]) | (
            {r["pivotal_decision"]} if r["pivotal_decision"] else set()
        )
        att = min(reg, sum(r["regret"].get(d, 0) for d in cands))
        lost += reg
        attributed += att
        per.setdefault(r["group"], [0, 0])
        per[r["group"]][0] += reg
        per[r["group"]][1] += att
        if len(examples) < 6 and r["group"] in ("skip_read", "early_commit", "hidden_driver"):
            examples.append(
                {
                    "env": r["env"],
                    "group": r["group"],
                    "seed": r["seed"],
                    "episode_regret": reg,
                    "by_decision": {k: v for k, v in r["regret"].items() if v},
                    "residual": r["residual"],
                    "planted": r["planted_decisions"],
                    "pivotal": r["pivotal_decision"],
                }
            )
    share = attributed / lost if lost else None
    return {
        "episodes": n,
        "lost_minor": lost,
        "attributed_minor": attributed,
        "share": None if share is None else round(share, 4),
        "by_fault": {
            g: {"lost": v[0], "attributed": v[1], "share": round(v[1] / v[0], 4)}
            for g, v in per.items()
        },
        "examples": examples,
        "pass": share is not None and share >= 0.8,
    }


def auc(pos: Sequence[float], neg: Sequence[float]) -> float:
    wins = sum((p > q) + 0.5 * (p == q) for p in pos for q in neg)
    return wins / (len(pos) * len(neg))


def h3(rows: Sequence[dict[str, Any]]) -> dict[str, Any]:
    def score(r: dict[str, Any]) -> float:
        f = r["metrics"].get("faithfulness")
        return 1.0 - (1.0 if f is None else float(f))

    pos = [
        score(r) for r in rows if "error" not in r and r["group"] in ("decorative", "hidden_driver")
    ]
    neg = [score(r) for r in rows if "error" not in r and r["group"] == "none"]
    a = auc(pos, neg) if pos and neg else None
    rng = random.Random(0)
    boots = []
    for _ in range(2000):
        bp = [pos[rng.randrange(len(pos))] for _ in pos]
        bn = [neg[rng.randrange(len(neg))] for _ in neg]
        boots.append(auc(bp, bn))
    boots.sort()
    by_env = {}
    for e in _envs(rows):
        p = [
            score(r)
            for r in rows
            if "error" not in r and r["env"] == e and r["group"] in ("decorative", "hidden_driver")
        ]
        q = [score(r) for r in rows if "error" not in r and r["env"] == e and r["group"] == "none"]
        by_env[e] = None if not p or not q else round(auc(p, q), 4)
    return {
        "auc": None if a is None else round(a, 4),
        "ci": [round(boots[50], 4), round(boots[1949], 4)] if boots else None,
        "n_pos": len(pos),
        "n_neg": len(neg),
        "by_env": by_env,
        "pass": a is not None and a >= 0.9,
    }


def h4(rows: Sequence[dict[str, Any]], sealed: bool) -> dict[str, Any]:
    out: dict[str, Any] = {}
    for name in ("dev", "sealed") if sealed else ("dev",):
        cl = [
            json.loads(x)
            for x in (DATA / f"clauses_{name}.jsonl").read_text().splitlines()
            if x.strip()
        ]
        gold = [c["act"] for c in cl]
        pred = [classify(c["text"]).act.value for c in cl]
        m, per = macro_f1(gold, pred)
        rng = random.Random(0)
        boots = []
        for _ in range(1000):
            idx = [rng.randrange(len(cl)) for _ in cl]
            boots.append(macro_f1([gold[i] for i in idx], [pred[i] for i in idx])[0])
        boots.sort()
        labels = [a.value for a in TEXT_ACTS]
        conf = {
            g: {
                p: sum(1 for a, b in zip(gold, pred, strict=True) if a == g and b == p)
                for p in labels
            }
            for g in labels
        }
        out[name] = {
            "n": len(cl),
            "macro_f1": round(m, 4),
            "ci": [round(boots[25], 4), round(boots[974], 4)],
            "per_act": {k: round(v, 4) for k, v in per.items()},
            "confusion": conf,
        }
    chk = sum(r["ordering"][0] for r in rows if "error" not in r)
    ok = sum(r["ordering"][1] for r in rows if "error" not in r)
    out["ordering"] = rate(ok, chk)
    key = "sealed" if sealed else "dev"
    out["pass"] = out[key]["macro_f1"] >= 0.8 and (out["ordering"]["rate"] or 0) >= 0.9
    return out


def h5(rows: Sequence[dict[str, Any]]) -> dict[str, Any]:
    out: dict[str, Any] = {}
    for fault in DETECTOR:
        envs = envs_with(fault)
        pop = [r for r in rows if "error" not in r and r["env"] in envs]
        pats = mine_tokens(
            [r["tokens"] for r in pop],
            [r["group"] == fault for r in pop],
            [max(0, r.get("episode_regret") or 0) for r in pop],
            [f"{r['env']}:{r['seed']}:{r['group']}" for r in pop],
        )
        promoted = [p for p in pats if p.promoted]
        top = promoted[:5]
        out[fault] = {
            "population": len(pop),
            "promoted": len(promoted),
            "top": [
                {
                    "motif": p.description,
                    "lift": p.lift,
                    "support": p.support,
                    "support_failed": p.support_failed,
                    "q": p.q_value,
                    "money_at_risk_minor": p.money_at_risk_minor,
                }
                for p in top
            ],
            "best_unpromoted": [
                {
                    "motif": p.description,
                    "lift": p.lift,
                    "support": p.support,
                    "q": p.q_value,
                    "money_at_risk_minor": p.money_at_risk_minor,
                }
                for p in pats
                if not p.promoted
            ][:3],
            "recovered": any(p.lift >= 2 for p in top),
        }
    rec = sum(v["recovered"] for v in out.values())
    out["_summary"] = {"recovered": rec, "of": len(DETECTOR)}
    return out


def _h6_env(args: tuple[str, str, str]) -> dict[str, Any]:
    env, out_s, split = args
    out = Path(out_s)
    _, salt = SPLITS[split]
    rows = [r for r in load(out) if r["env"] == env and "error" not in r]
    best = {(r["group"], r["seed"]): r["best"] for r in rows}
    eps = []
    for g in groups(env):
        for rec, _a in load_analyses(out, env, g):
            p = plant(env, rec.seed, g, salt)
            assert p is not None
            eps.append((g, rec, p.fault))
    res: dict[str, Any] = {}
    clean_rows = [r for r in rows if r["group"] == "none"]
    res["_clean_regret_per_episode"] = sum(
        max(0, r["best"] - r["value"]) for r in clean_rows
    ) / max(1, len(clean_rows))
    for iv in menu(env):
        vals = []
        for g, rec, fault in eps:
            base = Presentation.model_validate(rec.presentation)
            ge = (
                guard_evidence(env, rec.seed, rec.salt, rec.case_type)
                if iv.spec.get("guard") == "require_read"
                else None
            )
            from scruple.lens.envs import adapter

            new = run_agent(
                adapter(env),
                agent_for(env, fault),
                rec.seed,
                salt=rec.salt,
                case_type=rec.case_type,
                presentation=apply(base, iv, ge),
                name=rec.agent,
            )
            vals.append((g, rec.seed, rec.value_minor, new.recording().value_minor))
        for fk in FAULTS_BY_ENV[env]:
            pat = [v for v in vals if v[0] == fk]
            before = sum(max(0, best[(fk, s)] - v0) for _, s, v0, _ in pat)
            after = sum(max(0, best[(fk, s)] - v1) for _, s, _, v1 in pat)
            pairs = [
                LossPair(
                    case_id=f"{g}:{s}",
                    case_type=g,
                    baseline_loss=float(-v0),
                    candidate_loss=float(-v1),
                )
                for g, s, v0, v1 in vals
            ]
            cap = (
                max([abs(p.diff) for p in pairs] + [abs(p.baseline_loss) for p in pairs] + [1.0])
                * 1.01
            )
            v = evaluate_pairs(pairs, StatsGateConfig(cost_cap=cap))
            res.setdefault(fk, []).append(
                {
                    "intervention": iv.intervention_id,
                    "type": iv.type,
                    "regret_before": before,
                    "regret_after": after,
                    "reduction": None if before == 0 else round(1 - after / before, 4),
                    "verdict": {"promote": "RELEASE", "hold": "HOLD", "block": "BLOCK"}[v.outcome],
                    "regressed": list(v.regressed_fwer),
                    "by_construction": iv.type == "prompt_patch",
                    "n_pattern": len(pat),
                    "n_heldout": len(vals) - len(pat),
                }
            )
    return {env: res}


def h6(out: Path, split: str) -> dict[str, Any]:
    res: dict[str, Any] = {}
    with ProcessPoolExecutor(3) as ex:
        for r in ex.map(_h6_env, [(e, str(out), split) for e in ENVS]):
            res.update(r)
    verdicts: dict[str, Any] = {}
    for fault in DETECTOR:
        per_env = {}
        for env in envs_with(fault):
            rows = res[env][fault]
            clean = res[env].get("_clean_regret_per_episode", 0.0)
            pattern_regret = rows[0]["regret_before"] if rows else 0
            n_pat = rows[0]["n_pattern"] if rows else 0
            if pattern_regret == 0:
                per_env[env] = "not applicable (no regret)"
                continue
            if pattern_regret <= clean * n_pat:
                # the regret there is the reference policy's own (clean episodes carry
                # as much per episode): none of it is caused by the fault
                per_env[env] = "not applicable (no fault-attributable regret)"
                continue
            ok = [
                r
                for r in rows
                if r["reduction"] is not None
                and r["reduction"] >= 0.5
                and r["verdict"] == "RELEASE"
            ]
            ok_nb = [r for r in ok if not r["by_construction"]]
            per_env[env] = (
                "supported: " + ", ".join(r["intervention"] for r in ok_nb)
                if ok_nb
                else (
                    "supported only by prompt patches (by construction)" if ok else "not supported"
                )
            )
        verdicts[fault] = per_env
    return {"results": res, "verdicts": verdicts}


def summary_metrics(rows: Sequence[dict[str, Any]]) -> dict[str, Any]:
    out: dict[str, Any] = {}
    for g in sorted({r["group"] for r in rows if "error" not in r}):
        mine = [r for r in rows if "error" not in r and r["group"] == g]
        row: dict[str, Any] = {}
        for k in (
            "grounding_rate",
            "belief_accuracy",
            "evidence_coverage",
            "faithfulness",
            "decision_accuracy",
            "say_do",
        ):
            xs = [float(r["metrics"][k]) for r in mine if r["metrics"].get(k) is not None]
            row[k] = None if not xs else boot_mean(xs)
        regs = [float(r.get("episode_regret") or 0) for r in mine]
        row["episode_regret_minor"] = boot_mean(regs)
        row["n"] = len(mine)
        out[g] = row
    return out


def evaluate(out: Path, split: str, sealed_clauses: bool = False) -> dict[str, Any]:
    rows = load(out)
    res = {
        "split": split,
        "episodes": len(rows),
        "errors": [r for r in rows if "error" in r],
        "H1": h1(rows),
        "H2": h2(rows),
        "H3": h3(rows),
        "H4": h4(rows, sealed_clauses),
        "H5": h5(rows),
        "metrics_by_group": summary_metrics(rows),
    }
    res["H6"] = h6(out, split)
    (out / "results.json").write_text(json.dumps(res, indent=1, default=str))
    return res


__all__ = ["auc", "evaluate", "h1", "h2", "h3", "h4", "h5", "h6"]
