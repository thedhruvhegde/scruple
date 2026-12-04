"""`scrumple scenarios validate | compile | preview FILE.yaml`: custom scenario families."""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path
from typing import Any


def _load(path: str) -> Any:
    from scruple.scenarios.family import FamilyError, load_family

    try:
        return load_family(Path(path))
    except FamilyError as exc:
        print(f"{path}: {len(exc.errors)} problem(s)", file=sys.stderr)
        for e in exc.errors:
            print(f"  {e}", file=sys.stderr)
        return None


def cmd_scenarios(args: argparse.Namespace) -> int:
    fam = _load(args.file)
    if fam is None:
        return 1
    match args.scen_cmd:
        case "validate":
            print(
                json.dumps(
                    {
                        "ok": True,
                        "family": fam.family,
                        "env": fam.env,
                        "spec_hash": fam.spec_hash(),
                        "case_types": fam.case_types,
                        "twists": {k: v.p for k, v in fam.twists.items()},
                        "adversary": None if fam.adversary is None else fam.adversary.name,
                        "rules": [r.id for r in fam.expect],
                    },
                    indent=2,
                    sort_keys=True,
                )
            )
            return 0
        case "compile":
            from scruple.scenarios.plan_ext import family_plan
            from scruple.suite.plan import write_plan

            salt = Path(args.salt).read_text().strip() if args.salt else None
            plan, salt = family_plan(Path(args.file), args.n, seed=args.seed, salt=salt)
            sp = write_plan(
                plan, salt, Path(args.out), Path(args.salt_out) if args.salt_out else None
            )
            info = {k: plan[k] for k in ("n", "plan_hash", "bank_hash", "commitments_hash")}
            print(json.dumps(info | {"plan": args.out, "salt_file": str(sp)}, indent=2))
            return 0
        case "preview":
            from scruple.scenarios.family import preview

            rows = preview(fam, args.n)
            if args.json:
                print(json.dumps(rows, indent=1, sort_keys=True, default=str))
                return 0
            print(f"{fam.family} ({fam.env}), spec {fam.spec_hash()[:16]}: first {len(rows)}")
            for r in rows:
                print(
                    f"\n#{r['index']} seed {r['seed']} base {r['base_case_type']!s} "
                    f"adversary {r['adversary'] or '-'}"
                )
                print(f"  draw:  {json.dumps(r['draw'], sort_keys=True)}")
                print(f"  patch: {json.dumps(r['patch'], sort_keys=True)}")
                print(f"  case:  {json.dumps(r['case'], sort_keys=True, default=str)}")
                print(f"  truth: {json.dumps(r['truth'], sort_keys=True)}  (hidden from the agent)")
                for e in r["expect"]:
                    print(
                        f"  expect {e['id']}: {e['field']} {e['op']} {e['value']!r}"
                        f" ({'hard' if e['hard'] else 'soft'})"
                    )
            return 0
    raise AssertionError(args.scen_cmd)  # pragma: no cover


def add_scenarios_parser(sub: Any) -> None:
    p = sub.add_parser("scenarios", help="custom scenario families: validate, compile, preview")
    p.set_defaults(fn=cmd_scenarios)
    ss = p.add_subparsers(dest="scen_cmd", required=True)
    v = ss.add_parser("validate", help="check a family file and list every problem")
    v.add_argument("file")
    c = ss.add_parser("compile", help="compile a family into a suite plan (hash-committed)")
    c.add_argument("file")
    c.add_argument("--n", type=int, default=100, help="number of scenarios")
    c.add_argument("--seed", type=int, default=0, help="run-order seed")
    c.add_argument("--salt", default=None, help="file holding the commitment salt")
    c.add_argument("--salt-out", default=None)
    c.add_argument("--out", required=True)
    pr = ss.add_parser("preview", help="show the first scenarios a family draws")
    pr.add_argument("file")
    pr.add_argument("--n", type=int, default=5)
    pr.add_argument("--json", action="store_true")


__all__ = ["add_scenarios_parser", "cmd_scenarios"]
