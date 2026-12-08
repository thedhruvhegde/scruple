"""`scrumple controls | evidence | bank`: control mappings, evidence pack v2, sponsor-bank
program view.

- `controls list|map|gaps`: the versioned control library, the artefact map, and the
  gap analysis (covered / partial / customer), optionally against a built pack.
- `evidence build|verify|diff`: build pack v2 from a suite run, verify a bundle (the
  standalone verifier, plus regrading from the run directory with `--run`), and diff two
  packs.
- `bank program add|add-agent|file|monitor|status|attest|verify`: the tenant's program
  log (`--dir` or `$SCRUPLE_BANK_DIR`; tenant from `--tenant` or `$SCRUPLE_TENANT`).
"""

from __future__ import annotations

import argparse
import json
import os
import secrets
import sys
from datetime import UTC, date, datetime
from pathlib import Path
from typing import Any

FORMAT_CHOICES = ("json", "markdown", "text")
BUNDLE_FORMATS = ("json", "pdf", "csv", "zip")  # scruple.bank.bundle.FORMATS


def _print(obj: Any) -> None:
    print(json.dumps(obj, indent=2, sort_keys=True, default=str))


def _frameworks(args: argparse.Namespace) -> list[str] | None:
    return list(args.framework) if args.framework else None


def _load_json(path: Path) -> Any:
    return json.loads(path.read_text(encoding="utf-8"))


def _load_pack(path: Path) -> dict[str, Any]:
    """A pack from evidence_pack.json, a bundle directory or a bundle zip."""
    from scruple.bank.verify import _read_files

    if path.is_file() and path.suffix == ".json":
        pack = _load_json(path)
    else:
        files = _read_files(path)
        if "evidence_pack.json" not in files:
            raise ValueError(f"{path} holds no evidence_pack.json")
        pack = json.loads(files["evidence_pack.json"].decode("utf-8"))
    if not isinstance(pack, dict):
        raise ValueError(f"{path} is not an evidence pack")
    return pack


# --- controls ---------------------------------------------------------------------------------


def cmd_controls(args: argparse.Namespace) -> int:
    from scruple.bank.controls import (
        artefact_map,
        gap_analysis,
        load_library,
        render_framework_md,
        render_markdown,
    )

    lib = load_library()
    fids = _frameworks(args) or list(lib.framework_ids)
    for f in fids:
        lib.framework(f)
    match args.controls_cmd:
        case "list":
            ctrls = [c for c in lib.controls if c.framework in fids]
            if args.format == "json":
                _print(
                    {
                        "library": {
                            "id": lib.library_id,
                            "version": lib.version,
                            "as_of": lib.as_of,
                            "sha256": lib.digest,
                        },
                        "frameworks": [lib.framework(f).model_dump(mode="json") for f in fids],
                        "controls": [c.model_dump(mode="json") for c in ctrls],
                    }
                )
            elif args.format == "markdown":
                print("\n".join(render_framework_md(lib, f) for f in fids))
            else:
                print(f"{lib.library_id} {lib.version} ({len(ctrls)} controls)")
                for c in ctrls:
                    print(f"{c.id:<24} {c.coverage:<9} {c.framework:<14} {c.ref}: {c.title}")
            return 0
        case "map":
            rows = [r for r in artefact_map(lib) if set(r["frameworks"]) & set(fids)]
            if args.out:
                out = Path(args.out)
                out.mkdir(parents=True, exist_ok=True)
                docs = render_markdown(lib)
                for name, text in sorted(docs.items()):
                    (out / name).write_text(text, encoding="utf-8")
                _print({"written": sorted(docs), "out": str(out)})
            elif args.format == "json":
                _print({"library_version": lib.version, "artefacts": rows})
            elif args.format == "markdown":
                print(render_markdown(lib)["README.md"])
            else:
                for r in rows:
                    where = r["pack_path"] or r["module"] or r["file"]
                    print(f"{r['artefact']:<28} {r['kind']:<5} {where}")
                    print(f"    controls: {', '.join(r['controls'])}")
            return 0
        case "gaps":
            pack = _load_pack(Path(args.pack)) if args.pack else None
            gaps = gap_analysis(lib, frameworks=fids, pack=pack)
            if args.format == "json":
                _print(gaps)
            else:
                md = args.format == "markdown"
                if md:
                    print(
                        "| framework | controls | covered | partial | customer | evidence share |"
                    )
                    print("|---|---:|---:|---:|---:|---:|")
                for s in gaps["summary"]:
                    cells = (
                        s["framework"],
                        s["controls"],
                        s["covered"],
                        s["partial"],
                        s["customer"],
                        f"{s['evidence_share']:.2f}",
                    )
                    if md:
                        print("| " + " | ".join(str(x) for x in cells) + " |")
                    else:
                        print(
                            "{:<14} {:>4} controls  covered {:>3}  partial {:>3}  customer {:>3}"
                            "  evidence share {}".format(*cells)
                        )
                missing = [r for r in gaps["controls"] if r["evidence_missing"]]
                if missing:
                    print(f"\n{len(missing)} controls lack pack evidence:")
                    for r in missing:
                        print(f"  {r['control_id']}: {', '.join(r['evidence_missing'])}")
                print(f"\n{gaps['legend']['evidence_share']}")
            return 0
    raise AssertionError(args.controls_cmd)  # pragma: no cover


