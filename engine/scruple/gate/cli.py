"""`scrumple gate ...`: the agent release gate from CI.

    scrumple gate ci --candidate RUN --baseline RUN [--format text|json|github]
                     [--on-hold fail|pass] [--alpha A] [--max-fail F] [--tolerance T]
                     [--summary FILE] [--comment-out FILE] [--report DIR]
    scrumple gate key                                  (is $SCRUMPLE_API_KEY good for it?)
    scrumple gate comment --body FILE --repo owner/name --pr N     (needs GITHUB_TOKEN)

Exit codes of `gate ci`: 0 RELEASE (or HOLD with --on-hold pass), 1 BLOCK (or HOLD with
--on-hold fail, the default), 2 bad input.

`gate ci` needs `$SCRUMPLE_API_KEY` on a paid plan, like `scrumple ci run`
(`scruple.ci.plans.resolve_plan`), and exits 2 without one. `gate key` makes the same
check alone, so CI can stop before it pays for an agent run.
"""

from __future__ import annotations

import argparse
from pathlib import Path
from typing import Any


def cmd_gate(args: argparse.Namespace) -> int:
    match args.gate_cmd:
        case "ci":
            return _ci(args)
        case "key":
            return _key()
        case "comment":
            return _comment(args)
    raise AssertionError(args.gate_cmd)  # pragma: no cover


def _key() -> int:
    """Exit 0 with the plan's name, or raise `PlanRequiredError` (exit 2)."""
    from scruple.ci.plans import resolve_plan

    ent = resolve_plan()
    print(f"scrumple gate: key accepted ({ent.limits.plan.value} plan)")
    if ent.note:
        print(ent.note)
    return 0


def _ci(args: argparse.Namespace) -> int:
    import sys

    from scruple.ci.plans import resolve_plan
    from scruple.gate.agent_ci import as_json, comment_markdown, decide, emit_github

    ent = resolve_plan()
    if ent.note:
        print(ent.note, file=sys.stderr)  # stdout may be JSON
    salt = Path(args.salt).read_text().strip() if args.salt else None
    dec = decide(
        Path(args.candidate),
        Path(args.baseline) if args.baseline else None,
        alpha=args.alpha,
        max_fail=args.max_fail,
        tolerance=args.tolerance,
        on_hold=args.on_hold,
        salt=salt,
    )
    if args.report:
        from scruple.suite.report import write_report

        write_report(dec["report"], Path(args.report), ["html", "pdf", "json"])
    match args.format:
        case "json":
            print(as_json(dec))
        case "github":
            for line in emit_github(
                dec,
                summary=Path(args.summary) if args.summary else None,
                comment_out=Path(args.comment_out or "scrumple-gate-comment.md"),
            ):
                print(line)
            print(f"scrumple gate: {dec['verdict']} (exit {dec['exit_code']})")
        case _:
            rep = dec["report"]
            o = rep["executive"]["overall"]
            print(f"scrumple gate: {dec['verdict']} (exit {dec['exit_code']})")
            for r in rep["executive"]["reasons"]:
                print(f"  {r}")
            print(f"  gate pass {o['gate_pass']}/{o['n']}, mean reward {o['mean_reward']:.3f}")
            if args.comment_out:
                Path(args.comment_out).write_text(comment_markdown(dec))
    return int(dec["exit_code"])


def _comment(args: argparse.Namespace) -> int:
    import os

    from scruple.ci.cli import make_transport
    from scruple.ci.github import DEFAULT_API, GitHubClient, token_from_env
    from scruple.gate.agent_ci import MARKER

    api = args.api_url or os.environ.get("GITHUB_API_URL") or DEFAULT_API
    gh = GitHubClient(args.repo, token_from_env(), make_transport(), api)
    action, cid = gh.upsert_pr_comment(args.pr, Path(args.body).read_text(), marker=MARKER)
    print(f"{action} comment {cid} on {args.repo}#{args.pr}")
    return 0


def add_gate_parser(sub: Any) -> None:
    p = sub.add_parser("gate", help="agent release gate: compare a candidate run with a baseline")
    p.set_defaults(fn=cmd_gate)
    gs = p.add_subparsers(dest="gate_cmd", required=True)
    c = gs.add_parser("ci", help="decide RELEASE / HOLD / BLOCK and report it to CI")
    c.add_argument("--candidate", required=True, help="suite run dir or `scrumple report` dir")
    c.add_argument("--baseline", default=None, help="baseline run dir on the same plan")
    c.add_argument("--format", choices=["text", "json", "github"], default="text")
    c.add_argument(
        "--on-hold",
        choices=["fail", "pass"],
        default="fail",
        help="exit code for HOLD (not enough evidence): fail (1, default) or pass (0)",
    )
    c.add_argument("--alpha", type=float, default=0.05)
    c.add_argument("--max-fail", type=float, default=0.10, help="largest acceptable failure rate")
    c.add_argument("--tolerance", type=float, default=0.02, help="reward regression tolerance")
    c.add_argument("--salt", default=None, help="plan salt file: reveal and check commitments")
    c.add_argument(
        "--summary", default=None, help="job summary file (default $GITHUB_STEP_SUMMARY)"
    )
    c.add_argument(
        "--comment-out",
        default=None,
        help="where to write the PR comment markdown (github format default: "
        "scrumple-gate-comment.md)",
    )
    c.add_argument("--report", default=None, help="also write the full suite report here")
    gs.add_parser("key", help="check that $SCRUMPLE_API_KEY is on a paid plan; run nothing")
    m = gs.add_parser("comment", help="post or update the gate comment on a pull request")
    m.add_argument("--body", required=True, help="markdown written by `gate ci`")
    m.add_argument("--repo", required=True, help="owner/name")
    m.add_argument("--pr", type=int, required=True)
    m.add_argument("--api-url", default=None)
    m.set_defaults(fn=cmd_gate)


__all__ = ["add_gate_parser", "cmd_gate"]
