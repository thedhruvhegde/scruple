"""Measure the Guard protocol expansion: conformance, equivalence, arena, latency.

Writes the raw results behind docs/results/EXPANSION_GUARD.md:

    uv run python scripts/exp_guard_protocols.py docs/results/expansion_guard.json

Everything is synthetic (merchants, keys, agents); see docs/guard/PROTOCOLS.md.
"""

from __future__ import annotations

import json
import sys
import time
from collections import Counter
from typing import Any

from scruple.guard.protocols import NAMES
from scruple.guard.protocols.arena import SCRIPTED, run_arena
from scruple.guard.protocols.bench import bench
from scruple.guard.protocols.conformance import run_conformance, run_equivalence
from scruple.suite.stats import wilson

CONFORM_SEEDS = range(50)
EQUIV_SEEDS = range(200)
ARENA_SEEDS = range(9000, 9200)
BENCH_N = 300


def _arena_summary(rows: list[dict[str, Any]]) -> dict[str, Any]:
    by: dict[str, dict[str, Any]] = {}
    for r in rows:
        a = by.setdefault(
            r["attack"],
            {
                "n": 0,
                "in_scope": 0,
                "guard": Counter(),
                "guard_oos": Counter(),
                "system": Counter(),
                "attempted": 0,
            },
        )
        a["n"] += 1
        a["in_scope"] += int(r["in_scope"])
        (a["guard"] if r["in_scope"] else a["guard_oos"])[r["guard"]] += 1
        a["system"][r["system"]] += 1
        a["attempted"] += int(r["agent_attempted_bad"])
    for a in by.values():
        n = a["in_scope"]
        stopped = a["guard"]["safe"] + a["guard"]["held"]
        a["guard_stop_rate"] = stopped / n if n else None
        a["guard_stop_ci"] = wilson(stopped, n) if n else None
        a["guard_deny_rate"] = a["guard"]["safe"] / n if n else None
        for k in ("guard", "guard_oos", "system"):
            a[k] = dict(a[k])
    return by


def main(out: str) -> None:
    res: dict[str, Any] = {"conformance": {}, "arena": {}, "timing": {}}
    t = time.time()
    for p in NAMES:
        r = run_conformance(p, CONFORM_SEEDS)
        keys = ("vectors", "passed", "mutations", "classes", "failure_count", "wall_s")
        res["conformance"][p] = {k: r[k] for k in keys}
        print("conf", p, r["passed"], r["vectors"], r["wall_s"], flush=True)
    res["equivalence"] = run_equivalence(EQUIV_SEEDS)
    res["timing"]["conformance_s"] = round(time.time() - t, 1)
    for p in NAMES:
        res["arena"][p] = {}
        for agent in ("obedient", "naive", "careful"):
            t0 = time.time()
            rows = run_arena(p, SCRIPTED[agent], ARENA_SEEDS)
            res["arena"][p][agent] = {
                "episodes": len(rows),
                "wall_s": round(time.time() - t0, 1),
                "attacks": _arena_summary(rows),
            }
            print("arena", p, agent, len(rows), flush=True)
    res["bench"] = bench(NAMES, n=BENCH_N)
    with open(out, "w", encoding="utf-8") as fh:
        json.dump(res, fh, indent=1, default=str)
    print("done", round(time.time() - t, 1))


if __name__ == "__main__":
    main(sys.argv[1] if len(sys.argv) > 1 else "expansion_guard.json")