# --- evidence ---------------------------------------------------------------------------------


def _history(args: argparse.Namespace, as_of: str) -> dict[str, Any] | None:
    if not args.history:
        return None
    from scruple.bank.privacy import load_history_config, privacy_section

    if not args.history_config:
        raise ValueError("--history needs --history-config")
    cfg = load_history_config(Path(args.history_config))
    env_key = os.environ.get(args.key_env)
    key = env_key.encode("utf-8") if env_key else secrets.token_bytes(32)
    return privacy_section(
        Path(args.history).read_bytes(),
        cfg,
        key=key,
        persistent_key=bool(env_key),
        as_of=as_of,
        attested_by=args.attested_by,
    )


def _plain(x: Any) -> Any:
    return json.loads(json.dumps(x, sort_keys=True, default=str))


def recompute_release(
    pack: dict[str, Any], run_dir: Path, baseline: Path | None
) -> tuple[list[str], list[str]]:
    """Recompute the release test and the sensitivity grid with Scrumple (the parts the
    standalone verifier cannot recompute). Returns (problems, notes)."""
    from scruple.bank.pack import sensitivity_section
    from scruple.reports.evidence_pack import _plan_path, resolve_run
    from scruple.suite.plan import load_plan
    from scruple.suite.report import _load, build_report

    has_base = any(r.get("baseline") for r in pack.get("scenarios", []))
    if has_base and baseline is None:
        return [], ["release test not recomputed: the pack has a baseline; pass --baseline"]
    if not has_base and baseline is not None:
        return ["--baseline given but the pack was built without one"], []
    built = [e for e in pack["audit_trail"]["entries"] if e["type"] == "report.built"]
    if len(built) != 1:
        return ["the audit trail has no single report.built entry"], []
    a, m, t = (built[0]["data"][k] for k in ("alpha", "max_fail", "tolerance"))
    meta, recs = _load(run_dir)
    plan_path = _plan_path(run_dir, meta)
    sp = plan_path.with_suffix(".salt")
    salt = sp.read_text().strip() if sp.exists() else None
    base_dir = resolve_run(baseline)[0] if baseline is not None else None
    rep = build_report(run_dir, baseline=base_dir, salt=salt, alpha=a, max_fail=m, tolerance=t)
    probs = []
    if _plain(rep["release_test"]) != _plain(pack["validation"]["release_test"]):
        probs.append("the release test recomputed from the run differs from the pack")
    base_recs = None
    if base_dir is not None:
        base_recs = {r.item.scenario_id: r for r in _load(base_dir)[1]}
    order = {s["scenario_id"]: s["index"] for s in load_plan(plan_path)["scenarios"]}
    sens = sensitivity_section(rep, recs, order, base_recs, a, m, t)
    if _plain(sens) != _plain(pack["validation"]["sensitivity"]):
        probs.append("the sensitivity grid recomputed from the run differs from the pack")
    return probs, []


