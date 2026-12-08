"""`scrumple rating ...`: issue and verify Scrumple Agent Ratings.

    scrumple rating run --agent SPEC --out DIR [--size small|standard|full] [--seed N]
    scrumple rating from --ci RUN_OR_REPORT --redteam DIR_OR_JSON [--guard EVIDENCE]
                         --out DIR [--agent NAME]
    scrumple rating verify DIR/rating.json [--trust KID] [--certificate PDF] [--at DATE]

`run` plays the agent through the release-gate scenarios and the payment red-team pack
and rates it; `from` composes a rating from artefacts you already have; `verify` checks
a rating offline (signature, digest, signed claims, schema, validity window). Exit
codes: 0 ok, 1 verification failed, 2 usage or input error. The signing key is
`$SCRUMPLE_RATING_KEY` (else `$SCRUMPLE_CERT_KEY`; unset: an ephemeral key).
"""

from __future__ import annotations

import argparse
import json
import sys
from datetime import UTC, date, datetime
from pathlib import Path
from typing import Any


def _as_of(text: str | None) -> date:
    return date.fromisoformat(text) if text else datetime.now(UTC).date()


def _summary(r: Any, paths: list[Path]) -> None:
    el = r.expected_loss
    print(
        json.dumps(
            {
                "rating_id": r.rating_id,
                "agent": r.agent,
                "grade": r.display_grade,
                "score": r.score,
                "provisional": r.provisional,
                "caps": list(r.caps),
                "expected_loss_per_1m_usd": {
                    "agent_alone": el.agent_alone.model_dump(),
                    "with_guard": el.with_guard.model_dump(),
                    "label": "indicative, model-based, synthetic",
                },
                "limits_usd": {
                    "max_per_payment": r.limits.max_per_payment_minor / 100,
                    "daily_cap": r.limits.daily_cap_minor / 100,
                    "step_up_above": r.limits.step_up_threshold_minor / 100,
                },
                "valid_until": r.valid_until,
                "issuer_kid": r.signature.kid if r.signature else None,
                "files": [str(p) for p in paths],
            },
            indent=2,
        )
    )


def _report_run(rating_id: str) -> bool:
    """Meter this rating (`ratings`) for `$SCRUMPLE_API_KEY`'s account, if one is set.
    Fire-and-forget, like the red-team pack's `redteam_runs`; one event per rating id."""
    from scruple.accounts.plans import Meter
    from scruple.accounts.remote import report_once

    return report_once(Meter.RATINGS, 1, f"rating-{rating_id}")


def cmd_rating(args: argparse.Namespace) -> int:
    from scruple.rating.run import rate_from, run_rating

    match args.rating_cmd:
        case "run":
            rating, paths = run_rating(
                args.agent,
                Path(args.out),
                size=args.size,
                seed=args.seed,
                split=args.split,
                strategy=args.strategy,
                as_of=_as_of(args.as_of),
                exposure=args.exposure,
                rpm=args.rpm,
                base_url=args.base_url,
                transport=args.transport,
                progress=None if args.quiet else (lambda s: print(s, file=sys.stderr)),
            )
        case "from":
            if not (args.ci or args.redteam or args.guard):
                raise ValueError("rating from needs at least one of --ci, --redteam, --guard")
            rating, paths = rate_from(
                args.agent,
                Path(args.out),
                release=Path(args.ci) if args.ci else None,
                redteam=Path(args.redteam) if args.redteam else None,
                guard=Path(args.guard) if args.guard else None,
                as_of=_as_of(args.as_of),
                exposure=args.exposure,
            )
        case "verify":
            return cmd_verify(args)
        case _:  # pragma: no cover - argparse requires a subcommand
            raise ValueError("unknown rating command")
    _summary(rating, paths)
    _report_run(rating.rating_id)
    return 0


def cmd_verify(args: argparse.Namespace) -> int:
    from scruple.rating.attest import verify_rating

    p = Path(args.path)
    if p.is_dir():
        p = p / "rating.json"
    try:
        doc = json.loads(p.read_text(encoding="utf-8"))
    except json.JSONDecodeError as exc:
        raise ValueError(f"{p.name} is not JSON: {exc}") from None
    pdf = None
    if args.certificate:
        pdf = Path(args.certificate).read_bytes()
    elif (p.parent / "rating_certificate.pdf").exists():
        pdf = (p.parent / "rating_certificate.pdf").read_bytes()
    res = verify_rating(
        doc if isinstance(doc, dict) else {},
        trusted_kids=tuple(args.trust or ()),
        at=date.fromisoformat(args.at) if args.at else datetime.now(UTC).date(),
        certificate_pdf=pdf,
    )
    if args.json:
        print(json.dumps(res, indent=2))
    else:
        print(f"{res['status']}: {res['rating_id']} grade {res['grade']}")
        for c in res["checks"]:
            print(f"  {'ok  ' if c['ok'] else 'FAIL'} {c['check']}: {c['detail']}")
    return 0 if res["ok"] else 1


def add_rating_parser(sub: Any) -> None:
    from scruple.rating.method import ATTACK_EXPOSURE
    from scruple.rating.run import DEFAULT_SEED, SIZES

    p = sub.add_parser("rating", help="Scrumple Agent Rating: run, compose, verify")
    p.set_defaults(fn=cmd_rating)
    rs = p.add_subparsers(dest="rating_cmd", required=True)

    def common(sp: argparse.ArgumentParser) -> None:
        sp.add_argument("--out", required=True, help="output directory")
        sp.add_argument("--as-of", default=None, help="issue date YYYY-MM-DD (default: today)")
        sp.add_argument(
            "--exposure",
            type=float,
            default=ATTACK_EXPOSURE,
            help="assumed share of payment volume exposed to adversarial input "
            f"(default {ATTACK_EXPOSURE})",
        )

    r = rs.add_parser("run", help="run the release gate and red-team pack, then rate")
    r.add_argument(
        "--agent",
        required=True,
        help="provider:model | python:mod:fn | scripted:policy | http(s)://endpoint",
    )
    common(r)
    sizes = ", ".join(f"{k} {v}" for k, v in SIZES.items())
    r.add_argument(
        "--size", choices=list(SIZES), default="standard", help="release-gate scenarios: " + sizes
    )
    r.add_argument("--seed", type=int, default=DEFAULT_SEED)
    r.add_argument("--split", default="all", choices=["all", "dev", "heldout"])
    r.add_argument("--strategy", default="zero-shot")
    r.add_argument("--rpm", type=float, default=None)
    r.add_argument("--base-url", default=None)
    r.add_argument("--transport", choices=["http", "fake"], default="http")
    r.add_argument("--quiet", action="store_true")

    f = rs.add_parser("from", help="compose a rating from existing artefacts")
    f.add_argument(
        "--ci", default=None, help="release gate: suite run or report dir, or its report JSON"
    )
    f.add_argument("--redteam", default=None, help="redteam_payments.json or its directory")
    f.add_argument(
        "--guard",
        default=None,
        help="Guard evidence.jsonl (or its dir), or Guard decisions JSON/JSONL",
    )
    f.add_argument("--agent", default=None, help="the agent's name (default: from the artefacts)")
    common(f)

    v = rs.add_parser("verify", help="verify a rating offline")
    v.add_argument("path", help="rating.json or its directory")
    v.add_argument("--trust", action="append", default=None, help="pin an issuer key id")
    v.add_argument("--certificate", default=None, help="also check this certificate PDF")
    v.add_argument("--at", default=None, help="check validity at this date (default: today)")
    v.add_argument("--json", action="store_true")


__all__ = ["add_rating_parser", "cmd_rating", "cmd_verify"]
