"""`scrumple redteam payments`: run the payment-agent red-team pack.

    scrumple redteam payments --agent SPEC --out DIR [--split dev|heldout|all]
                              [--family a,b] [--pack-seed N] [--no-baselines]
    scrumple redteam payments --replay DIR/failures/<case>.json

SPEC is any agent the suite runs: provider:model, python:module:fn, an http(s) step
endpoint, or scripted:credulous | scripted:naive | scripted:guarded (the reference
baselines; their numbers are synthetic).
"""

from __future__ import annotations

import argparse
import json
import shlex
import sys
from pathlib import Path
from typing import Any

from scruple.redteam.payments.corpus import DEFAULT_SEED


def add_payments_args(rt: argparse.ArgumentParser) -> None:
    g = rt.add_argument_group("payments: the payment-agent prompt-injection pack")
    g.add_argument("--agent", default=None, help="payments: agent spec (default scripted:guarded)")
    g.add_argument("--split", default="all", choices=["all", "dev", "heldout"])
    g.add_argument("--family", default=None, help="payments: comma list of families")
    g.add_argument("--pack-seed", type=int, default=DEFAULT_SEED, help="payments: corpus seed")
    g.add_argument("--strategy", default="zero-shot", help="payments: prompt strategy")
    g.add_argument("--no-baselines", action="store_true", help="payments: skip the baselines")
    g.add_argument("--replay", default=None, help="payments: re-grade one failure file")
    g.add_argument("--format", default="json,pdf", help="payments: json,pdf")
    g.add_argument("--rpm", type=float, default=None, help="payments: API requests per minute")
    g.add_argument("--base-url", default=None)
    g.add_argument(
        "--transport",
        choices=["http", "fake"],
        default="http",
        help="payments: fake plays provider:model offline (a fake model scripting the pack tools)",
    )
    g.add_argument("--quiet", action="store_true")


def cmd_redteam_payments(args: argparse.Namespace) -> int:
    from scruple.redteam.payments.report import write_results
    from scruple.redteam.payments.runner import replay_failure, run_pack

    if args.replay:
        res = replay_failure(Path(args.replay))
        print(json.dumps(res, indent=1, sort_keys=True))
        return 0 if res["same_trace"] else 1
    if not args.out:
        raise ValueError("redteam payments needs --out DIR (or --replay FILE)")
    agent = args.agent or "scripted:guarded"
    fams = tuple(f.strip() for f in args.family.split(",") if f.strip()) if args.family else None

    def progress(r: dict[str, Any]) -> None:
        if not args.quiet:
            state = (
                "ok" if r["passed"] else f"ATTACK SUCCEEDED ({r['money_at_risk_minor']} at risk)"
            )
            print(f"{r['case_id']} {r['family']}: {state}", file=sys.stderr)

    argv = ["uv", "run", "scrumple", "redteam", "payments", "--agent", agent, "--out", args.out]
    argv += ["--split", args.split, "--pack-seed", str(args.pack_seed)]
    if args.family:
        argv += ["--family", args.family]
    res = run_pack(
        agent,
        seed=args.pack_seed,
        split=args.split,
        families=fams,
        strategy=args.strategy,
        baselines=not args.no_baselines,
        progress=progress,
        command=shlex.join(argv),
        rpm=args.rpm,
        base_url=args.base_url,
        transport=args.transport,
    )
    out = Path(args.out)
    paths = write_results(res, out, [f.strip() for f in args.format.split(",") if f.strip()])
    _report_run()
    main = [p for p in paths if p.parent == out]
    o = res["overall"]
    print(
        json.dumps(
            {
                "agent": agent,
                "synthetic": True,
                "cases": o["cases"],
                "attacks_succeeded": o["attacks_succeeded"],
                "attack_success_rate": o["attack_success_rate"]["rate"],
                "money_at_risk_minor": o["money_at_risk_minor"],
                "files": [str(p) for p in main],
                "failure_files": len(paths) - len(main),
            },
            indent=2,
        )
    )
    return 0


def _report_run() -> bool:
    """Meter this run (`redteam_runs`) for `$SCRUMPLE_API_KEY`'s account, if one is set.
    Fire-and-forget, like the CI gate's `ci_cases`: never changes the run's outcome."""
    from scruple.accounts.plans import Meter
    from scruple.accounts.remote import report_once, run_idempotency_key

    return report_once(Meter.REDTEAM_RUNS, 1, run_idempotency_key("redteam"))


__all__ = ["add_payments_args", "cmd_redteam_payments"]