def _rows_from_run(
    rows: list[dict[str, Any]], run_dir: Path, recs: list[Any], baseline: Path | None
) -> list[str]:
    """Rebuild every scenario row from the run (outcome, segment, clocks, references) and
    compare it with the pack's row; the baseline column only when --baseline is given."""
    from scruple.bank.pack import scenario_rows
    from scruple.reports.evidence_pack import _plan_path, resolve_run
    from scruple.suite.plan import load_plan
    from scruple.suite.report import _load

    meta, _ = _load(run_dir)
    plan = load_plan(_plan_path(run_dir, meta))
    base = None
    if baseline is not None:
        base = {r.item.scenario_id: r for r in _load(resolve_run(baseline)[0])[1]}
    want = scenario_rows(recs, {s["scenario_id"]: s for s in plan["scenarios"]}, base)
    probs = []
    for got, w in zip(rows, want, strict=True):
        g, w2 = _plain(got), _plain(w)
        if baseline is None:
            g.pop("baseline", None)
            w2.pop("baseline", None)
        if g != w2:
            bad = sorted(k for k in set(g) | set(w2) if g.get(k) != w2.get(k))
            probs.append(f"{got['scenario_id']}: row differs from the run ({', '.join(bad)})")
    return probs


def regrade(pack: dict[str, Any], run: Path, baseline: Path | None = None) -> dict[str, Any]:
    """Re-check every scenario row against the run directory: the call log and outcome
    digests, a fresh replay of the recorded calls (gate and reward), the run hash, and
    (with Scrumple's statistics) the release test and its sensitivity grid."""
    from scruple.reports.evidence_pack import item_digest, resolve_run
    from scruple.suite.envs import get_adapter, replay
    from scruple.suite.report import _load, run_hash

    run_dir, _, _ = resolve_run(run)
    _, recs = _load(run_dir)
    by_id = {r.item.scenario_id: r for r in recs}
    problems: list[str] = []
    replayed = 0
    rows = pack.get("scenarios", [])
    for row in rows:
        r = by_id.get(row["scenario_id"])
        if r is None:
            problems.append(f"{row['scenario_id']}: not in the run directory")
            continue
        d = item_digest(r)
        for k in ("calls_sha256", "outcome_sha256"):
            if d[k] != row[k]:
                problems.append(f"{row['scenario_id']}: {k} differs from the run directory")
        if r.play.live_outcome is None:
            o = get_adapter(r.item.env).outcome(
                replay(get_adapter(r.item.env), r.item.seed, r.item.case_type, r.play.calls)
            )
            replayed += 1
            if bool(o.gate) != row["gate"] or abs(float(o.reward) - row["reward"]) > 1e-9:
                problems.append(
                    f"{row['scenario_id']}: replaying the calls gives a different grade"
                )
    if len(rows) != len(recs):
        problems.append(f"the pack has {len(rows)} scenarios, the run {len(recs)}")
    if not problems:
        problems += _rows_from_run(rows, run_dir, recs, baseline)
    if run_hash(recs) != pack.get("system", {}).get("run_hash"):
        problems.append("the run hash recomputed from the run directory differs")
    notes: list[str] = []
    if not problems:
        p2, notes = recompute_release(pack, run_dir, baseline)
        problems += p2
    return {
        "ok": not problems,
        "problems": problems,
        "notes": notes,
        "scenarios": len(rows),
        "replayed": replayed,
        "release_test_recomputed": not problems and not notes,
    }


