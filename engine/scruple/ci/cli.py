"""`scruple ci ...`: the commands CI templates call. Exit codes: 0 pass, 1 gate
failed (block, or hold with fail_on_hold), 2 usage or input error."""

from __future__ import annotations

import argparse
import json
from pathlib import Path
from typing import Any

from scruple.ci.comment import render_comment
from scruple.ci.config import load_candidate, load_config
from scruple.ci.github import DEFAULT_API, GitHubClient, Transport, UrllibTransport, token_from_env
from scruple.ci.history import HistoryGate, HistorySection
from scruple.ci.runner import run_candidate
from scruple.ci.scorecard import Scorecard, load_scorecard
from scruple.ci.status import payload_for
from scruple.service import AgentGate


def make_transport() -> Transport:
    """Seam for tests: replaced with a fake so no test talks to GitHub."""
    return UrllibTransport()


def _card(path: str) -> Scorecard:
    return load_scorecard(Path(path).read_text())


def _client(args: argparse.Namespace) -> GitHubClient:
    import os

    api = args.api_url or os.environ.get("GITHUB_API_URL") or DEFAULT_API
    return GitHubClient(args.repo, token_from_env(), make_transport(), api)


def cmd_ci_run(args: argparse.Namespace) -> int:
    from scruple.ci.plans import apply_plan, plan_line, resolve_plan
    from scruple.ci.summary import append_job_summary

    cfg = load_config(args.config)
    if args.db:
        cfg = cfg.model_copy(update={"ci": cfg.ci.model_copy(update={"db": args.db})})
    ent = resolve_plan()
    applied = apply_plan(cfg, ent.limits, bool(args.history), bool(args.evidence))
    cfg = applied.cfg
    if ent.note:
        print(ent.note)
    if args.history and applied.run_history:
        base = cfg.history.model_dump() if cfg.history is not None else {}
        base.update(
            file=str(Path(args.history).resolve()),
            format=args.history_format or None,
            import_config=str(Path(args.history_config).resolve())
            if args.history_config
            else base.get("import_config"),
            label=args.history_label or base.get("label"),
        )
        cfg = cfg.model_copy(update={"history": HistorySection.model_validate(base)})
    cand_path = Path(args.candidate) if args.candidate else cfg.resolve(cfg.candidate.file)
    run = run_candidate(cfg, load_candidate(cand_path))
    out = Path(args.out) if args.out else cfg.resolve(cfg.ci.scorecard)
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(run.scorecard.to_json())
    card = run.scorecard
    print(f"scruple gate: {card.verdict.value.upper()} {card.rule_id}@v{card.version}")
    for d in card.decisions:
        print(f"  {d.decision_id} {d.stage.value:<7} {d.outcome.value:<14} {d.summary}")
    for r in card.regressions:
        print(f"  REGRESSION {r.kind}: {r.name}: {r.detail}")
    h = card.history
    if h is not None and card.synthetic_verdict is not None:
        tag = " [SYNTHETIC DATA]" if h.synthetic else ""
        print(f"  source synthetic held-out cases: {card.synthetic_verdict.value.upper()}")
        print(
            f"  source partner history{tag}: {h.verdict.upper()} ({h.backtest_verdict}; "
            f"{h.why}) {h.n_included} cases, {h.n_observed} observed, "
            f"{h.n_estimated} estimated"
        )
        for hr in h.by_reason:
            short = hr.verdict != "no change" and not hr.sufficient
            need = f", needs {hr.cases_needed or '?'} cases" if short else ""
            print(
                f"    {hr.reason:<24} {hr.verdict:<22} n={hr.n} "
                f"({hr.n_observed} obs, {hr.n_estimated} est){need}"
            )
    print(f"scorecard written to {out}")
    line = plan_line(ent.limits, applied.limited)
    if line:
        print(line)
    append_job_summary(card, line)
    _report_cases(run.gate, card)
    if applied.run_evidence:
        write_evidence(
            run.gate,
            card.rule_id,
            card.version,
            Path(args.evidence),
            history=card.history,
            fail_on_hold=cfg.ci.fail_on_hold,
        )
    return card.exit_code


