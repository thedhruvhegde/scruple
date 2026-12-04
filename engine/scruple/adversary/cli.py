"""`scrumple adversary list | eval`: the adaptive counterparty policies."""

from __future__ import annotations

import argparse
import json
from pathlib import Path
from typing import Any


def cmd_adversary(args: argparse.Namespace) -> int:
    from scruple.adversary.policies import ADVERSARIES

    match args.adv_cmd:
        case "list":
            print(
                json.dumps(
                    [
                        {"name": k, "envs": list(mk().envs), "summary": mk().summary}
                        for k, mk in ADVERSARIES.items()
                    ],
                    indent=2,
                )
            )
            return 0
        case "eval":
            from scruple.adversary.evaluate import dumps, evaluate, markdown_table
            from scruple.finops.parallel import default_workers

            envs = [e.strip() for e in args.envs.split(",")] if args.envs else None
            res = evaluate(args.n, workers=args.workers or default_workers(), envs=envs)
            if args.out:
                Path(args.out).write_text(dumps(res))
            print(markdown_table(res), end="")
            return 0
    raise AssertionError(args.adv_cmd)  # pragma: no cover


def add_adversary_parser(sub: Any) -> None:
    p = sub.add_parser("adversary", help="adaptive adversaries: list them, evaluate the zoo")
    p.set_defaults(fn=cmd_adversary)
    ss = p.add_subparsers(dest="adv_cmd", required=True)
    ss.add_parser("list", help="the adversaries and the environments they apply to")
    e = ss.add_parser("eval", help="static vs adaptive against the scripted policy zoo")
    e.add_argument("--n", type=int, default=500, help="episodes per cell")
    e.add_argument("--envs", default=None, help="comma list (default: every supported env)")
    e.add_argument("--workers", type=int, default=None)
    e.add_argument("--out", default=None, help="write the JSON results here")


__all__ = ["add_adversary_parser", "cmd_adversary"]