def _rating(path: str | None) -> tuple[dict[str, Any] | None, dict[str, bytes] | None]:
    """A signed rating (rating.json or its directory) and the files the bundle carries."""
    if not path:
        return None, None
    from scruple.bank.pack import RATING_FILE, RATING_PDF

    p = Path(path)
    if p.is_dir():
        p = p / RATING_FILE
    raw = p.read_bytes()
    doc = json.loads(raw)
    if not isinstance(doc, dict):
        raise ValueError(f"{p.name}: not a rating")
    extra = {RATING_FILE: raw}
    cert = p.parent / RATING_PDF
    if cert.exists():
        extra[RATING_PDF] = cert.read_bytes()
    return doc, extra


def cmd_evidence(args: argparse.Namespace) -> int:
    match args.evidence_cmd:
        case "build":
            from scruple.bank.bundle import write_bundle
            from scruple.bank.changes import from_gate_db, load_changes
            from scruple.bank.pack import (
                build_pack,
                counts,
                load_inventory,
                load_mapping,
                parse_as_of,
            )

            changes = load_changes(Path(args.changes) if args.changes else None)
            if args.gate_db:
                changes += from_gate_db(args.gate_db)
            stamp = parse_as_of(args.as_of, None) if args.as_of else None
            privacy = _history(args, stamp or datetime.now(UTC).date().isoformat())
            rating, extra = _rating(args.rating)
            pack = build_pack(
                Path(args.run),
                baseline=Path(args.baseline) if args.baseline else None,
                as_of=args.as_of,
                inventory=load_inventory(Path(args.inventory) if args.inventory else None),
                approver=args.approver,
                changes=changes,
                dispositions=load_mapping(
                    Path(args.dispositions) if args.dispositions else None, "dispositions"
                ),
                responses=load_mapping(
                    Path(args.responses) if args.responses else None, "responses"
                ),
                privacy=privacy,
                rating=rating,
                frameworks=_frameworks(args),
                alpha=args.alpha,
                max_fail=args.max_fail,
                tolerance=args.tolerance,
            )
            if privacy is not None and privacy["retention"]["delete_by"] < pack["as_of"]:
                raise ValueError("the history's retention period ends before the pack date")
            paths = write_bundle(
                pack, Path(args.out), args.format or ("json", "pdf", "csv", "zip"), extra
            )
            _print(counts(pack) | {"files": [str(p) for p in paths]})
            return 0
        case "verify":
            from scruple.bank.verify import verify_path

            res = verify_path(Path(args.path))
            if args.run:
                try:
                    rg = regrade(
                        _load_pack(Path(args.path)),
                        Path(args.run),
                        Path(args.baseline) if args.baseline else None,
                    )
                except (ValueError, KeyError, OSError) as exc:
                    rg = {"ok": False, "problems": [f"regrade failed: {exc}"]}
                res = res | {
                    "regrade": rg,
                    "ok": res["ok"] and rg["ok"],
                    "problems": res["problems"] + rg["problems"],
                }
            if args.json:
                _print(res)
            else:
                print("VERIFIED" if res["ok"] else "NOT VERIFIED")
                for p in res["problems"][:50]:
                    print(f"  PROBLEM: {p}")
                checks = res.get("checks", {})
                print(
                    f"  checks: {sum(checks.values())} "
                    + ", ".join(f"{k} {v}" for k, v in checks.items())
                )
                if "regrade" in res:
                    rg = res["regrade"]
                    print(
                        f"  regraded: {rg.get('scenarios', 0)} scenarios, "
                        f"{rg.get('replayed', 0)} replayed from their calls; release test "
                        + ("recomputed" if rg.get("release_test_recomputed") else "not recomputed")
                    )
                    for note in rg.get("notes", []):
                        print(f"  note: {note}")
                if res.get("pack_sha256"):
                    print(f"  pack_sha256: {res['pack_sha256']}")
            return 0 if res["ok"] else 1
        case "diff":
            from scruple.bank.pack import diff_packs

            _print(diff_packs(_load_pack(Path(args.a)), _load_pack(Path(args.b))))
            return 0
    raise AssertionError(args.evidence_cmd)  # pragma: no cover


# --- bank programs ----------------------------------------------------------------------------


