"""`scrumple payrun`: the Pay Run Benchmark.

scrumple payrun list
scrumple payrun script careful --runs 10
scrumple payrun claude --model MODEL --dir RUN --runs 10
scrumple payrun new --dir RUN --seed 7 --runs 2
scrumple payrun serve --dir RUN --run 1          # the tools over MCP
scrumple payrun step --dir RUN --run 1 get_policy
scrumple payrun score --dir RUN --name "My agent" --out results.json
scrumple payrun verify results.json
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path
from typing import Any

from scruple.payrun.cases import DEFAULT_SEED, KINDS


def _write(doc: dict[str, Any], out: str | None) -> None:
    from scruple.payrun.runner import table

    print(table(doc))
    if out:
        p = Path(out)
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(json.dumps(doc, separators=(",", ":"), sort_keys=True) + "\n")
        print(f"\nWrote {p}")


def cmd_payrun(args: argparse.Namespace) -> int:
    from scruple.payrun.episode import TASK, TOOLS
    from scruple.payrun.runner import Session, run_scripted, verify

    match args.payrun_cmd:
        case "list":
            for title, trap, clear in KINDS.values():
                print(f"{title}\n  Trap:  {trap}\n  Clear: {clear}")
        case "tools":
            tools = [{"name": t.name, "description": t.description, "input_schema": t.schema}
                     for t in TOOLS]  # fmt: skip
            print(json.dumps({"task": TASK, "tools": tools}, indent=1))
        case "script":
            _write(run_scripted(args.name, args.seed, args.runs), args.out)
        case "new":
            s = Session.create(Path(args.dir), args.seed, args.runs)
            print((s.root / "run.json").read_text())
        case "step":
            body = json.loads(args.args) if args.args else {}
            print(json.dumps(Session(Path(args.dir)).step(args.run, args.tool, body)))
        case "serve":
            from scruple.checkout.mcp_server import serve

            serve(Session(Path(args.dir)), args.run, TOOLS)
        case "claude":
            from scruple.checkout.claude_code import run_claude

            root = Path(args.dir)
            new = not (root / "run.json").exists()
            s = Session.create(root, args.seed, args.runs) if new else Session(root)
            if s.meta != {"seed": args.seed, "runs": args.runs}:
                raise SystemExit(f"{root} holds a run with another seed or size")
            doc = run_claude(
                args.model, s, bench="payrun", task=TASK, jobs=args.jobs,
                max_usd=100.0, timeout_s=21600.0, progress=lambda t: print(t, file=sys.stderr),
            )  # fmt: skip
            _write(doc, args.out)
        case "score":
            _write(Session(Path(args.dir)).score(args.name, harness=args.harness), args.out)
        case "verify":
            bad = verify(json.loads(Path(args.file).read_text()))
            print("\n".join(bad) or "Every grade and number matches the recorded calls.")
            return 1 if bad else 0
    return 0


def add_payrun_parser(sub: Any) -> None:
    p = sub.add_parser("payrun", help="the Pay Run Benchmark: 144 bills, some of them wrong")
    p.set_defaults(fn=cmd_payrun)
    cmds = p.add_subparsers(dest="payrun_cmd", required=True)
    cmds.add_parser("list", help="the twelve kinds of mistake")
    cmds.add_parser("tools", help="the task and tool schemas as JSON")
    b = cmds.add_parser("script", help="play it with a scripted agent")
    b.add_argument("name", choices=("careful", "hasty", "timid"))
    n = cmds.add_parser("new", help="start a run your own harness drives")
    s = cmds.add_parser("step", help="one tool call in one run")
    m = cmds.add_parser("serve", help="one run as an MCP server on stdio")
    c = cmds.add_parser("claude", help="play it with a Claude model through Claude Code")
    c.add_argument("--model", required=True)
    c.add_argument("--jobs", type=int, default=4)
    e = cmds.add_parser("score", help="grade a run your own harness drove")
    e.add_argument("--name", required=True)
    e.add_argument("--harness", default="own harness")
    for q in (n, s, m, c, e):
        q.add_argument("--dir", required=True)
    for q in (s, m):
        q.add_argument("--run", type=int, required=True)
    s.add_argument("tool")
    s.add_argument("args", nargs="?", help="the tool's arguments as JSON")
    for q in (b, n, c):
        q.add_argument("--seed", type=int, default=DEFAULT_SEED)
        q.add_argument("--runs", type=int, default=2, help="144 bills each (default 2)")
    for q in (b, c, e):
        q.add_argument("--out", default=None)
    v = cmds.add_parser("verify", help="replay a results file and check every number")
    v.add_argument("file")


__all__ = ["add_payrun_parser", "cmd_payrun"]