def _report_cases(gate: AgentGate, card: Scorecard) -> None:
    """Meter the cases this run replayed (`ci_cases`) for the account key, if any.
    Fire-and-forget: a failure is logged by the reporter and never changes the run."""
    import logging
    import os
    import re
    import uuid

    from scruple.ci.plans import report_ci_cases
    from scruple.usage.meter import cases_of

    try:
        ran = {d.decision_id for d in card.decisions}  # this run's, not the db's history
        cases = sum(cases_of(r) for r in gate.decisions() if r.decision.decision_id in ran)
        run_id = os.environ.get("GITHUB_RUN_ID")
        attempt = os.environ.get("GITHUB_RUN_ATTEMPT", "1")
        tag = f"gh-{run_id}-{attempt}" if run_id else uuid.uuid4().hex
        key = re.sub(r"[^A-Za-z0-9._:@-]", "-", f"ci:{card.rule_id}:{card.version}:{tag}")
        report_ci_cases(cases, key[:200])
    except Exception:  # metering never changes a run's outcome
        logging.getLogger("scruple.accounts").debug("ci_cases not reported", exc_info=True)


def write_evidence(
    gate: AgentGate,
    rule_id: str,
    version: int,
    out_dir: Path,
    history: HistoryGate | None = None,
    fail_on_hold: bool = True,
    scorecard: Scorecard | None = None,
) -> Path:
    """Write the pack as JSON and PDF. `history` (or the history of `scorecard`, checked
    against the database's decisions) adds the partner-history source."""
    from scruple.ci.evidence import build_evidence_pack, history_from_scorecard
    from scruple.ci.evidence_pdf import render_pdf

    pack = build_evidence_pack(gate, rule_id, version, history, fail_on_hold)
    if scorecard is not None and history is None:
        found = history_from_scorecard(scorecard, pack)
        if found is not None:
            pack = build_evidence_pack(gate, rule_id, version, found, fail_on_hold)
    out_dir.mkdir(parents=True, exist_ok=True)
    stem = out_dir / f"evidence-{rule_id}-v{version}"
    stem.with_suffix(".json").write_text(pack.to_json())
    stem.with_suffix(".pdf").write_bytes(render_pdf(pack))
    print(f"evidence pack {pack.pack_sha256[:16]} written to {stem}.json and .pdf")
    return stem


def cmd_ci_evidence(args: argparse.Namespace) -> int:
    cfg = load_config(args.config) if args.config else None
    gate = AgentGate.open(args.db, config=None if cfg is None else cfg.gate)
    write_evidence(
        gate,
        args.rule_id,
        args.version,
        Path(args.out),
        fail_on_hold=True if cfg is None else cfg.ci.fail_on_hold,
        scorecard=_card(args.scorecard) if args.scorecard else None,
    )
    return 0


def cmd_ci_outputs(args: argparse.Namespace) -> int:
    from scruple.ci.summary import step_outputs

    print(step_outputs(_card(args.scorecard), args.scorecard), end="")
    return 0


def cmd_ci_init(args: argparse.Namespace) -> int:
    from scruple.ci.init import init_repo

    planned = init_repo(Path(args.dir), args.ref, args.force, args.dry_run)
    for f in planned:
        print(f"{'would ' if args.dry_run else ''}{f.action}: {f.path}")
        if args.dry_run and f.action != "skip (exists)":
            print(f.content)
    if not args.dry_run:
        print("next: commit these files and open a pull request; the gate runs on it")
    return 0


def cmd_ci_render(args: argparse.Namespace) -> int:
    md = render_comment(_card(args.scorecard))
    if args.out:
        Path(args.out).write_text(md)
    else:
        print(md, end="")
    return 0


def cmd_ci_comment(args: argparse.Namespace) -> int:
    action, cid = _client(args).upsert_pr_comment(args.pr, render_comment(_card(args.scorecard)))
    print(f"{action} comment {cid} on {args.repo}#{args.pr}")
    return 0


def cmd_ci_status(args: argparse.Namespace) -> int:
    """Print the status/check-run payload; with --post, send it to GitHub too.
    Exit code mirrors the gate, so the step can itself be the required check."""
    card = _card(args.scorecard)
    payload = payload_for(args.kind, card, args.sha, args.context, args.target_url)
    print(json.dumps(payload, indent=2, sort_keys=True))
    if args.post:
        if not args.repo:
            raise ValueError("--post needs --repo owner/name")
        gh = _client(args)
        if args.kind == "status":
            gh.create_status(args.sha, payload)
        else:
            gh.create_check_run(payload)
        print(f"posted {args.kind} {payload.get('state', payload.get('conclusion'))}")
    return card.exit_code if args.mirror_exit else 0


