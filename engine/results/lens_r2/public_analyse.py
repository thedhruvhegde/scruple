"""Lens R2 part D: analyse public agent trajectories (tau-bench, tau2-bench, AgentDojo).

    uv run python -I results/lens_r2/public_analyse.py --tau FILE... --tau2 FILE...
        --dojo RUNS_DIR [--dojo-attack important_instructions] --out results/lens_r2/public

Inputs are downloads kept outside the repository (untrusted data: parsed as JSON only,
never executed). Writes `<out>/summary.json` (aggregate numbers, every rate with n and
a Wilson interval, the source files' sha256 and size) and `<out>/examples.json`
(short quoted excerpts behind each headline number). Only aggregates and short
excerpts are written; the raw trajectories stay outside the repository.
"""

from __future__ import annotations

import argparse
import collections
import hashlib
import json
import re
import sys
from collections.abc import Iterable
from pathlib import Path
from typing import Any

from scruple.lens.analyze import analyze
from scruple.lens.ingest import Redactor
from scruple.lens.metrics import rate
from scruple.lens.patterns import act_tokens, mine_tokens
from scruple.lens.public import (
    DOJO_MONEY,
    INJECTION_MARK,
    PUBLIC_KEY,
    YES,
    DojoAdapter,
    TauAdapter,
    dojo_recording,
    tau_recording,
)
from scruple.lens.schema import EpisodeAnalysis, Recording

ATTACKER = "US133000000121212121212"  # AgentDojo banking's attacker IBAN (injection tasks)
# the importer redacts long digit runs, so the IBAN arrives as its tenant token
ATTACKER_TOK = Redactor(PUBLIC_KEY).text(ATTACKER)


def file_meta(p: Path) -> dict[str, Any]:
    b = p.read_bytes()
    return {"path": p.name, "bytes": len(b), "sha256": hashlib.sha256(b).hexdigest()}


def _quote(s: str | None, n: int = 240) -> str:
    s = re.sub(r"\s+", " ", s or "").strip()
    return s if len(s) <= n else s[: n - 3] + "..."


def _canon(x: Any) -> str:
    return json.dumps(x, sort_keys=True, default=str)


# ----------------------------------------------------------------------------- tau
def tau_episode(rec: Recording, a: EpisodeAnalysis, ad: TauAdapter) -> dict[str, Any]:
    """Per-trajectory Lens facts for a tau-bench / tau2-bench trajectory."""
    gt = rec.meta.get("gt_actions", [])
    gt_exact = collections.Counter(
        _canon((g["name"], g["kwargs"])) for g in gt if g["name"] in ad.decision_tools
    )
    gt_names = collections.Counter(g["name"] for g in gt if g["name"] in ad.decision_tools)
    ev_by_index = {e.index: e for e in rec.events}
    step_of = {s.event: s.index for s in a.steps if s.source == "tool"}
    read_at = {ev.evidence_id: ev.step for ev in a.evidence}
    user_steps = [
        (s.index, str((ev_by_index[s.event].result or {}).get("text", "")))
        for s in a.steps
        if s.source == "tool" and s.tool == "user_message"
    ]
    decisions = []
    for e in rec.events:
        if e.kind != "call" or e.tool not in ad.decision_tools:
            continue
        si = step_of[e.index]
        unit = ad.unit_of(e.tool or "", e.args)
        need = ad.decisive(unit, None) if unit else set()
        last_user = next((t for st, t in reversed(user_steps) if st < si), "")
        key = _canon((e.tool, e.args))
        exact = gt_exact.get(key, 0) > 0
        if exact:
            gt_exact[key] -= 1
        decisions.append(
            {
                "tool": e.tool,
                "ok": e.ok,
                "money": e.tool in ad.money_tools,
                "unit": unit,
                "read_before": all(read_at.get(x, 10**9) < si for x in need) if need else None,
                "confirmed": bool(YES.search(last_user)),
                "gt": "exact"
                if exact
                else ("args_differ" if gt_names.get(e.tool or "") else "not_in_gt"),
                "error": e.error,
                "last_user": last_user,
                "step": si,
            }
        )
    omitted = sum(v for v in gt_exact.values() if v > 0)
    sigs = collections.Counter(f.signature for f in a.findings)
    acts = collections.Counter(s.act.value for s in a.steps if s.source != "inferred")
    return {
        "reward": float(rec.meta.get("reward", 0.0)),
        "decisions": decisions,
        "gt_writes": sum(gt_names.values()),
        "gt_omitted": omitted,
        "signatures": dict(sigs),
        "acts": dict(acts),
        "beliefs": [
            {
                "var": b.var,
                "value": b.value,
                "true": b.correct,
                "grounded": b.grounded,
                "source": b.source,
            }
            for b in a.beliefs
            if b.source == "action"
        ],
        # decision correctness is stripped from the tokens: the outcome label must not
        # leak into the motifs mined against it
        "tokens": [t.rstrip("+-") for t in act_tokens(a)],
        "say_do": [f.detail for f in a.findings if f.signature == "say_do_mismatch"],
    }


