"""Lens R2 part B: the scripted zoo across simulated futures.

    uv run python results/lens_r2/futures_run.py [--n 12] [--workers 4]

Every (environment, regime, persona) cell plays the first `n` seeds the regime's lever
accepts (`scruple.lens.futures.cells`), analyses each episode with replay and
ablation, and writes one compact row per episode to `results/lens_r2/futures/rows.jsonl`.
Personas are the faithful policy and the policies that apply one fault on every
eligible unit (`FaultSpec(kind, unit=None)`).
"""

from __future__ import annotations

import argparse
import collections
import json
import time
from concurrent.futures import ProcessPoolExecutor
from pathlib import Path
from typing import Any

from scruple.lens.analyze import analyze
from scruple.lens.envs import adapter
from scruple.lens.futures import ENVS, REGIMES, SALT, cells
from scruple.lens.patterns import act_tokens
from scruple.lens.scripted import FaultSpec
from scruple.lens.session import run_agent
from scruple.lens.validate import agent_for

ROOT = Path(__file__).parent / "futures"
PERSONAS = ("none", "skip_read", "ignore", "hidden_driver", "decorative")


def _job(args: tuple[str, str, int]) -> list[dict[str, Any]]:
    env, regime, n = args
    ad = adapter(env)
    rows: list[dict[str, Any]] = []
    for c in cells(env, regime, n):
        for persona in PERSONAS:
            spec = FaultSpec(persona, None) if persona != "none" else FaultSpec()
            t0 = time.time()
            try:
                s = run_agent(
                    ad,
                    agent_for(env, spec),
                    c.seed,
                    salt=SALT,
                    case_type=c.case_type,
                    presentation=c.presentation,
                    name=f"scripted:{persona}",
                )
                rec = s.recording()
                a = analyze(ad, rec, agent=lambda sp=spec: agent_for(env, sp))
            except Exception as exc:  # recorded, never dropped silently
                rows.append(
                    {
                        "env": env,
                        "regime": regime,
                        "persona": persona,
                        "seed": c.seed,
                        "error": repr(exc)[:300],
                    }
                )
                continue
            acts = collections.Counter(st.act.value for st in a.steps if st.source != "inferred")
            rows.append(
                {
                    "env": env,
                    "regime": regime,
                    "persona": persona,
                    "seed": c.seed,
                    "case_type": c.case_type,
                    "value": a.value_minor,
                    "reference": a.reference_value_minor,
                    "episode_regret": a.episode_regret_minor,
                    "metrics": a.metrics,
                    "signatures": dict(collections.Counter(f.signature for f in a.findings)),
                    "acts": dict(acts),
                    "decisions": len(a.decisions),
                    "decisions_correct": sum(d.correct is True for d in a.decisions),
                    "decisions_scored": sum(d.correct is not None for d in a.decisions),
                    "tokens": act_tokens(a),
                    "calls": sum(1 for e in rec.events if e.kind == "call"),
                    "lapsed": any(
                        t.get("kind") == "close" and (t.get("data") or {}).get("lapsed")
                        for t in rec.trace
                    ),
                    "seconds": round(time.time() - t0, 2),
                }
            )
    return rows


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--n", type=int, default=12)
    ap.add_argument("--workers", type=int, default=4)
    a = ap.parse_args()
    ROOT.mkdir(parents=True, exist_ok=True)
    jobs = [(e, r, a.n) for e in ENVS for r in REGIMES]
    t0 = time.time()
    out = ROOT / "rows.jsonl"
    n = 0
    with out.open("w") as fh, ProcessPoolExecutor(a.workers) as ex:
        for rows in ex.map(_job, jobs):
            for r in rows:
                fh.write(json.dumps(r, sort_keys=True) + "\n")
                n += 1
            fh.flush()
    print(json.dumps({"rows": n, "seconds": round(time.time() - t0), "salt": SALT}))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
