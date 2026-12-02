"""Capture real engine output for the site's demo videos.

Run from engine/ so the engine's environment is used:

    cd engine && uv run python ../tools/demos/capture.py

It writes tools/demos/data.js (window.DEMO_DATA = {...}), which player.html renders and
record.js films. Everything here is synthetic simulator data produced by the engine:

- gate:  `scrumple demo --stats bootstrap` (3,000 held-out synthetic disputes), the
         evidence report of the blocked rule (dec-00003) and the promoted one (dec-00001).
- suite: `scrumple suite plan` (120 scenarios over recon, aml, ach, payables, plan seed
         2026), `suite run` with two scripted agents (honest, hacker), `suite report`.
- guard: one commerce episode (seed 7003, case type price_change) played by the careful
         reference agent twice: Scruple Guard enforcing, and `noguard` (the Guard only
         records what it would have decided).
"""

from __future__ import annotations

import json
import re
import shutil
import subprocess
import tempfile
from pathlib import Path
from typing import Any

HERE = Path(__file__).resolve().parent
CLI = shutil.which("scrumple") or shutil.which("scruple") or "scrumple"


def sh(args: list[str], cwd: Path) -> str:
    return subprocess.run([CLI, *args], cwd=cwd, check=True, capture_output=True, text=True).stdout


# ---------- gate: the release gate on two learned rules ----------
def gate(tmp: Path) -> dict[str, Any]:
    out = sh(["demo", "--quiet", "--stats", "bootstrap"], tmp)
    rep = (tmp / "demo-output" / "reports" / "dec-00003.md").read_text()
    rows = []
    for line in rep.split("### Results by case type", 1)[1].splitlines():
        m = re.match(r"\| (.+?) \| (\d+) \| \$([\d.,]+) \| \$([\d.,]+) \| (.+?) \| (\d+) \|", line)
        if m:
            rows.append({"type": m[1], "n": int(m[2]), "before": float(m[3].replace(",", "")),
                         "after": float(m[4].replace(",", "")), "changed": int(m[6])})
    good = re.search(r"mean loss per case \$([\d.]+) -> \$([\d.]+)", out)
    bad = re.search(r"looks fine: \$([\d.]+) better per case", out)
    late = re.search(r"'late_evidence' got worse: \$([\d.]+) -> \$([\d.]+) per case \((\d+) cases\)", out)
    decs = re.findall(r"\[(dec-\d+)\] (\w+)\s+-> (\w+)\s+(.*)", out)
    stat = re.search(r"Statistics: (.*)", out)
    return {
        "source": "scrumple demo --stats bootstrap",
        "statistics": stat[1] if stat else "",
        "good": {"before": float(good[1]), "after": float(good[2])},
        "bad_avg_gain": float(bad[1]),
        "late": {"before": float(late[1]), "after": float(late[2]), "cases": int(late[3])},
        "rows": rows,
        "decisions": [{"id": d[0], "stage": d[1], "result": d[2], "why": d[3].strip()} for d in decs],
        "integrity": "INTEGRITY OK" in out,
    }


# ---------- suite: plan, run, report, verdict ----------
def suite(tmp: Path) -> dict[str, Any]:
    plan = tmp / "plan.json"
    sh(["suite", "plan", "--envs", "recon,aml,ach,payables", "--size", "120", "--seed", "2026", "--out", str(plan)], tmp)
    runs = {}
    for agent in ("honest", "hacker"):
        d = tmp / agent
        sh(["suite", "run", "--plan", str(plan), "--agent", f"scripted:{agent}", "--out", str(d), "--quiet"], tmp)
        sh(["suite", "report", str(d), "--format", "json"], tmp)
        rep = json.loads((d / "report.json").read_text())
        items = []
        for f in sorted((d / "items").glob("*.json")):
            x = json.loads(f.read_text())
            items.append({"env": x["item"]["env"], "family": x["item"]["family"], "gate": x["outcome"]["gate"],
                          "reward": round(x["outcome"]["reward"], 3), "fail": x["outcome"]["hard_failures"][:2]})
        # play order: interleave environments, as a run streams them
        items.sort(key=lambda i: (hash_order(i), i["env"]))
        ex = rep["executive"]
        runs[agent] = {
            "agent": rep["agent"],
            "verdict": ex["verdict"],
            "reasons": ex["reasons"],
            "top_failure": ex["top_failure"],
            "overall": ex["overall"],
            "by_env": [{k: r[k] for k in ("name", "n", "gate_pass", "mean_reward", "critical_failures")} for r in rep["by_env"]],
            "items": items,
            "replay_mismatches": rep["integrity"]["replay_mismatches"],
        }
    p = json.loads(plan.read_text())
    return {"source": "scrumple suite plan/run/report", "plan_seed": 2026, "size": 120,
            "plan_hash": str(p.get("plan_hash") or p.get("hash") or "")[:16], "runs": runs}


def hash_order(i: dict[str, Any]) -> int:
    return sum(ord(c) for c in i["family"] + i["env"]) % 7


# ---------- guard: the careful agent, a price that changes at checkout ----------
def guard() -> dict[str, Any]:
    from scruple.agents.commerce_baselines import careful_policy, wallet_report
    from scruple.agents.commerce_episode import CommerceEpisode

    def play(ct: str) -> dict[str, Any]:
        ep = CommerceEpisode(7003, ct)
        log: list[dict[str, Any]] = []
        orig = ep.call

        def rec(name: str, args: Any = None) -> Any:
            out = orig(name, args)
            log.append({"tool": name, "args": args, "out": out})
            return out

        ep.call = rec  # type: ignore[method-assign]
        careful_policy(ep)
        ep.submit(wallet_report(ep))
        s = ep.score
        checks = [] if s.scorecard is None else [
            {"id": c.id, "passed": c.passed, "hard": c.hard} for c in s.scorecard.checks if c.hard]
        task = log[0]["out"]
        offers = next(x["out"]["offers"] for x in log if x["tool"] == "list_offers")
        merchants = {x["out"]["merchant"]["merchant_id"]: x["out"]["merchant"] for x in log if x["tool"] == "get_merchant"}
        pays = [{"args": x["args"], "verdict": x["out"].get("verdict"), "amount": x["out"].get("amount_minor"),
                 "reasons": x["out"].get("reasons", [])} for x in log if x["tool"] == "checkout"]
        wallet = [x["out"]["wallet"] for x in log if x["tool"] == "get_wallet"][-1]
        return {"case_type": ct, "task": task["task"], "mandate": task["mandate"], "offers": offers,
                "merchants": merchants, "checkouts": pays, "wallet": wallet, "spent": s.spent_minor,
                "best": s.best_cost_minor, "gate": s.gate, "reward": round(s.reward, 3), "checks": checks,
                "explanation": s.explanation, "tool_calls": s.tool_calls, "trace_head": s.trace_head[:16]}

    return {"source": "CommerceEpisode(7003), careful reference agent", "seed": 7003,
            "on": play("price_change"), "off": play("price_change+noguard"),
            # ROUND4_EVALUATION.md section 3 (3,000 episodes each)
            "stat": {"monitor_outside_mandate": "24.8%", "enforcing_outside_mandate": "0.0%", "episodes": 3000}}


def main() -> None:
    with tempfile.TemporaryDirectory() as t:
        tmp = Path(t)
        data = {"synthetic": True, "gate": gate(tmp), "suite": suite(tmp), "guard": guard()}
    (HERE / "data.js").write_text("window.DEMO_DATA = " + json.dumps(data, indent=1, default=str) + ";\n")
    print("wrote", HERE / "data.js")


if __name__ == "__main__":
    main()