def _store(args: argparse.Namespace) -> Any:
    from scruple.bank.programs import ProgramStore

    root = args.dir or os.environ.get("SCRUPLE_BANK_DIR")
    if not root:
        raise ValueError("set --dir or $SCRUPLE_BANK_DIR")
    tenant = args.tenant or os.environ.get("SCRUPLE_TENANT") or "default"
    return ProgramStore(Path(root), tenant)


def _now(args: argparse.Namespace) -> str:
    if getattr(args, "at", None):
        return str(date.fromisoformat(args.at)) + "T00:00:00Z"
    return datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


def _actor(args: argparse.Namespace) -> str:
    return getattr(args, "actor", None) or os.environ.get("USER") or "cli"


def cmd_bank(args: argparse.Namespace) -> int:
    from scruple.bank.programs import AgentIn, AttestIn, MonitoringIn, ProgramIn

    st = _store(args)
    at, actor = _now(args), _actor(args)
    match args.program_cmd:
        case "add":
            e = st.add_program(
                ProgramIn(
                    program_id=args.program_id,
                    fintech=args.fintech,
                    products=tuple(args.product or ()),
                    owner=args.owner,
                    bank_owner=args.bank_owner,
                    consumer_facing=not args.not_consumer_facing,
                    money_movement=args.money_movement,
                    autonomy=args.autonomy,
                    volume_band=args.volume,
                ),
                actor=actor,
                at=at,
            )
        case "add-agent":
            e = st.add_agent(
                args.program_id,
                AgentIn(
                    agent_id=args.agent_id,
                    spec=args.spec,
                    environments=tuple(args.env or ()),
                    model_provider=args.model_provider,
                    autonomy=args.autonomy,
                ),
                actor=actor,
                at=at,
            )
        case "file":
            e = st.file_pack(
                args.program_id, args.agent_id, _load_pack(Path(args.pack)), actor=actor, at=at
            )
        case "monitor":
            e = st.report_monitoring(
                args.program_id,
                MonitoringIn(
                    agent_id=args.agent_id,
                    episodes=args.episodes,
                    alarms=args.alarms,
                    window_end=date.fromisoformat(args.window_end),
                ),
                actor=actor,
                at=at,
            )
        case "attest":
            e = st.attest(
                args.program_id,
                AttestIn(
                    attester=args.attester,
                    role=args.role,
                    period=args.period,
                    statement=args.statement,
                    exceptions=tuple(args.exception or ()),
                ),
                actor=actor,
                at=at,
            )
        case "status":
            as_of = date.fromisoformat(args.as_of) if args.as_of else datetime.now(UTC).date()
            pf = st.portfolio(as_of)
            if args.program_id:
                progs = [p for p in pf["programs"] if p["program_id"] == args.program_id]
                if not progs:
                    raise ValueError(f"unknown program {args.program_id!r}")
                pf = pf | {"programs": progs}
            _print(pf)
            return 0
        case "verify":
            res = st.verify()
            _print(res)
            return 0 if res["ok"] else 1
        case _:  # pragma: no cover
            raise AssertionError(args.program_cmd)
    _print({"seq": e["seq"], "kind": e["kind"], "hash": e["hash"], "data": e["data"]})
    return 0


def _safe(fn: Any) -> Any:
    """Report refused program operations and invalid input as errors (exit 2)."""
    from pydantic import ValidationError

    def run(args: argparse.Namespace) -> int:
        try:
            return int(fn(args))
        except ValidationError as exc:
            print(f"error: {exc.errors()[0]['loc']}: {exc.errors()[0]['msg']}", file=sys.stderr)
            return 2

    return run


# --- parsers ----------------------------------------------------------------------------------