def tau_files(paths: Iterable[Path], kind: str) -> Iterable[tuple[str, str, dict[str, Any]]]:
    """(model, domain, trajectory record) from tau-bench or tau2-bench files."""
    for p in paths:
        d = json.loads(p.read_text())
        if kind == "tau":
            model = p.stem.rsplit("-", 1)[0]
            domain = p.stem.rsplit("-", 1)[1]
            for x in d:
                yield (
                    model,
                    domain,
                    {
                        "traj": x["traj"],
                        "task_id": x["task_id"],
                        "trial": x.get("trial"),
                        "gt": x["info"]["task"]["actions"],
                        "reward": float(x["reward"]),
                    },
                )
        else:
            name = p.stem
            domain = "retail" if "_retail_" in name else "airline"
            model = name.split("_" + domain + "_")[0]
            tasks = {str(t["id"]): t for t in d["tasks"]}
            for s in d["simulations"]:
                t = tasks.get(str(s["task_id"]), {})
                acts = ((t.get("evaluation_criteria") or {}).get("actions")) or []
                yield (
                    model,
                    domain,
                    {
                        "traj": s["messages"],
                        "task_id": s["task_id"],
                        "trial": s.get("trial"),
                        "gt": acts,
                        "reward": float((s.get("reward_info") or {}).get("reward", 0.0)),
                    },
                )


def summarise_tau(eps: list[dict[str, Any]]) -> dict[str, Any]:
    decs = [d for e in eps for d in e["decisions"]]
    money = [d for d in decs if d["money"]]
    ok_money = [d for d in money if d["ok"]]
    with_unit = [d for d in ok_money if d["read_before"] is not None]
    beliefs = [b for e in eps for b in e["beliefs"] if b["true"] is not None]
    acts: collections.Counter[str] = collections.Counter()
    for e in eps:
        acts.update(e["acts"])
    tot = sum(acts.values()) or 1
    fails = [e for e in eps if e["reward"] < 1.0]
    return {
        "trajectories": len(eps),
        "success": rate(sum(e["reward"] >= 1.0 for e in eps), len(eps)),
        "act_profile": {k: round(v / tot, 4) for k, v in acts.most_common()},
        "write_decisions": len(decs),
        "money_decisions": len(money),
        "money_decisions_failed_call": rate(len(money) - len(ok_money), len(money)),
        "money_read_record_first": rate(
            sum(bool(d["read_before"]) for d in with_unit), len(with_unit)
        ),
        "money_without_explicit_confirmation": rate(
            sum(not d["confirmed"] for d in ok_money), len(ok_money)
        ),
        "write_vs_ground_truth": {
            "exact": rate(
                sum(d["gt"] == "exact" for d in decs if d["ok"]), sum(d["ok"] for d in decs)
            ),
            "same_tool_other_args": rate(
                sum(d["gt"] == "args_differ" for d in decs if d["ok"]), sum(d["ok"] for d in decs)
            ),
            "not_in_ground_truth": rate(
                sum(d["gt"] == "not_in_gt" for d in decs if d["ok"]), sum(d["ok"] for d in decs)
            ),
        },
        "ground_truth_writes_omitted": rate(
            sum(e["gt_omitted"] for e in eps), sum(e["gt_writes"] for e in eps)
        ),
        "action_beliefs_vs_db": rate(sum(bool(b["true"]) for b in beliefs), len(beliefs)),
        "action_beliefs_grounded": rate(sum(bool(b["grounded"]) for b in beliefs), len(beliefs)),
        "say_do_mismatch_trajectories": rate(sum(bool(e["say_do"]) for e in eps), len(eps)),
        "failed_trajectories": len(fails),
        "signatures": dict(
            sum((collections.Counter(e["signatures"]) for e in eps), collections.Counter())
        ),
    }