def add_ci_parser(sub: Any) -> None:
    """Attach `ci` and its subcommands to the top-level subparsers (additive)."""
    ci = sub.add_parser("ci", help="gate a candidate in CI and report the result")
    ci_sub = ci.add_subparsers(dest="ci_cmd", required=True)

    r = ci_sub.add_parser("run", help="evaluate the candidate and write a JSON scorecard")
    r.set_defaults(fn=cmd_ci_run)
    r.add_argument("--config", default="scruple.toml", help="path to scruple.toml")
    r.add_argument("--candidate", default=None, help="candidate rule JSON (overrides config)")
    r.add_argument("--out", default=None, help="scorecard path (overrides config)")
    r.add_argument("--db", default=None, help="SQLite path (default: in-memory)")
    r.add_argument("--evidence", default=None, help="also write an evidence pack to this dir")
    r.add_argument(
        "--history",
        default=None,
        help="also gate on the partner's history: a case store or an export file",
    )
    r.add_argument(
        "--history-format",
        default=None,
        choices=["store", "stripe", "adyen", "csv", "jsonl"],
        help="default: a case store, else from the file suffix",
    )
    r.add_argument("--history-config", default=None, help="ImportConfig JSON for csv / jsonl")
    r.add_argument("--history-label", default=None, help="dataset name on the scorecard")

    o = ci_sub.add_parser("outputs", help="print GitHub step outputs for a scorecard")
    o.set_defaults(fn=cmd_ci_outputs)
    o.add_argument("--scorecard", required=True)

    i = ci_sub.add_parser("init", help="add scruple.toml and the gate workflow to a repo")
    i.set_defaults(fn=cmd_ci_init)
    i.add_argument("--dir", default=".", help="repository root (default: here)")
    i.add_argument("--ref", default="main", help="action ref in the workflow (pin a SHA)")
    i.add_argument("--force", action="store_true", help="overwrite existing files")
    i.add_argument("--dry-run", action="store_true", help="print the files, write nothing")

    m = ci_sub.add_parser("render", help="render a scorecard as markdown")
    m.set_defaults(fn=cmd_ci_render)
    m.add_argument("--scorecard", required=True)
    m.add_argument("--out", default=None, help="write here instead of stdout")

    c = ci_sub.add_parser("comment", help="post or update the scorecard comment on a PR")
    c.set_defaults(fn=cmd_ci_comment)
    c.add_argument("--scorecard", required=True)
    c.add_argument("--repo", required=True, help="owner/name")
    c.add_argument("--pr", type=int, required=True)
    c.add_argument("--api-url", default=None, help="GitHub API base (default: env or public)")

    ev = ci_sub.add_parser("evidence", help="export the evidence pack (JSON and PDF)")
    ev.set_defaults(fn=cmd_ci_evidence)
    ev.add_argument("--db", required=True, help="SQLite database path")
    ev.add_argument("rule_id")
    ev.add_argument("version", type=int)
    ev.add_argument("--out", default=".", help="output directory")
    ev.add_argument(
        "--config", default=None, help="scruple.toml whose [gate] produced the decisions"
    )
    ev.add_argument(
        "--scorecard",
        default=None,
        help="the run's scorecard: adds its partner-history source (decisions must match)",
    )

    st = ci_sub.add_parser("status", help="emit a commit status or check-run payload")
    st.set_defaults(fn=cmd_ci_status)
    st.add_argument("--scorecard", required=True)
    st.add_argument("--sha", required=True, help="full commit sha being gated")
    st.add_argument("--kind", choices=["status", "check-run"], default="status")
    st.add_argument("--context", default="scruple/gate", help="status context / check name")
    st.add_argument("--target-url", default=None, help="link shown next to the check")
    st.add_argument("--post", action="store_true", help="send it to GitHub")
    st.add_argument("--repo", default=None, help="owner/name (needed with --post)")
    st.add_argument("--api-url", default=None)
    st.add_argument("--mirror-exit", action="store_true", help="exit 1 when the gate failed")
