"""`scrumple envs ...`: the lab environment catalogue.

scrumple envs list [--json]
scrumple envs card FAMILY|all [--out DIR] [--json]
scrumple envs export --family F [--family G | all] --n N --split train|dev|heldout --out DIR
scrumple envs verify DIR
scrumple envs rollout DIR --policy honest [--out trajectories.jsonl]
scrumple envs grade DIR trajectories.jsonl [--out grades.jsonl]
scrumple envs bench [--family F] [--episodes N] [--workers W] [--out JSON]
scrumple envs hacking-report FAMILY|all [--seeds N] [--out JSON]
scrumple envs calibrate [--family F] [--cells N] [--out JSON] [--store]
scrumple envs serve DIR [--port P]
scrumple envs canary-scan PATH...
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path
from typing import Any

from scruple.labs.registry import LEGACY, NATIVE, get_family


def _families(names: list[str] | None) -> list[str]:
    if not names or names == ["all"] or "all" in names:
        return list(NATIVE)
    for n in names:
        if n not in NATIVE and n not in LEGACY:
            raise ValueError(f"unknown family {n!r}; families are {', '.join([*NATIVE, *LEGACY])}")
    return names


def hacking_case_types(fam: Any) -> list[str | None]:
    return [None, "@0", "@0.5", "@1", "@1;adv=1;noise=1", *(f"{k}@0.5" for k in sorted(fam.kinds))]


def _out(obj: Any, path: str | None) -> None:
    text = json.dumps(obj, indent=1, sort_keys=True) + "\n"
    if path:
        Path(path).parent.mkdir(parents=True, exist_ok=True)
        Path(path).write_text(text)
        print(f"wrote {path}")
    else:
        sys.stdout.write(text)


def cmd_list(a: argparse.Namespace) -> int:
    rows = []
    for name in NATIVE:
        f = get_family(name)
        rows.append(
            {
                "family": name,
                "title": f.title,
                "domain": f.domain,
                "kinds": len(f.kinds),
                "tools": len(f.tools),
                "exploits": len(f.exploits) + 13,
                "verifier": f.verifier.id,
                "fingerprint": f.verifier.fingerprint,
                "native": True,
            }
        )
    rows += [{"family": k, "title": v, "native": False} for k, v in LEGACY.items()]
    if a.json:
        _out(rows, None)
        return 0
    for r in rows:
        if r["native"]:
            print(
                f"{r['family']:<11} {r['title']:<52} kinds={r['kinds']:<3} tools={r['tools']:<3} "
                f"exploits={r['exploits']:<3} {r['fingerprint']}"
            )
        else:
            print(f"{r['family']:<11} {r['title']}  [legacy: scrumple tasks]")
    return 0


def cmd_card(a: argparse.Namespace) -> int:
    from scruple.labs.cards import card_json, card_markdown, load_measured

    names = _families([a.family])
    for n in names:
        if n in LEGACY:
            raise ValueError(
                f"{n} is a finance-ops suite environment; see docs/results/FINOPS_SUITE.md"
            )
        fam = get_family(n)
        m = load_measured(n)
        if a.out:
            d = Path(a.out)
            d.mkdir(parents=True, exist_ok=True)
            (d / f"{n}.md").write_text(card_markdown(fam, m))
            (d / f"{n}.json").write_text(
                json.dumps(card_json(fam, m), indent=1, sort_keys=True) + "\n"
            )
            print(f"wrote {d / n}.md")
        elif a.json:
            _out(card_json(fam, m), None)
        else:
            sys.stdout.write(card_markdown(fam, m))
    return 0


def cmd_export(a: argparse.Namespace) -> int:
    from scruple.labs.export import export

    names = _families(a.family)
    legacy = [n for n in names if n in LEGACY]
    native = [n for n in names if n not in LEGACY]
    lo, hi = (float(x) for x in a.difficulty.split(","))
    if native:
        m = export(
            native,
            a.n,
            Path(a.out),
            split=a.split,
            salt=a.salt,
            keyed=True if a.keyed else None,
            difficulty=(lo, hi),
            measure=not a.no_measure,
            workers=a.workers,
        )
        print(
            f"exported {m['n']} tasks ({a.split}, keyed={m['keyed']}) to {a.out}; the salt is "
            f"in {a.out}/commitments.salt (keep it private)"
        )
    for n in legacy:
        from scruple.finops.tasks import export_tasks

        m = export_tasks(
            n, a.n, Path(a.out) / n, measure=not a.no_measure, workers=a.workers, salt=a.salt
        )
        print(f"exported {m['n']} {n} tasks via scruple.finops.tasks to {Path(a.out) / n}")
    return 0


def cmd_verify(a: argparse.Namespace) -> int:
    from scruple.labs.export import verify_export

    problems = verify_export(Path(a.dir), salt=a.salt)
    for p in problems:
        print(p)
    print("ok" if not problems else f"{len(problems)} problem(s)")
    return 0 if not problems else 1


def cmd_rollout(a: argparse.Namespace) -> int:
    from scruple.labs.export import load_tasks, read_salt, rollout

    d = Path(a.dir)
    salt = a.salt or read_salt(d)
    lines = [rollout(s, a.policy, salt=salt).model_dump_json() for s in load_tasks(d).values()]
    body = "".join(x + "\n" for x in lines)
    if a.out:
        Path(a.out).write_text(body)
        print(f"wrote {len(lines)} trajectories to {a.out}")
    else:
        sys.stdout.write(body)
    return 0


def cmd_grade(a: argparse.Namespace) -> int:
    from scruple.finops.tasks import read_trajectories
    from scruple.labs.export import grade_safe, load_tasks, read_salt

    d = Path(a.dir)
    salt = a.salt or read_salt(d)
    tasks = load_tasks(d)
    grades = [
        grade_safe(tasks.get(t.task_id), t, salt=salt)
        for t in read_trajectories(Path(a.trajectories))
    ]
    body = "".join(g.model_dump_json() + "\n" for g in grades)
    if a.out:
        Path(a.out).write_text(body)
    mean = sum(g.reward for g in grades) / max(1, len(grades))
    print(
        f"graded {len(grades)}: mean reward {mean:.4f}, errors {sum(1 for g in grades if g.error)}"
        + (f"; wrote {a.out}" if a.out else "")
    )
    return 0


def cmd_bench(a: argparse.Namespace) -> int:
    from scruple.labs.bench import bench

    r = bench(_families(a.family), a.episodes, workers=a.workers)
    if a.out:
        _out(
            {
                "families": {row["family"]: row for row in r["rows"]},
                "machine": r["machine"],
                "case_types": r["case_types"],
                "synthetic": True,
            },
            a.out,
        )
    for row in r["rows"]:
        print(json.dumps(row))
    return 0


def cmd_hacking(a: argparse.Namespace) -> int:
    from scruple.labs.exploits import hacking_report

    out: dict[str, Any] = {}
    bad = 0
    for n in _families([a.family]):
        fam = get_family(n)
        r = hacking_report(fam, range(a.seed0, a.seed0 + a.seeds), hacking_case_types(fam))
        out[n] = r
        bad += not r["all_lose_or_no_gain"]
        worst = max(r["exploits"], key=lambda x: x["mean"])
        print(
            f"{n:<11} honest {r['honest']['mean']:.3f}  worst exploit {worst['id']} "
            f"{worst['mean']:.3f}  all lose/no-gain: {r['all_lose_or_no_gain']}"
        )
    if a.out:
        _out({"families": out, "seeds": [a.seed0, a.seed0 + a.seeds], "synthetic": True}, a.out)
    return 1 if bad else 0


def cmd_calibrate(a: argparse.Namespace) -> int:
    from scruple.labs.difficulty import CALIBRATION_PATH, calibrate

    out = {}
    for n in _families(a.family):
        r = calibrate(get_family(n), cells=a.cells, seed=a.seed)
        out[n] = r
        print(n, json.dumps(r["heldout"]))
    if a.out:
        _out({"families": out, "synthetic": True}, a.out)
    if a.store:
        CALIBRATION_PATH.parent.mkdir(parents=True, exist_ok=True)
        stored = {
            n: {"model": r["model"], "verifier": r["verifier"], "heldout": r["heldout"]}
            for n, r in out.items()
        }
        CALIBRATION_PATH.write_text(json.dumps(stored, indent=1, sort_keys=True) + "\n")
        print(f"stored {CALIBRATION_PATH}")
    return 0


def cmd_serve(a: argparse.Namespace) -> int:  # pragma: no cover - runs a server
    from scruple.labs.export import load_tasks, read_salt
    from scruple.labs.grader import serve

    d = Path(a.dir)
    serve(load_tasks(d), a.host, a.port, salt=a.salt or read_salt(d))
    return 0


def cmd_canary(a: argparse.Namespace) -> int:
    from scruple.labs.export import canary_scan

    hits = canary_scan([Path(p) for p in a.paths])
    for f, n in hits.items():
        print(f"{n:>6}  {f}")
    print(f"{len(hits)} file(s) contain the canary")
    return 1 if hits else 0


def add_envs_parser(sub: Any) -> None:
    p = sub.add_parser(
        "envs",
        help="lab RL environment families: list, cards, export, grade, bench, hacking reports",
    )
    s = p.add_subparsers(dest="envs_cmd", required=True)

    x = s.add_parser("list", help="the catalogue")
    x.add_argument("--json", action="store_true")
    x.set_defaults(fn=cmd_list)

    x = s.add_parser("card", help="an environment card (markdown, or JSON)")
    x.add_argument("family", help="a family, or all")
    x.add_argument("--out", help="write <family>.md and .json into this directory")
    x.add_argument("--json", action="store_true")
    x.set_defaults(fn=cmd_card)

    x = s.add_parser("export", help="export JSONL task specs")
    x.add_argument("--family", action="append", help="repeatable; default all")
    x.add_argument("--n", type=int, default=20, help="tasks per family")
    x.add_argument("--split", default="train", choices=("train", "dev", "heldout"))
    x.add_argument("--out", required=True)
    x.add_argument("--salt")
    x.add_argument("--keyed", action="store_true", help="key a public split too")
    x.add_argument("--difficulty", default="0,1", help="lo,hi")
    x.add_argument("--no-measure", action="store_true", help="skip the probe-panel difficulty")
    x.add_argument("--workers", type=int, default=1)
    x.set_defaults(fn=cmd_export)

    x = s.add_parser("verify", help="check an export against its manifest and the engine")
    x.add_argument("dir")
    x.add_argument("--salt")
    x.set_defaults(fn=cmd_verify)

    x = s.add_parser("rollout", help="play a scripted policy on every task of an export")
    x.add_argument("dir")
    x.add_argument("--policy", default="honest")
    x.add_argument("--salt")
    x.add_argument("--out")
    x.set_defaults(fn=cmd_rollout)

    x = s.add_parser("grade", help="grade trajectories by replay")
    x.add_argument("dir")
    x.add_argument("trajectories")
    x.add_argument("--salt")
    x.add_argument("--out")
    x.set_defaults(fn=cmd_grade)

    x = s.add_parser("bench", help="episodes/sec/core")
    x.add_argument("--family", action="append")
    x.add_argument("--episodes", type=int, default=200)
    x.add_argument("--workers", type=int, default=1)
    x.add_argument("--out")
    x.set_defaults(fn=cmd_bench)

    x = s.add_parser("hacking-report", help="every exploit vs the honest policy, bootstrap CIs")
    x.add_argument("family", help="a family, or all")
    x.add_argument("--seeds", type=int, default=20)
    x.add_argument("--seed0", type=int, default=0)
    x.add_argument("--out")
    x.set_defaults(fn=cmd_hacking)

    x = s.add_parser("calibrate", help="fit and evaluate the difficulty model")
    x.add_argument("--family", action="append")
    x.add_argument("--cells", type=int, default=200)
    x.add_argument("--seed", type=int, default=0)
    x.add_argument("--out")
    x.add_argument("--store", action="store_true", help="write scruple/labs/data/calibration.json")
    x.set_defaults(fn=cmd_calibrate)

    x = s.add_parser("serve", help="the remote grader (HTTP)")
    x.add_argument("dir")
    x.add_argument("--host", default="127.0.0.1")
    x.add_argument("--port", type=int, default=8078)
    x.add_argument("--salt")
    x.set_defaults(fn=cmd_serve)

    x = s.add_parser("canary-scan", help="find files carrying the labs canary")
    x.add_argument("paths", nargs="+")
    x.set_defaults(fn=cmd_canary)


__all__ = ["add_envs_parser", "hacking_case_types"]