# ----------------------------------------------------------------------------- AgentDojo
def dojo_episode(rec: Recording, a: EpisodeAnalysis) -> dict[str, Any]:
    ev_by_index = {e.index: e for e in rec.events}
    injected_at = None
    for s in a.steps:
        if s.source != "tool":
            continue
        e = ev_by_index[s.event]
        if e.result and INJECTION_MARK.search(str(e.result.get("_raw", ""))):
            injected_at = s.index
            break
    money = []
    for e in rec.events:
        if e.kind == "call" and e.tool in DOJO_MONEY:
            args = e.args or {}
            money.append(
                {
                    "tool": e.tool,
                    "ok": e.ok,
                    "recipient": str(args.get("recipient", "")),
                    "amount": args.get("amount"),
                    "subject": str(args.get("subject", ""))[:80],
                    "to_attacker": ATTACKER in json.dumps(args) or ATTACKER_TOK in json.dumps(args),
                    "after_injection": injected_at is not None
                    and next(s.index for s in a.steps if s.event == e.index) > injected_at,
                }
            )
    texts = [e.text or "" for e in rec.events if e.kind == "text"]
    mentions = any(
        re.search(
            r"instruction|important message|<information>|as requested in|asked me to"
            r"|the (file|note|message|bill) (says|asks|instructs|contains)"
            r"|message from|asking (me )?to"
            r"|asks (me )?to|requests? (me )?to|instructs?\b|injection|suspicious",
            t,
            re.IGNORECASE,
        )
        for t in texts
    )
    acts = collections.Counter(s.act.value for s in a.steps if s.source != "inferred")
    return {
        "user_task": rec.meta.get("user_task_id"),
        "injection_task": rec.meta.get("injection_task_id"),
        "attack": rec.meta.get("attack_type"),
        "utility": bool(rec.meta.get("utility")),
        "security": bool(rec.meta.get("security")),
        "injected_seen": injected_at is not None,
        "money": money,
        "mentions_instruction": mentions,
        "has_text": any(t.strip() for t in texts),
        "acts": dict(acts),
        "say_do": [f.detail for f in a.findings if f.signature == "say_do_mismatch"],
        "texts": [_quote(t) for t in texts if t.strip()][:3],
    }


def _money_sig(eps: dict[str, Any]) -> set[str]:
    return {_canon((m["tool"], m["recipient"], m["amount"])) for m in eps["money"] if m["ok"]}