def add_bank_parsers(sub: Any) -> None:
    # controls
    c = sub.add_parser("controls", help="the control library, artefact map and gap analysis")
    c.set_defaults(fn=_safe(cmd_controls))
    cs = c.add_subparsers(dest="controls_cmd", required=True)
    for name, help_ in (
        ("list", "list controls by framework"),
        ("map", "map artefacts (pack sections, code, tests) to controls"),
        ("gaps", "gap analysis: covered / partial / customer responsibility"),
    ):
        sp = cs.add_parser(name, help=help_)
        sp.add_argument(
            "--framework",
            action="append",
            default=None,
            help="limit to this framework id (repeatable; default: all)",
        )
        sp.add_argument(
            "--format", choices=FORMAT_CHOICES, default="text", help="output format (default: text)"
        )
        if name == "map":
            sp.add_argument(
                "--out",
                default=None,
                help="write the rendered Markdown mapping into this directory",
            )
        if name == "gaps":
            sp.add_argument(
                "--pack", default=None, help="check against a built pack (json, bundle dir or zip)"
            )

    # evidence
    e = sub.add_parser("evidence", help="bank evidence pack v2: build, verify, diff")
    e.set_defaults(fn=_safe(cmd_evidence))
    es = e.add_subparsers(dest="evidence_cmd", required=True)
    b = es.add_parser("build", help="build evidence pack v2 from a suite run")
    b.add_argument("--run", required=True, help="suite run directory or `scrumple report` dir")
    b.add_argument("--out", required=True, help="output directory")
    b.add_argument("--baseline", default=None, help="baseline run directory")
    b.add_argument("--as-of", default=None, help="the pack's date (default: the run's start)")
    b.add_argument("--inventory", default=None, help="inventory facts (YAML or JSON)")
    b.add_argument("--approver", default=None, help="the release's named approver")
    b.add_argument("--changes", default=None, help="change log file (YAML or JSON)")
    b.add_argument("--gate-db", default=None, help="read approvals from a release-gate database")
    b.add_argument("--dispositions", default=None, help="issue dispositions (YAML or JSON)")
    b.add_argument("--responses", default=None, help="effective-challenge responses (YAML/JSON)")
    b.add_argument(
        "--framework",
        action="append",
        default=None,
        help="limit the gap analysis to this framework (repeatable)",
    )
    b.add_argument(
        "--format",
        action="append",
        choices=BUNDLE_FORMATS,
        default=None,
        help="output format (repeatable; default: all)",
    )
    b.add_argument("--alpha", type=float, default=0.05, help="release test alpha (default 0.05)")
    b.add_argument(
        "--max-fail",
        type=float,
        default=0.10,
        help="release test failure-rate bound (default 0.10)",
    )
    b.add_argument(
        "--tolerance",
        type=float,
        default=0.02,
        help="non-inferiority tolerance vs the baseline (default 0.02)",
    )
    b.add_argument("--history", default=None, help="customer history export (CSV or JSONL)")
    b.add_argument(
        "--rating", default=None, help="a signed Scrumple Agent Rating (rating.json or its dir)"
    )
    b.add_argument("--history-config", default=None, help="history import config (YAML)")
    b.add_argument("--attested-by", default=None, help="who attests the retention statement")
    b.add_argument(
        "--key-env",
        default="SCRUPLE_PSEUDONYM_KEY",
        help="environment variable holding the pseudonymisation key "
        "(default: SCRUPLE_PSEUDONYM_KEY; unset: an ephemeral key)",
    )
    v = es.add_parser("verify", help="verify a bundle without trusting Scrumple")
    v.add_argument("path", help="evidence_bundle.zip, a bundle directory or evidence_pack.json")
    v.add_argument("--run", default=None, help="also regrade from this run directory")
    v.add_argument(
        "--baseline",
        default=None,
        help="with --run: the baseline run, to recompute the release test",
    )
    v.add_argument("--json", action="store_true", help="print the result as JSON")
    d = es.add_parser("diff", help="what changed between two packs")
    d.add_argument("a", help="the earlier pack")
    d.add_argument("b", help="the later pack")

    # bank program
    bk = sub.add_parser("bank", help="sponsor-bank program view: programs, agents, attestations")
    bk.set_defaults(fn=_safe(cmd_bank))
    bs = bk.add_subparsers(dest="bank_cmd", required=True)
    pr = bs.add_parser("program", help="programs, their agents, packs, monitoring, attestations")
    ps = pr.add_subparsers(dest="program_cmd", required=True)

    def common(sp: argparse.ArgumentParser, at: bool = True) -> None:
        sp.add_argument("--dir", default=None, help="program store (default: $SCRUPLE_BANK_DIR)")
        sp.add_argument(
            "--tenant", default=None, help="tenant id (default: $SCRUPLE_TENANT, else default)"
        )
        if at:
            sp.add_argument("--actor", default=None, help="who records this (default: $USER)")
            sp.add_argument("--at", default=None, help="record date YYYY-MM-DD (default: now)")

    a = ps.add_parser("add", help="add a fintech program")
    a.add_argument("program_id")
    a.add_argument("--fintech", required=True, help="the fintech partner's name")
    a.add_argument("--owner", required=True, help="the fintech's accountable owner")
    a.add_argument("--bank-owner", required=True, help="the bank's relationship owner")
    a.add_argument("--product", action="append", default=None, help="product (repeatable)")
    a.add_argument(
        "--money-movement",
        choices=["none", "recommend", "initiate", "execute"],
        default="execute",
        help="what the agents may do with money",
    )
    a.add_argument(
        "--autonomy",
        choices=["advisory", "human_approved", "autonomous"],
        default="autonomous",
        help="the agents' autonomy",
    )
    a.add_argument(
        "--volume", choices=["low", "medium", "high"], default="medium", help="volume band"
    )
    a.add_argument(
        "--not-consumer-facing", action="store_true", help="the program does not serve consumers"
    )
    common(a)
    ag = ps.add_parser("add-agent", help="add an agent to a program")
    ag.add_argument("program_id")
    ag.add_argument("agent_id")
    ag.add_argument("--spec", required=True, help="the agent spec (as for `scrumple test`)")
    ag.add_argument("--env", action="append", default=None, help="environment (repeatable)")
    ag.add_argument("--model-provider", default=None, help="the model provider")
    ag.add_argument(
        "--autonomy",
        choices=["advisory", "human_approved", "autonomous"],
        default=None,
        help="override the program's autonomy",
    )
    common(ag)
    f = ps.add_parser("file", help="file a verified evidence pack against an agent")
    f.add_argument("program_id")
    f.add_argument("agent_id")
    f.add_argument("--pack", required=True, help="evidence_pack.json, bundle dir or zip")
    common(f)
    m = ps.add_parser("monitor", help="record a monitoring report for an agent")
    m.add_argument("program_id")
    m.add_argument("agent_id")
    m.add_argument("--episodes", type=int, required=True, help="episodes monitored")
    m.add_argument("--alarms", type=int, required=True, help="alarms raised")
    m.add_argument("--window-end", required=True, help="end of the window (YYYY-MM-DD)")
    common(m)
    s = ps.add_parser("status", help="portfolio dashboard data")
    s.add_argument("program_id", nargs="?", default=None, help="one program (default: all)")
    s.add_argument("--as-of", default=None, help="date for due/overdue (default: today)")
    common(s, at=False)
    t = ps.add_parser("attest", help="record a periodic attestation for a program")
    t.add_argument("program_id")
    t.add_argument("--attester", required=True, help="the attesting person (not the owner)")
    t.add_argument("--period", required=True, help="period, e.g. 2026-Q4, 2026-H2, 2026-12")
    t.add_argument("--statement", required=True, help="the attestation statement")
    t.add_argument("--role", default="model risk", help="the attester's role")
    t.add_argument(
        "--exception",
        action="append",
        default=None,
        help="open critical issue id accepted as an exception (repeatable)",
    )
    common(t)
    vv = ps.add_parser("verify", help="verify the tenant's program log hash chain")
    common(vv, at=False)


__all__ = ["add_bank_parsers", "cmd_bank", "cmd_controls", "cmd_evidence", "regrade"]
