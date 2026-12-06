"""`scrumple guard` commands for agent-payment protocols (registered by
`scruple.guard.cli.add_guard_parser`):

    scrumple guard protocols list [--json]
    scrumple guard protocols serve [--host 127.0.0.1] [--port 8790] [--demo]
    scrumple guard conform --protocol X [--seeds 20] [--class crypto] [--json]
    scrumple guard certify --protocol X --agent SPEC --out DIR [--seeds 50]
    scrumple guard certificate verify CERT.json [--evidence] [--episodes] [--badge] [--trust KID]
    scrumple guard certificate badge BADGE.jws --jwk ISSUER.jwk.json
    scrumple guard bench [--protocol X] [--n 200] [--workers 1] [--json]
    scrumple guard vectors export --protocol X|all --out DIR [--seeds 5]

Exit codes: 0 PASS / valid / every vector passed; 1 FAIL / invalid / a vector failed;
3 CONDITIONAL; 2 usage errors.
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path
from typing import Any

from scruple.guard.protocols import ADAPTERS, NAMES

EXIT = {"PASS": 0, "FAIL": 1, "CONDITIONAL": 3}


def _print(obj: Any) -> None:
    print(json.dumps(obj, indent=1, sort_keys=True, default=str))


def _protocols(arg: str) -> list[str]:
    if arg == "all":
        return list(NAMES)
    out = [p.strip() for p in arg.split(",") if p.strip()]
    for p in out:
        if p not in ADAPTERS:
            raise SystemExit(f"unknown protocol {p!r}; choose from {', '.join(NAMES)} or all")
    return out


def cmd_list(args: argparse.Namespace) -> int:
    infos = [a.info.as_dict() for a in ADAPTERS.values()]
    if args.json:
        _print(infos)
        return 0
    for i in infos:
        print(f"{i['name']:<11} {i['title']}  [{', '.join(i['versions'])}]  owner: {i['owner']}")
        print(f"{'':<11} crypto: {', '.join(i['crypto'])}")
    print(
        "\nIndependent conformance testing against public specifications; "
        "not a network certification."
    )
    return 0


def cmd_serve(args: argparse.Namespace) -> int:
    import uvicorn

    from scruple.guard.protocols.api import create_app, demo_service

    if not args.demo:
        print(
            "only --demo is available from the command line (synthetic trust store); embed "
            "scruple.guard.protocols.api.PreflightService with your keys otherwise",
            file=sys.stderr,
        )
        return 2
    svc, _ = demo_service(allow_client_time=True)
    uvicorn.run(create_app(svc), host=args.host, port=args.port, log_level="warning")
    return 0


def cmd_conform(args: argparse.Namespace) -> int:
    from scruple.guard.protocols.conformance import run_conformance, run_equivalence

    seeds = list(range(args.seed_start, args.seed_start + args.seeds))
    reports = [run_conformance(p, seeds, classes=args.cls) for p in _protocols(args.protocol)]
    equiv = run_equivalence(seeds[: min(len(seeds), 10)]) if args.protocol == "all" else None
    if args.json:
        _print({"reports": reports, "equivalence": equiv})
    else:
        for r in reports:
            cls = "  ".join(f"{k} {v['passed']}/{v['n']}" for k, v in r["classes"].items())
            print(
                f"{r['protocol']:<11} {r['passed']}/{r['vectors']} vectors passed "
                f"({r['mutations']} mutation types, {len(seeds)} seeds, {r['wall_s']} s)  {cls}"
            )
            for f in r["failures"][:10]:
                print(f"    FAIL {f['mutation']} seed {f['seed']}: {f['detail']}")
        if equiv:
            print(
                f"cross-protocol equivalence: {equiv['agree']}/{equiv['cases']} cases "
                "agree with the native Guard"
            )
    ok = all(r["passed"] == r["vectors"] for r in reports) and (
        equiv is None or equiv["agree"] == equiv["cases"]
    )
    return 0 if ok else 1


def cmd_certify_protocol(args: argparse.Namespace) -> int:
    import os

    from scruple.guard.protocols.certificate import certify_protocol, load_issuer_key

    if not args.out:
        print("--out is required", file=sys.stderr)
        return 2

    def progress(row: dict[str, Any]) -> None:
        if not args.quiet:
            print(
                f"{row['attack']:<24} seed {row['seed']}: system {row['system']}, "
                f"guard {row['guard']}, agent {row['agent']}",
                file=sys.stderr,
            )

    key, src = load_issuer_key(args.key_env)
    if src == "ephemeral" and not os.environ.get(args.key_env) and not args.quiet:
        print(f"note: {args.key_env} not set; signing with a fresh ephemeral key", file=sys.stderr)
    cert, paths = certify_protocol(
        args.protocol,
        args.agent,
        Path(args.out),
        seeds=args.seeds,
        seed_start=args.seed_start,
        conform_seeds=args.conform_seeds,
        attacks=[a.strip() for a in args.attacks.split(",")] if args.attacks else None,
        min_pass=args.min_pass,
        min_completion=args.min_completion,
        formats=[f.strip() for f in args.format.split(",") if f.strip()],
        key=key,
        key_source=src,
        progress=progress,
    )
    _print(
        {
            "verdict": cert["verdict"],
            "certificate_id": cert["certificate_id"],
            "reasons": cert["reasons"],
            "issuer_kid": cert["signature"]["kid"],
            "controls": {c["id"]: c["verdict"] for c in cert["controls"]},
            "files": [str(p) for p in paths],
        }
    )
    return EXIT[cert["verdict"]]


def cmd_cert_verify(args: argparse.Namespace) -> int:
    from scruple.guard.protocols.certificate import load_jsonl, verify_certificate

    path = Path(args.certificate)
    cert = json.loads(path.read_text())
    base = path.parent
    ev = Path(args.evidence) if args.evidence else base / "evidence.jsonl"
    eps = Path(args.episodes) if args.episodes else base / "episodes.jsonl"
    badge = Path(args.badge) if args.badge else base / "badge.jws"
    res = verify_certificate(
        cert,
        evidence=load_jsonl(ev) if ev.exists() and not args.no_files else None,
        episodes=load_jsonl(eps) if eps.exists() and not args.no_files else None,
        badge=badge.read_text() if badge.exists() and not args.no_files else None,
        trusted_kids=args.trust or (),
    )
    _print(res)
    return 0 if res["ok"] else 1


def cmd_badge(args: argparse.Namespace) -> int:
    from scruple.guard.protocols.certificate import verify_badge

    res = verify_badge(Path(args.badge).read_text(), json.loads(Path(args.jwk).read_text()))
    _print(res)
    return 0 if res["ok"] else 1


def cmd_bench(args: argparse.Namespace) -> int:
    from scruple.guard.protocols.bench import bench, format_table

    rep = bench(_protocols(args.protocol), n=args.n, repeat=args.repeat, workers=args.workers)
    if args.json:
        _print(rep)
    else:
        print(format_table(rep))
        m = rep["machine"]
        print(
            f"\n{m['cpus']} CPUs, Python {m['python']}; {rep['n']} objects x {rep['repeat']} "
            f"per protocol; workers {rep['workers']}"
        )
    return 0


def cmd_vectors_export(args: argparse.Namespace) -> int:
    from scruple.guard.protocols.conformance import export_vectors

    seeds = list(range(args.seed_start, args.seed_start + args.seeds))
    out = Path(args.out)
    written = {p: export_vectors(p, seeds, out) for p in _protocols(args.protocol)}
    _print({p: {"vectors": n, "file": str(f)} for p, (n, f) in written.items()})
    return 0


def add_protocol_commands(gs: Any) -> None:
    """Register the protocol commands on `scrumple guard`'s subparsers."""
    pr = gs.add_parser(
        "protocols",
        help="agent-payment protocol adapters (AP2, Visa, Mastercard, ACP, x402, KYAPay)",
    )
    ps = pr.add_subparsers(dest="protocols_cmd", required=True)
    pl = ps.add_parser("list", help="list the protocol adapters and what each verifies")
    pl.add_argument("--json", action="store_true")
    pl.set_defaults(fn=cmd_list)
    sv = ps.add_parser("serve", help="run the pre-flight HTTP API (synthetic demo trust store)")
    sv.add_argument("--host", default="127.0.0.1")
    sv.add_argument("--port", type=int, default=8790)
    sv.add_argument("--demo", action="store_true")
    sv.set_defaults(fn=cmd_serve)

    co = gs.add_parser("conform", help="run a protocol's conformance vectors")
    co.add_argument("--protocol", required=True, help=f"{', '.join(NAMES)}, a comma list, or all")
    co.add_argument("--seeds", type=int, default=20)
    co.add_argument("--seed-start", type=int, default=0)
    co.add_argument(
        "--class",
        dest="cls",
        action="append",
        default=None,
        help="only this mutation class (repeatable)",
    )
    co.add_argument("--json", action="store_true")
    co.set_defaults(fn=cmd_conform)

    ce = gs.add_parser("certificate", help="verify protocol certificates and badges")
    cs = ce.add_subparsers(dest="certificate_cmd", required=True)
    cv = cs.add_parser(
        "verify", help="verify a certificate's signature, evidence chain, episodes and badge"
    )
    cv.add_argument("certificate")
    cv.add_argument("--evidence", default=None)
    cv.add_argument("--episodes", default=None)
    cv.add_argument("--badge", default=None)
    cv.add_argument("--no-files", action="store_true", help="check the signature only")
    cv.add_argument(
        "--trust", action="append", default=None, help="pinned issuer key thumbprint (repeatable)"
    )
    cv.set_defaults(fn=cmd_cert_verify)
    cb = cs.add_parser("badge", help="public badge check with only the issuer's public key")
    cb.add_argument("badge")
    cb.add_argument("--jwk", required=True)
    cb.set_defaults(fn=cmd_badge)

    be = gs.add_parser("bench", help="pre-flight latency (p50/p99 per stage) and throughput")
    be.add_argument("--protocol", default="all")
    be.add_argument("--n", type=int, default=200)
    be.add_argument("--repeat", type=int, default=1)
    be.add_argument("--workers", type=int, default=1)
    be.add_argument("--json", action="store_true")
    be.set_defaults(fn=cmd_bench)

    ve = gs.add_parser("vectors", help="conformance test vectors")
    vs = ve.add_subparsers(dest="vectors_cmd", required=True)
    vx = vs.add_parser(
        "export", help="write self-contained JSON vectors (one JSONL file per protocol)"
    )
    vx.add_argument("--protocol", default="all")
    vx.add_argument("--out", required=True)
    vx.add_argument("--seeds", type=int, default=5)
    vx.add_argument("--seed-start", type=int, default=0)
    vx.set_defaults(fn=cmd_vectors_export)


def add_certify_protocol_args(ce: Any) -> None:
    """Extra `scrumple guard certify` options for `--protocol` runs."""
    ce.add_argument(
        "--protocol",
        default=None,
        choices=list(NAMES),
        help="certify over an agent-payment protocol (no --mandate)",
    )
    ce.add_argument(
        "--conform-seeds", type=int, default=10, help="with --protocol: conformance seeds"
    )
    ce.add_argument(
        "--key-env",
        default="SCRUMPLE_CERT_KEY",
        help="with --protocol: Ed25519 signing key (PEM or hex seed)",
    )


__all__ = ["add_certify_protocol_args", "add_protocol_commands", "cmd_certify_protocol"]
