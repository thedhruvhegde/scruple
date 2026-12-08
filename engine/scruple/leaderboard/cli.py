"""`scrumple leaderboard build` and `scrumple badge`.

scrumple leaderboard build --out DIR [--results engine/results]
scrumple badge --verdict RELEASE --score 0.93 --date 2026-12-08 --out badge.svg
"""

from __future__ import annotations

import argparse
import json
from pathlib import Path
from typing import Any

DEFAULT_RESULTS = Path(__file__).resolve().parents[2] / "results"


def cmd_build(args: argparse.Namespace) -> int:
    from scruple.leaderboard.build import build, write

    root = Path(args.results)
    if not root.is_dir():
        raise ValueError(f"no results directory at {root}")
    doc = build(root)
    p = write(doc, Path(args.out))
    print(json.dumps({"file": str(p), "counts": doc["counts"]}, indent=2))
    return 0


def cmd_badge(args: argparse.Namespace) -> int:
    from scruple.leaderboard.badge import render_badge

    svg = render_badge(args.verdict, args.score, args.date, label=args.label)
    out = Path(args.out)
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(svg)
    print(str(out))
    return 0


def add_leaderboard_parsers(sub: Any) -> None:
    lb = sub.add_parser("leaderboard", help="the public finance-agent leaderboard")
    lsub = lb.add_subparsers(dest="leaderboard_cmd", required=True)
    b = lsub.add_parser("build", help="compile leaderboard.json from committed result files")
    b.add_argument("--out", required=True, help="directory for leaderboard.json")
    b.add_argument(
        "--results", default=str(DEFAULT_RESULTS), help="engine results directory (read only)"
    )
    b.set_defaults(fn=cmd_build)

    bd = sub.add_parser("badge", help='render the "Scrumple-tested" SVG badge')
    bd.add_argument("--verdict", required=True, choices=["RELEASE", "HOLD", "BLOCK"])
    bd.add_argument("--score", required=True, type=float, help="score in [0, 1]")
    bd.add_argument("--date", required=True, help="test date, YYYY-MM-DD")
    bd.add_argument("--label", default="Scrumple-tested")
    bd.add_argument("--out", required=True, help="output .svg path")
    bd.set_defaults(fn=cmd_badge)
