"""`scrumple report --agent ...` and `scrumple evidence-pack ...`.

    scrumple report --agent SPEC --out DIR [--envs a,b|all] [--size N] [--seed S] [--lens]
                    [--baseline SPEC] [--per-env K] [--strategy S] [--format html,pdf,json]
    scrumple evidence-pack --run DIR [--baseline DIR] [--approver NAME] --out DIR
                    [--purpose TEXT] [--dispositions FILE]
    scrumple evidence-pack --verify DIR/evidence_pack.json [--run DIR]

`report` keeps its older form, `scrumple report DECISION_ID` (the gate's evidence
report for one decision), when `--agent` is not given.
"""

from __future__ import annotations

import argparse
import json
import shlex
import sys
from pathlib import Path
from typing import Any


def _envs(text: str | None) -> list[str] | None:
    from scruple.suite.cli import _envs as parse

    return parse(text)


def cmd_agent_report(args: argparse.Namespace) -> int:
    from scruple.reports.agent_report import run_agent_report

    if not args.out:
        raise ValueError("--agent needs --out DIR")

    def progress(rec: Any) -> None:
        if args.quiet:
            return
        o = rec.outcome
        print(
            f"{rec.item.scenario_id} {rec.item.env}: {rec.play.stop}, "
            f"gate {'pass' if o.gate else 'FAIL ' + ','.join(o.hard_failures)}",
            file=sys.stderr,
        )

    argv = ["uv", "run", "scrumple", "report", "--agent", args.agent, "--out", args.out]
    if args.envs:
        argv += ["--envs", args.envs]
    argv += ["--size", str(args.size), "--seed", str(args.seed)]
    if args.lens:
        argv.append("--lens")
    if args.baseline:
        argv += ["--baseline", args.baseline]
    if args.per_env is not None:
        argv += ["--per-env", str(args.per_env)]
    rep, paths = run_agent_report(
        args.agent,
        Path(args.out),
        envs=_envs(args.envs),
        size=args.size,
        seed=args.seed,
        mix=args.difficulty_mix,
        lens=args.lens,
        baseline=args.baseline,
        strategy=args.strategy,
        per_env=args.per_env,
        concurrency=args.concurrency,
        rpm=args.rpm,
        transport=args.transport,
        base_url=args.base_url,
        alpha=args.alpha,
        max_fail=args.max_fail,
        tolerance=args.tolerance,
        lens_max=args.lens_max,
        title=args.title,
        formats=[f.strip() for f in args.format.split(",") if f.strip()],
        progress=progress,
        command=shlex.join(argv),
    )
    lens = rep["lens"]
    print(
        json.dumps(
            {
                "verdict": rep["verdict"],
                "graded": rep["suite"]["graded"],
                "lens_episodes": None if lens is None else lens.get("analysed"),
                "files": [str(p) for p in paths],
            },
            indent=2,
        )
    )
    return 0


def add_agent_report_args(rp: argparse.ArgumentParser) -> None:
    g = rp.add_argument_group("agent report (with --agent)")
    g.add_argument(
        "--agent",
        default=None,
        help="provider:model | python:module:fn | scripted:policy | http(s)://endpoint",
    )
    g.add_argument("--out", default=None, help="output directory (resumable)")
    g.add_argument("--envs", default=None, help="comma list or all (default all)")
    g.add_argument("--size", type=int, default=60, help="scenarios in the bank (default 60)")
    g.add_argument("--seed", type=int, default=2026, help="plan seed (same seed, same bank)")
    g.add_argument("--difficulty-mix", default="easy:0.3,medium:0.4,hard:0.3")
    g.add_argument("--lens", action="store_true", help="add the Lens behaviour analysis")
    g.add_argument("--lens-max", type=int, default=60, help="episodes Lens analyses at most")
    g.add_argument("--baseline", default=None, help="a baseline agent spec run on the same bank")
    g.add_argument("--strategy", default="zero-shot")
    g.add_argument("--per-env", type=int, default=None, help="first K scenarios per env")
    g.add_argument("--concurrency", type=int, default=4, help="local agents only")
    g.add_argument("--rpm", type=float, default=None, help="API agents: requests per minute")
    g.add_argument("--base-url", default=None)
    g.add_argument("--transport", choices=["http", "fake"], default="http")
    g.add_argument("--alpha", type=float, default=0.05)
    g.add_argument("--max-fail", type=float, default=0.10)
    g.add_argument("--tolerance", type=float, default=0.02)
    g.add_argument("--title", default=None)
    g.add_argument("--format", default="html,pdf,json")
    g.add_argument("--quiet", action="store_true")


def cmd_evidence_pack(args: argparse.Namespace) -> int:
    from scruple.reports.evidence_pack import (
        build_evidence_pack,
        verify_evidence_pack,
        write_evidence_pack,
    )

    if args.verify:
        res = verify_evidence_pack(Path(args.verify), run=Path(args.run) if args.run else None)
        print(json.dumps(res, indent=2))
        return 0 if res["ok"] else 1
    if not args.run or not args.out:
        raise ValueError("evidence-pack needs --run DIR and --out DIR (or --verify PACK)")
    pack = build_evidence_pack(
        Path(args.run),
        baseline=Path(args.baseline) if args.baseline else None,
        approver=args.approver,
        purpose=args.purpose,
        dispositions=Path(args.dispositions) if args.dispositions else None,
        salt_file=Path(args.salt) if args.salt else None,
        out=Path(args.out),
    )
    paths = write_evidence_pack(
        pack, Path(args.out), [f.strip() for f in args.format.split(",") if f.strip()]
    )
    print(
        json.dumps(
            {
                "verdict": pack["outcomes"]["verdict"],
                "audit_head": pack["audit_trail"]["head"],
                "pack_sha256": pack["pack_sha256"],
                "verify": pack["verification"]["command"],
                "files": [str(p) for p in paths],
            },
            indent=2,
        )
    )
    return 0


def add_evidence_pack_parser(sub: Any) -> None:
    p = sub.add_parser(
        "evidence-pack",
        help="model-risk / third-party-risk documentation from a suite or report run",
    )
    p.set_defaults(fn=cmd_evidence_pack)
    p.add_argument("--run", default=None, help="a suite run dir, or a `scrumple report` dir")
    p.add_argument("--baseline", default=None, help="a baseline run dir on the same plan")
    p.add_argument("--approver", default=None, help="name recorded in the change-control log")
    p.add_argument("--purpose", default=None, help="intended use of the system under test")
    p.add_argument(
        "--dispositions",
        default=None,
        help="JSON or YAML: failure category or scenario id -> {disposition, rationale, owner}",
    )
    p.add_argument("--salt", default=None, help="plan salt file (default: next to the plan)")
    p.add_argument("--out", default=None)
    p.add_argument("--format", default="html,pdf,json")
    p.add_argument("--verify", default=None, help="verify an evidence_pack.json and exit")


__all__ = [
    "add_agent_report_args",
    "add_evidence_pack_parser",
    "cmd_agent_report",
    "cmd_evidence_pack",
]
