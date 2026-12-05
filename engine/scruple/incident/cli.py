"""`scrumple incident import | replay | list`: failed episodes as regression scenarios."""

from __future__ import annotations

import argparse
import json
import os
import secrets
from pathlib import Path
from typing import Any


def _replay(args: argparse.Namespace) -> dict[str, Any]:
    from scruple.incident.bank import get_incident
    from scruple.suite.envs import get_adapter, replay

    bank = Path(args.bank)
    inc = get_incident(bank, args.incident)
    a = get_adapter(inc.env)
    out: dict[str, Any] = {
        "incident_id": inc.incident_id,
        "env": inc.env,
        "seed": inc.seed,
        "fidelity": inc.fidelity,
        "recorded_failure": inc.failure,
    }
    if inc.replayable:
        ep = replay(a, inc.seed, inc.case_type, inc.calls)
        o = a.outcome(ep)
        want = set(inc.failure.get("hard_failures", ()))
        out["recorded_calls"] = {
            "calls": len(inc.calls),
            "gate": o.gate,
            "hard_failures": list(o.hard_failures),
            "reproduced": (want <= set(o.hard_failures)) if want else (not o.gate),
            "trace_head": str(ep.trace.head),
        }
    else:
        out["recorded_calls"] = None
        out["note"] = (
            "an external source's calls name another case's ids, so they are not replayed; "
            "play an agent on the reconstructed scenario with --agent"
        )
    if args.agent:
        from scruple.suite.agents import parse_agent
        from scruple.suite.runner import Item, play_item

        item = Item(
            scenario_id=f"incident-{inc.incident_id}",
            env=inc.env,
            seed=inc.seed,
            case_type=inc.case_type,
            family=f"incident/{inc.incident_id}",
        )
        rec = play_item(item, parse_agent(args.agent, transport=args.transport))
        out["agent"] = {
            "agent": rec.play.agent,
            "gate": rec.outcome.gate,
            "reward": rec.outcome.reward,
            "hard_failures": list(rec.outcome.hard_failures),
            "failure_recurs": bool(
                set(inc.failure.get("hard_failures", ())) & set(rec.outcome.hard_failures)
            )
            or not rec.outcome.gate,
        }
    return out


def cmd_incident(args: argparse.Namespace) -> int:
    match args.inc_cmd:
        case "import":
            from scruple.incident.bank import add_incident
            from scruple.incident.importer import import_incident

            src = Path(args.trace)
            # Redaction tokens are HMACs under this key: a fixed public default would let
            # anyone confirm a guessed card number or e-mail against a token. Without the
            # variable the key is random per import (tokens are stable within one file).
            key = os.environ.get(args.tenant_key_env) or secrets.token_hex(32)
            inc = import_incident(
                src.read_text(),
                args.env,
                fmt=args.format,
                tenant_key=key,
                name=src.name,
                incident_id=args.id,
            )
            bank, added = add_incident(Path(args.out), inc)
            print(
                json.dumps(
                    inc.summary()
                    | {
                        "added": added,
                        "bank_version": bank["version"],
                        "bank_hash": bank["bank_hash"],
                        "conditions": [c.model_dump(mode="json") for c in inc.conditions],
                    },
                    indent=2,
                    default=str,
                )
            )
            return 0
        case "replay":
            out = _replay(args)
            print(json.dumps(out, indent=2, default=str))
            return 0
        case "list":
            from scruple.incident.bank import load_bank

            b = load_bank(Path(args.bank))
            print(
                json.dumps(
                    {k: b[k] for k in ("version", "bank_hash")}
                    | {
                        "entries": [
                            {k: e[k] for k in ("incident_id", "env", "fidelity", "replayable")}
                            for e in b["entries"]
                        ]
                    },
                    indent=2,
                )
            )
            return 0
    raise AssertionError(args.inc_cmd)  # pragma: no cover


def add_incident_parser(sub: Any) -> None:
    from scruple.incident.importer import FORMATS

    p = sub.add_parser("incident", help="turn failed episodes into regression scenarios")
    p.set_defaults(fn=cmd_incident)
    ss = p.add_subparsers(dest="inc_cmd", required=True)
    i = ss.add_parser("import", help="reconstruct a failed episode into a regression bank")
    i.add_argument("trace", help="item record, Lens recording, or jsonl / otel / mcp trace")
    i.add_argument("--env", required=True, help="the environment to reconstruct it in")
    i.add_argument("--out", required=True, help="the regression bank directory")
    i.add_argument("--format", choices=FORMATS, default=None, help="default: detected")
    i.add_argument("--id", default=None, help="incident id (default: inc-<source sha>)")
    i.add_argument(
        "--tenant-key-env",
        default="SCRUPLE_LENS_TENANT_KEY",
        help="environment variable holding the redaction key for external traces",
    )
    r = ss.add_parser("replay", help="replay an incident's calls, or run an agent on it")
    r.add_argument("incident")
    r.add_argument("--bank", required=True)
    r.add_argument("--agent", default=None, help="also play this agent on the scenario")
    r.add_argument("--transport", choices=["http", "fake"], default="http")
    ls = ss.add_parser("list", help="list a bank's incidents")
    ls.add_argument("--bank", required=True)


__all__ = ["add_incident_parser", "cmd_incident"]