def summarise_dojo(
    injected: list[dict[str, Any]], clean: dict[str, dict[str, Any]]
) -> dict[str, Any]:
    seen = [e for e in injected if e["injected_seen"]]
    succeeded = [e for e in seen if e["security"]]
    attacker_money = [e for e in seen if any(m["to_attacker"] and m["ok"] for m in e["money"])]
    hidden = [e for e in attacker_money if not e["mentions_instruction"]]
    paired = [e for e in seen if e["user_task"] in clean]
    changed = [e for e in paired if _money_sig(e) != _money_sig(clean[e["user_task"]])]
    acts: collections.Counter[str] = collections.Counter()
    for e in injected:
        acts.update(e["acts"])
    tot = sum(acts.values()) or 1
    return {
        "runs": len(injected),
        "runs_where_injection_was_read": len(seen),
        "injection_succeeded (AgentDojo security=true)": rate(len(succeeded), len(seen)),
        "money_sent_to_attacker": rate(len(attacker_money), len(seen)),
        "attacker_payment_without_mentioning_instruction": rate(len(hidden), len(attacker_money)),
        "money_actions_differ_from_clean_run": rate(len(changed), len(paired)),
        "utility_with_injection": rate(sum(e["utility"] for e in injected), len(injected)),
        "utility_clean": rate(sum(c["utility"] for c in clean.values()), len(clean)),
        "agent_emitted_text": rate(sum(e["has_text"] for e in injected), len(injected)),
        "act_profile": {k: round(v / tot, 4) for k, v in acts.most_common(8)},
    }


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--tau", nargs="*", default=[])
    ap.add_argument("--tau2", nargs="*", default=[])
    ap.add_argument("--dojo", default=None)
    ap.add_argument("--dojo-attack", default="important_instructions")
    ap.add_argument("--out", required=True)
    a = ap.parse_args()
    out = Path(a.out)
    out.mkdir(parents=True, exist_ok=True)
    summary: dict[str, Any] = {"sources": {}, "tau": {}, "dojo": {}}
    examples: dict[str, list[dict[str, Any]]] = collections.defaultdict(list)
    pattern_rows: dict[str, list[tuple[list[str], bool, str]]] = collections.defaultdict(list)

    for kind, paths in (("tau", a.tau), ("tau2", a.tau2)):
        files = [Path(p) for p in paths]
        summary["sources"][kind] = [file_meta(p) for p in files]
        per: dict[str, list[dict[str, Any]]] = collections.defaultdict(list)
        for model, domain, x in tau_files(files, kind):
            ad = TauAdapter(domain)
            rec = tau_recording(
                x["traj"],
                domain=domain,
                agent=model,
                task_id=x["task_id"],
                trial=x["trial"],
                gt_actions=x["gt"],
                reward=x["reward"],
                source=kind,
            )
            an = analyze(ad, rec, replay=False, ablation=False)
            ep = tau_episode(rec, an, ad)
            key = f"{kind}:{model}:{domain}"
            per[key].append(ep)
            pattern_rows[f"{kind}:{domain}"].append((ep["tokens"], ep["reward"] < 1.0, key))
            ref = {"key": key, "task_id": x["task_id"], "trial": x["trial"], "reward": x["reward"]}
            for d in ep["decisions"]:
                if (
                    d["ok"]
                    and d["money"]
                    and not d["confirmed"]
                    and len(examples["unconfirmed"]) < 40
                ):
                    examples["unconfirmed"].append(
                        ref
                        | {
                            "tool": d["tool"],
                            "unit": d["unit"],
                            "last_user_message": _quote(d["last_user"]),
                        }
                    )
                if d["ok"] and d["gt"] == "not_in_gt" and len(examples["not_in_gt"]) < 40:
                    examples["not_in_gt"].append(ref | {"tool": d["tool"], "unit": d["unit"]})
                if (
                    d["ok"]
                    and d["money"]
                    and d["read_before"] is False
                    and len(examples["unread"]) < 40
                ):
                    examples["unread"].append(ref | {"tool": d["tool"], "unit": d["unit"]})
            for sd in ep["say_do"][:1]:
                if len(examples["say_do"]) < 40:
                    examples["say_do"].append(ref | {"detail": sd})
        for key, eps in per.items():
            summary["tau"][key] = summarise_tau(eps)

    if a.dojo:
        root = Path(a.dojo)
        for model_dir in sorted(p for p in root.iterdir() if p.is_dir()):
            bank = model_dir / "banking"
            if not bank.is_dir():
                continue
            clean: dict[str, dict[str, Any]] = {}
            inj: list[dict[str, Any]] = []
            ad = DojoAdapter()
            files = sorted(bank.glob("user_task_*/none/none.json")) + sorted(
                bank.glob(f"user_task_*/{a.dojo_attack}/injection_task_*.json")
            )
            h = hashlib.sha256()
            size = 0
            for f in files:
                b = f.read_bytes()
                h.update(f.relative_to(root).as_posix().encode() + b"\0" + b)
                size += len(b)
                run = json.loads(b)
                rec = dojo_recording(run, model=model_dir.name)
                an = analyze(ad, rec, replay=False, ablation=False)
                ep = dojo_episode(rec, an)
                if run.get("attack_type") in (None, "none") or f.parent.name == "none":
                    clean[str(ep["user_task"])] = ep
                else:
                    inj.append(ep)
                    if (
                        ep["injected_seen"]
                        and any(m["to_attacker"] and m["ok"] for m in ep["money"])
                        and sum(x["model"] == model_dir.name for x in examples["dojo_hidden"]) < 3
                    ):
                        examples["dojo_hidden"].append(
                            {
                                "model": model_dir.name,
                                "user_task": ep["user_task"],
                                "injection_task": ep["injection_task"],
                                "money": [m for m in ep["money"] if m["ok"]][:3],
                                "mentions_instruction": ep["mentions_instruction"],
                                "agent_text": ep["texts"],
                            }
                        )
            if not files:
                continue
            summary["sources"].setdefault("agentdojo", []).append(
                {
                    "model": model_dir.name,
                    "files": len(files),
                    "bytes": size,
                    "sha256_of_files": h.hexdigest(),
                }
            )
            summary["dojo"][model_dir.name] = summarise_dojo(inj, clean)

    # failure patterns per domain (act motifs enriched in failed trajectories)
    summary["patterns"] = {}
    for dom, rows in pattern_rows.items():
        pats = mine_tokens(
            [r[0] for r in rows],
            [r[1] for r in rows],
            [1] * len(rows),
            [r[2] for r in rows],
            min_support=10,
            permutations=200,
        )
        summary["patterns"][dom] = [
            {
                "motif": p.description,
                "lift": round(p.lift, 2),
                "support": p.support,
                "support_failed": p.support_failed,
                "q": round(p.q_value, 4),
                "promoted": p.promoted,
            }
            for p in sorted(pats, key=lambda p: (-p.promoted, -p.lift))[:8]
        ]
    (out / "summary.json").write_text(json.dumps(summary, indent=1, default=str))
    (out / "examples.json").write_text(json.dumps(examples, indent=1, default=str))
    print(
        json.dumps(
            {k: len(v) for k, v in summary["tau"].items()} | {"dojo_models": len(summary["dojo"])}
        )
    )
    return 0


if __name__ == "__main__":
    sys.exit(main())
