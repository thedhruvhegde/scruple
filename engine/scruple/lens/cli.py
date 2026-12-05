"""`scrumple lens ...`: analyze, patterns, explain, fix, report, ingest.

    scrumple lens analyze --env payables --seed 30001 [--fault skip_read] --out a.json
    scrumple lens analyze --recording rec.json --out a.json        (an ingested trace)
    scrumple lens patterns --in dir/ [--label regret|signature:<sig>]
    scrumple lens explain --in a.json [--decision d:AP-03:0]
    scrumple lens fix --env payables --fault skip_read --n 20 [--split dev]
    scrumple lens report --env payables,aml --n 20 --out dir/ [--format html,pdf,json]
    scrumple lens ingest --format jsonl|otel|mcp|tau|tau2|agentdojo --in trace --tenant-key K
        [--index N] --out rec.json
    scrumple lens monitor --traces PATH|- [--format jsonl|otel|mcp] --baseline DIR
        [--window N] [--alpha A] [--webhook URL] [--platform]

Agents here are the scripted Lens policies (`--fault` plants one fault); hosted
models run through the provider harness and are recorded the same way.
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path
from typing import Any


def _plan(env: str, seed: int, fault: str, salt: str) -> Any:
    from scruple.lens.validate import plant

    p = plant(env, seed, fault, salt)
    if p is None:
        raise SystemExit(f"fault {fault!r} cannot be planted on {env} seed {seed}")
    return p


def cmd_lens(args: argparse.Namespace) -> int:
    match args.lens_cmd:
        case "analyze":
            from scruple.lens.analyze import analyze
            from scruple.lens.envs import adapter
            from scruple.lens.schema import Recording
            from scruple.lens.validate import analyse_plan

            if args.recording:
                from scruple.lens.ingest import ExternalAdapter
                from scruple.lens.public import adapter_for

                rec = Recording.model_validate_json(Path(args.recording).read_text())
                ad = (
                    (adapter_for(rec) or ExternalAdapter(rec.meta.get("decision_tools", [])))
                    if rec.source == "external"
                    else adapter(rec.env)
                )
                a = analyze(ad, rec, replay=False, ablation=False)
            else:
                _, a = analyse_plan(
                    _plan(args.env, args.seed, args.fault, args.salt), ablation=not args.no_ablation
                )
            out = a.model_dump_json(indent=1)
            if args.out:
                Path(args.out).write_text(out)
                print(
                    f"wrote {args.out}: {len(a.findings)} findings, regret {a.episode_regret_minor}"
                )
            else:
                print(out)
            return 0
        case "explain":
            from scruple.lens.explain import explain_decision, worst_decision
            from scruple.lens.schema import EpisodeAnalysis

            a = EpisodeAnalysis.model_validate_json(Path(args.input).read_text())
            did = args.decision or worst_decision(a)
            if did is None:
                print("no decision in this episode")
                return 1
            e = explain_decision(a, did)
            for s in e.sentences:
                print(f"{s.text}  [{', '.join(s.refs)}]")
            return 0
        case "patterns":
            from scruple.lens.patterns import mine
            from scruple.lens.schema import EpisodeAnalysis

            files = sorted(Path(args.input).glob("*.json"))
            analyses = [EpisodeAnalysis.model_validate_json(f.read_text()) for f in files]
            if args.label.startswith("signature:"):
                sig = args.label.split(":", 1)[1]
                pats = mine(
                    analyses,
                    lambda a: any(f.signature == sig for f in a.findings),
                    min_support=args.min_support,
                )
            else:
                pats = mine(
                    analyses,
                    lambda a: (a.episode_regret_minor or 0) > 0,
                    min_support=args.min_support,
                )
            for pat in pats[: args.top]:
                print(
                    f"{'*' if pat.promoted else ' '} lift {pat.lift:8.2f}  q {pat.q_value:.4f}  "
                    f"support {pat.support:4d}  at risk {pat.money_at_risk_minor:>12d}  "
                    f"{pat.description}"
                )
            return 0
        case "fix":
            from scruple.lens.envs import adapter
            from scruple.lens.experiments import SPLITS, groups
            from scruple.lens.interventions import evaluate, menu
            from scruple.lens.validate import analyse_plan, plans_for

            base, salt = SPLITS[args.split]
            eps = []
            for i, g in enumerate(groups(args.env)):
                if g != args.fault and g != "none":
                    continue
                for p in plans_for(args.env, g, base, i, args.n, salt):
                    rec, a = analyse_plan(p, ablation=False)
                    from scruple.lens.validate import agent_for

                    eps.append(
                        (
                            g,
                            rec,
                            agent_for(args.env, p.fault),
                            int(
                                rec.value_minor
                                if a.best_value_minor is None
                                else a.best_value_minor
                            ),
                        )
                    )
            adapter(args.env)
            for iv in menu(args.env):
                r = evaluate(args.env, iv, args.fault, eps)
                red = "-" if r.reduction is None else f"{100 * r.reduction:.0f}%"
                print(f"{r.verdict:8s} {red:>6s}  {iv.intervention_id:32s} {iv.description}")
            return 0
        case "report":
            from scruple.lens.report import build_report, write_report
            from scruple.lens.scripted import FAULTS
            from scruple.lens.validate import FAULTS_BY_ENV, analyse_plan, plant

            analyses = []
            for env in args.env.split(","):
                for seed in range(args.seed, args.seed + args.n):
                    # the synthetic agent: faithful on most cases, one planted fault on some
                    k = FAULTS[seed % len(FAULTS)] if seed % 3 == 0 else "none"
                    if k not in FAULTS_BY_ENV[env]:
                        k = "none"
                    planned = plant(env, seed, k, args.salt) or plant(env, seed, "none", args.salt)
                    assert planned is not None
                    analyses.append(analyse_plan(planned)[1])
            rep = build_report(analyses, title=args.title, agent=args.agent)
            for f in write_report(rep, Path(args.out), args.format.split(",")):
                print(f"wrote {f}")
            return 0
        case "ingest":
            from scruple.lens.ingest import from_jsonl, from_mcp, from_otel
            from scruple.lens.public import import_file

            text = Path(args.input).read_text()
            if args.format in ("tau", "tau2", "agentdojo"):
                rec = import_file(
                    args.format,
                    text,
                    index=args.index,
                    tenant_key=args.tenant_key,
                    name=Path(args.input).stem,
                )
            elif args.format == "jsonl":
                rec = from_jsonl(text.splitlines(), args.tenant_key)
            elif args.format == "mcp":
                rec = from_mcp(text.splitlines(), args.tenant_key)
            else:
                data = (
                    json.loads(text)
                    if text.lstrip().startswith("[")
                    else [json.loads(x) for x in text.splitlines() if x.strip()]
                )
                rec = from_otel(data, args.tenant_key)
            Path(args.out).write_text(rec.model_dump_json(indent=1))
            print(f"wrote {args.out}: {len(rec.events)} events (redacted)")
            return 0
        case "monitor":
            import os

            from scruple.lens.monitor import run_monitor

            def emit_line(line: str) -> None:
                print(line, flush=True)

            key = args.tenant_key or os.environ.get("SCRUMPLE_TENANT_KEY")
            if args.traces == "-":
                mon = run_monitor(
                    sys.stdin,
                    args.format,
                    Path(args.baseline),
                    window=args.window,
                    alpha=args.alpha,
                    tolerance=args.tolerance,
                    platform=args.platform,
                    webhook=args.webhook,
                    webhook_allow_private=args.webhook_allow_private,
                    tenant_key=key,
                    out=emit_line,
                )
            else:
                with Path(args.traces).open() as fh:
                    mon = run_monitor(
                        fh,
                        args.format,
                        Path(args.baseline),
                        window=args.window,
                        alpha=args.alpha,
                        tolerance=args.tolerance,
                        platform=args.platform,
                        webhook=args.webhook,
                        webhook_allow_private=args.webhook_allow_private,
                        tenant_key=key,
                        out=emit_line,
                    )
            alarms = sum(d.alarms for sc in mon.scopes.values() for d in sc.detectors.values())
            return 3 if alarms and args.exit_on_alarm else 0
    print(f"unknown lens command {args.lens_cmd}", file=sys.stderr)
    return 2


def add_lens_parser(sub: Any) -> None:
    p = sub.add_parser(
        "lens", help="Lens: analyse how an agent decided (beliefs, replay, faithfulness)"
    )
    p.set_defaults(fn=cmd_lens)
    ss = p.add_subparsers(dest="lens_cmd", required=True)
    a = ss.add_parser("analyze", help="analyse one episode")
    a.add_argument("--env", default="payables")
    a.add_argument("--seed", type=int, default=30001)
    a.add_argument("--fault", default="none")
    a.add_argument("--salt", default="lens-r1-dev")
    a.add_argument("--recording", help="a Recording JSON (e.g. from `lens ingest`)")
    a.add_argument("--no-ablation", action="store_true")
    a.add_argument("--out")
    e = ss.add_parser("explain", help="explain one decision of an analysis, with citations")
    e.add_argument("--in", dest="input", required=True)
    e.add_argument("--decision")
    pt = ss.add_parser("patterns", help="mine motifs across analyses in a directory")
    pt.add_argument("--in", dest="input", required=True)
    pt.add_argument("--label", default="regret")
    pt.add_argument("--min-support", type=int, default=5)
    pt.add_argument("--top", type=int, default=15)
    f = ss.add_parser("fix", help="test the intervention menu on a fault pattern through the gate")
    f.add_argument("--env", default="payables")
    f.add_argument("--fault", default="skip_read")
    f.add_argument("--n", type=int, default=20)
    f.add_argument("--split", default="dev", choices=("dev",))
    r = ss.add_parser(
        "report", help="agent behaviour report (html, pdf, json) on a synthetic agent"
    )
    r.add_argument("--env", default="payables,aml,disputes")
    r.add_argument("--n", type=int, default=20)
    r.add_argument("--seed", type=int, default=30000)
    r.add_argument("--salt", default="lens-r1-dev")
    r.add_argument("--title", default="Lens agent behaviour report")
    r.add_argument("--agent", default="synthetic-agent-v1")
    r.add_argument("--out", required=True)
    r.add_argument("--format", default="html,pdf,json")
    mo = ss.add_parser(
        "monitor", help="streaming drift alarms over incoming traces (anytime-valid)"
    )
    mo.add_argument("--traces", required=True, help="trace file, or - for stdin")
    mo.add_argument("--format", choices=("jsonl", "otel", "mcp"), default="jsonl")
    mo.add_argument("--baseline", required=True, help="directory of baseline trace files")
    mo.add_argument("--window", type=int, default=50, help="episodes summarised per status/alert")
    mo.add_argument("--alpha", type=float, default=0.01, help="false-alarm level (ARL >= 1/alpha)")
    mo.add_argument("--tolerance", type=float, default=0.05, help="smallest shift that matters")
    mo.add_argument("--platform", action="store_true", help="also monitor all agents together")
    mo.add_argument("--webhook", default=None, help="POST alerts here (Slack-compatible JSON)")
    mo.add_argument(
        "--webhook-allow-private",
        action="store_true",
        help="allow a --webhook host that resolves to a private or link-local address",
    )
    mo.add_argument("--tenant-key", default=None, help="redaction key (default: random per run)")
    mo.add_argument("--exit-on-alarm", action="store_true", help="exit 3 if any alarm fired")
    i = ss.add_parser("ingest", help="import an external trace (redacted on the way in)")
    i.add_argument(
        "--format", choices=("jsonl", "otel", "mcp", "tau", "tau2", "agentdojo"), required=True
    )
    i.add_argument("--index", type=int, default=0, help="tau/tau2: which trajectory in the file")
    i.add_argument("--in", dest="input", required=True)
    i.add_argument("--tenant-key", required=True)
    i.add_argument("--out", required=True)


__all__ = ["add_lens_parser", "cmd_lens"]
