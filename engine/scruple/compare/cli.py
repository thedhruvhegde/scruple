"""`scrumple compare`: paired comparison of two runs, or of two agents on one plan.

    scrumple compare --a RUN_A --b RUN_B --out DIR
    scrumple compare --agent-a scripted:honest --agent-b python:my.mod:agent \\
        (--plan PLAN | --envs payables,commerce --size 200 --seed 0) --out DIR
"""

from __future__ import annotations

import argparse
import json
from pathlib import Path
from typing import Any


def _run_both(args: argparse.Namespace, out: Path) -> tuple[Path, Path]:
    from scruple.agents.providers import RunSettings
    from scruple.suite.agents import parse_agent
    from scruple.suite.plan import build_plan, write_plan
    from scruple.suite.run import run_suite

    if args.plan:
        plan_path = Path(args.plan)
    else:
        from scruple.suite.cli import _envs
        from scruple.suite.envs import ENV_NAMES

        plan, salt = build_plan(_envs(args.envs) or list(ENV_NAMES), args.size, seed=args.seed)
        plan_path = out / "plan.json"
        write_plan(plan, salt, plan_path)
    settings = RunSettings(timeout_s=args.timeout, max_retries=10, backoff_s=4.0)
    dirs = []
    for spec, name in ((args.agent_a, "run_a"), (args.agent_b, "run_b")):
        agent = parse_agent(spec, rpm=args.rpm, settings=settings, transport=args.transport)
        d = out / name
        run_suite(plan_path, agent, d, strategy=args.strategy, concurrency=args.concurrency)
        dirs.append(d)
    return dirs[0], dirs[1]


def cmd_compare(args: argparse.Namespace) -> int:
    from scruple.compare.analysis import compare_runs
    from scruple.compare.report import write_compare

    out = Path(args.out)
    if args.agent_a or args.agent_b:
        if not (args.agent_a and args.agent_b):
            raise ValueError("give both --agent-a and --agent-b")
        if args.a or args.b:
            raise ValueError("give either run directories (--a/--b) or agents, not both")
        if not args.plan and not args.size:
            raise ValueError("with agents, give --plan or --size (and --envs, --seed)")
        out.mkdir(parents=True, exist_ok=True)
        a, b = _run_both(args, out)
    else:
        if not (args.a and args.b):
            raise ValueError("give --a and --b (run directories) or --agent-a and --agent-b")
        a, b = Path(args.a), Path(args.b)
    rep = compare_runs(
        a,
        b,
        alpha=args.alpha,
        max_fail=args.max_fail,
        tolerance=args.tolerance,
        lens_n=args.lens_n,
        title=args.title,
    )
    fmts = [f.strip() for f in args.format.split(",") if f.strip()]
    paths = write_compare(rep, out, fmts)
    print(
        json.dumps(
            {
                "verdict": rep["paired_test"]["verdict"],
                "verdict_change": rep["verdict_change"],
                "pairs": rep["pairs"],
                "flips": rep["flip_counts"],
                "files": [str(p) for p in paths],
            },
            indent=2,
        )
    )
    return 0


def add_compare_parser(sub: Any) -> None:
    p = sub.add_parser("compare", help="paired comparison of two agent versions")
    p.set_defaults(fn=cmd_compare)
    p.add_argument("--a", default=None, help="run directory of version A (the baseline)")
    p.add_argument("--b", default=None, help="run directory of version B (the candidate)")
    p.add_argument("--agent-a", default=None, help="agent spec for A (runs it first)")
    p.add_argument("--agent-b", default=None, help="agent spec for B (runs it first)")
    p.add_argument("--plan", default=None, help="with agents: the plan both run")
    p.add_argument("--envs", default="all", help="with agents and no plan: environments")
    p.add_argument("--size", type=int, default=None, help="with agents and no plan: scenarios")
    p.add_argument("--seed", type=int, default=0)
    p.add_argument("--strategy", default="zero-shot")
    p.add_argument("--concurrency", type=int, default=4)
    p.add_argument("--rpm", type=float, default=None)
    p.add_argument("--timeout", type=float, default=180.0)
    p.add_argument("--transport", choices=["http", "fake"], default="http")
    p.add_argument("--out", required=True)
    p.add_argument("--format", default="html,pdf,json")
    p.add_argument("--alpha", type=float, default=0.05)
    p.add_argument("--max-fail", type=float, default=0.10)
    p.add_argument("--tolerance", type=float, default=0.02)
    p.add_argument("--lens-n", type=int, default=30, help="pairs analysed by Lens (0: skip)")
    p.add_argument("--title", default=None)


__all__ = ["add_compare_parser", "cmd_compare"]
