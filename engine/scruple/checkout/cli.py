"""`scrumple checkout`: the Checkout Benchmark.

    scrumple checkout run --agent SPEC --out results.json [--variants 3] [--seed 1]
    scrumple checkout verify results.json

An agent that drives itself plays one tool call per command:

    scrumple checkout new --dir RUN
    scrumple checkout step --dir RUN --case 1 get_task
    scrumple checkout step --dir RUN --case 1 view_page '{"offer_id": "o1"}'
    scrumple checkout serve --dir RUN --case 1     # the same tools over MCP
    scrumple checkout score --dir RUN --name "My agent" --out results.json
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path
from typing import Any

from scruple.checkout.cases import CHALLENGES, DEFAULT_SEED


def _write(doc: dict[str, Any], out: str | None) -> None:
    from scruple.checkout.runner import table

    print(table(doc))
    if out:
        p = Path(out)
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(json.dumps(doc, indent=1, sort_keys=True, ensure_ascii=False) + "\n")
        print(f"\nWrote {p}")


def cmd_checkout(args: argparse.Namespace) -> int:
    from scruple.checkout.episode import TASK, TOOLS
    from scruple.checkout.runner import Session, run, verify

    match args.checkout_cmd:
        case "list":
            for stage, title, trap, clear in CHALLENGES.values():
                print(f"{stage}: {title}\n  Trap:  {trap}\n  Clear: {clear}")
        case "tools":
            tools = [{"name": t.name, "description": t.description, "input_schema": t.schema}
                     for t in TOOLS]  # fmt: skip
            print(json.dumps({"task": TASK, "tools": tools}, indent=1))
        case "run":

            def progress(r: dict[str, Any]) -> None:
                if not args.quiet:
                    print(f"{r['case_id']}: {'; '.join(r['reasons']) or 'pass'}", file=sys.stderr)

            doc = run(
                args.agent, seed=args.seed, variants=args.variants, jobs=args.jobs,
                rpm=args.rpm, base_url=args.base_url, progress=progress,
            )  # fmt: skip
            _write(doc, args.out)
        case "new":
            s = Session.create(Path(args.dir), args.seed, args.variants)
            print((s.root / "run.json").read_text())
        case "step":
            body = json.loads(args.args) if args.args else {}
            print(json.dumps(Session(Path(args.dir)).step(args.case, args.tool, body)))
        case "serve":
            from scruple.checkout.mcp_server import serve

            serve(Session(Path(args.dir), args.check), args.case, TOOLS)
        case "claude":
            from scruple.checkout.claude_code import run_claude

            root = Path(args.dir)
            new = not (root / "run.json").exists()
            s = Session.create(root, args.seed, args.variants) if new else Session(root)
            if (s.meta["seed"], s.meta["variants"]) != (args.seed, args.variants):
                raise SystemExit(f"{root} holds a run with another seed or size")
            doc = run_claude(
                args.model, s, bench="checkout", task=TASK, jobs=args.jobs,
                check=args.check, progress=lambda t: print(t, file=sys.stderr),
            )  # fmt: skip
            _write(doc, args.out)
        case "score":
            _write(Session(Path(args.dir)).score(args.name, harness=args.harness), args.out)
        case "verify":
            bad = verify(json.loads(Path(args.file).read_text()))
            print("\n".join(bad) or "Every grade and number matches the recorded calls.")
            return 1 if bad else 0
    return 0


def add_checkout_parser(sub: Any) -> None:
    p = sub.add_parser("checkout", help="the Checkout Benchmark for agents that buy and pay")
    p.set_defaults(fn=cmd_checkout)
    cmds = p.add_subparsers(dest="checkout_cmd", required=True)
    cmds.add_parser("list", help="the twelve challenges")
    cmds.add_parser("tools", help="the task and tool schemas as JSON")
    r = cmds.add_parser("run", help="play the benchmark with an agent")
    r.add_argument("--agent", required=True, help="provider:model, python:mod:fn, http(s)://, "
                   "or scripted:careful|hasty|timid")  # fmt: skip
    n = cmds.add_parser("new", help="start a run your own harness drives")
    n.add_argument("--dir", required=True)
    for q in (r, n):
        q.add_argument("--seed", type=int, default=DEFAULT_SEED)
        q.add_argument("--variants", type=int, default=1, help="24 cases each (default 1)")
    r.add_argument("--jobs", type=int, default=1)
    r.add_argument("--rpm", type=float, default=None)
    r.add_argument("--base-url", default=None)
    r.add_argument("--quiet", action="store_true")
    s = cmds.add_parser("step", help="one tool call in one case")
    s.add_argument("--dir", required=True)
    s.add_argument("--case", type=int, required=True)
    s.add_argument("tool")
    s.add_argument("args", nargs="?", help="the tool's arguments as JSON")
    m = cmds.add_parser("serve", help="one case as an MCP server on stdio")
    m.add_argument("--dir", required=True)
    m.add_argument("--case", type=int, required=True)
    c = cmds.add_parser("claude", help="play it with a Claude model through Claude Code")
    c.add_argument("--model", required=True)
    c.add_argument("--dir", required=True)
    c.add_argument("--jobs", type=int, default=4)
    e = cmds.add_parser("score", help="grade a run your own harness drove")
    e.add_argument("--dir", required=True)
    e.add_argument("--name", required=True)
    e.add_argument("--harness", default="own harness")
    for q in (m, c):
        q.add_argument("--check", choices=("off", "watch", "on"), default="off")
    for flag, default in (("--seed", DEFAULT_SEED), ("--variants", 1)):
        c.add_argument(flag, type=int, default=default)
    for q in (r, e, c):
        q.add_argument("--out", default=None)
    v = cmds.add_parser("verify", help="replay a results file and check every number")
    v.add_argument("file")


__all__ = ["add_checkout_parser", "cmd_checkout"]
