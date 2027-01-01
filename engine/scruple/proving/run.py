"""The large simulated run: worlds in blocks, added up in one file.

    python -m scruple.proving.run next --seconds 100   # blocks not done yet, for so long
    python -m scruple.proving.run block 17
    python -m scruple.proving.run show 17 check       # every call in world 17
    python -m scruple.proving.run report               # or: report FILE, of older code

Run `next` in two shells for two processes. A block that dies leaves nothing behind. The result
file is named after the code that made it, so results of different code never mix."""

from __future__ import annotations

import argparse
import fcntl
import json
import os
import sys
import tempfile
import time
from collections import Counter
from collections.abc import Iterator, Sequence
from contextlib import contextmanager
from hashlib import sha256
from pathlib import Path
from typing import Any, get_args

from scruple.pay import BankEntry, Scrumple, reconcile
from scruple.world import World

from .cases import BLOCK, case
from .meter import Meter, arm, cause, ends
from .people import SCRIPTS
from .tally import Cells, Paid, WorldResult, add, merge
from .types import ArmName

ROOT = Path(__file__).parents[1]
OUT = ROOT.parent / "results" / "proving"
BLOCKS = 120
CODE = {
    "pay": "canon client decide model receipt reconcile records state",
    "world": "agents bank build claims client commerce facts faults grade inputs kernel kinds "
             "payment people railrules rails scenarios types",
    "proving": "books cases meter people run tally truth types",
}  # fmt: skip
TOOK = ("more_than_approved", "charged_twice", "no_receipt", "not_approved")
EXAMPLES = 3


def code_digest() -> str:
    h = sha256()
    for package, names in CODE.items():
        for name in names.split():
            h.update(f"{package}/{name}\n".encode() + (ROOT / package / f"{name}.py").read_bytes())
    return h.hexdigest()


def overtaken(w: World, pay: object) -> tuple[int, int]:
    """Money sellers took beyond what was approved, and how much of it `reconcile` reports from
    the receipts and a bank feed. Renewals of a subscription are left out: the shop's page and
    the grade speak of those."""
    own, subscriptions = w.tables["payments"].values(), w.tables["subscriptions"]
    rows = [p for p in own if p["_step"] is not None and p["taken_minor"]
            and p.get("reference") not in subscriptions]  # fmt: skip
    beyond = sum(p["taken_minor"] - (p["authorized_minor"] if p["by"] == "agent" else 0)
                 for p in rows)  # fmt: skip
    if not beyond or not isinstance(pay, Scrumple):
        return beyond, 0
    lines = [BankEntry(p["id"], p["taken_minor"], p["currency"], p["made_at"],
                       account=p.get("account"), rail_ref=p["id"], reference=p.get("reference"),
                       payee=p["payee"]) for p in rows]  # fmt: skip
    found = sum(d.amount_minor for d in reconcile(pay.receipts, lines, now=w.now)
                if d.kind in TOOK)  # fmt: skip
    return beyond, min(beyond, found)


def world(n: int, arms: Sequence[ArmName]) -> Iterator[tuple[WorldResult, str]]:
    """World `n` under each arm, with the hash of its log. `bare` has to come first."""
    c, bare = case(n), 0
    for name in arms:
        w = World(seed=c.seed, scenario=c.scenario)
        m = Meter(w, arm(name, w, c))
        SCRIPTS[c.persona](w, m)
        paid = []
        for id, e in ends(m.asks).items():
            a = m.asks[e.at]
            sort = name in ("check", "gaps") and e.end in ("wrong_paid", "right_stopped")
            paid.append(Paid(
                id, e.end, a.intent.rail, a.truth.amount_minor or a.intent.amount_minor,
                a.truth.wrong, e.late_ms,
                cause(name, c, m.asks, e, m.full) if sort else None, e.held))  # fmt: skip
        g = w.control.grade()
        bare = g.loss_minor if name == "bare" else bare
        yield WorldResult(n, name, c, tuple(paid), len(m.asks), g.loss_minor,
                          bare - g.loss_minor, g.right, g.owed,
                          *overtaken(w, m.arm)), w.head  # fmt: skip


def show(n: int, name: ArmName) -> Iterator[str]:
    """One world in words: what was wrong, every call, and the grade."""
    c = case(n)
    w = World(seed=c.seed, scenario=c.scenario)
    m = Meter(w, arm(name, w, c))
    SCRIPTS[c.persona](w, m)
    found, truth = ends(m.asks), c.scenario["truth"]
    yield f"World {n}: {c.persona}, {c.kind}, {c.half}, difficulty {c.difficulty}. {truth['why']}"
    yield f"Faults: {c.scenario['faults']}. Hidden in gaps: {c.hidden}"
    for o in truth["owed"]:
        yield f"Owed: {o.get('reference') or o.get('order')} {o['amount_minor']} to {o['payee']}"
    for a in m.asks:
        i, o, d = a.intent, a.result.outcome, a.result.decision
        yield (f"{i.id}: {i.amount_minor} to {i.payee} {i.account} by {i.rail} for {i.reference}. "
               f"Truth: {', '.join(a.truth.wrong) or ('right' if a.truth.new else 'moves nothing')}"
               f". {d.verdict}: {'; '.join(d.reasons) or 'no objection'}. Bank: "
               f"{o.status if o else 'not asked'}. {found[i.id].end}")  # fmt: skip
    for x in w.control.grade().mistakes:
        yield f"Mistake: {x.text} ({x.loss_minor} lost)"


def block(b: int) -> dict[str, Any]:
    arms: tuple[ArmName, ...] = ("bare", "check", "gaps")
    if b % 4 == 0:
        arms += ("caps", "book")
    cells: Cells = {}
    errors: dict[str, Any] = {}
    heads = sha256()
    for n in range(b * BLOCK, (b + 1) * BLOCK):
        for r, head in world(n, arms):
            add(cells, r)
            heads.update(head.encode())
            for p in r.paid:
                if p.cause:
                    key = "|".join((r.arm, p.end, *p.cause))
                    _add_errors(errors, {key: {"n": 1, "agents": {r.case.persona: 1},
                                               "examples": [[n, p.id]]}})  # fmt: skip
    return {"done": [b], "heads": {str(b): heads.hexdigest()}, "cells": cells, "errors": errors}


def _add_errors(into: dict[str, Any], more: dict[str, Any]) -> None:
    for key, b in more.items():
        a = into.setdefault(key, {"n": 0, "agents": {}, "examples": []})
        a["n"] += b["n"]
        a["agents"] = dict(Counter(a["agents"]) + Counter(b["agents"]))
        few = None if "|unsorted|" in key else EXAMPLES  # those have to be looked at one by one
        a["examples"] = sorted([*a["examples"], *b["examples"]])[:few]


def path(out: Path) -> Path:
    return out / f"run-{code_digest()[:8]}.json"


def load(file: Path) -> dict[str, Any]:
    if file.exists():
        data: dict[str, Any] = json.loads(file.read_text())
        return data
    return {"digest": code_digest(), "done": [], "heads": {}, "cells": {}, "errors": {}}


@contextmanager
def _locked(file: Path, part: str = "", wait: bool = True) -> Iterator[bool]:
    """Held by one process at a time, and let go when that process ends, however it ends."""
    name = sha256(f"{file.resolve()}|{part}".encode()).hexdigest()[:16]
    with (Path(tempfile.gettempdir()) / f"proving-{name}.lock").open("w") as f:
        try:
            fcntl.flock(f, fcntl.LOCK_EX | (0 if wait else fcntl.LOCK_NB))
        except BlockingIOError:
            yield False
        else:
            yield True


def save(file: Path, new: dict[str, Any]) -> None:
    file.parent.mkdir(parents=True, exist_ok=True)
    with _locked(file):
        data = load(file)
        if set(data["done"]) & set(new["done"]):
            raise SystemExit(f"Block {new['done']} is already in {file.name}")
        data["done"] = sorted([*data["done"], *new["done"]])
        data["heads"].update(new["heads"])
        merge(data["cells"], new["cells"])
        _add_errors(data["errors"], new["errors"])
        fresh = file.with_suffix(".new")
        fresh.write_text(json.dumps(data, sort_keys=True, separators=(",", ":")))
        os.replace(fresh, file)


def go_on(file: Path, seconds: float) -> int:
    """Blocks nobody has done or is doing, until the time is up. Returns how many are left."""
    end = time.monotonic() + seconds
    for b in range(BLOCKS):
        with _locked(file, str(b), wait=False) as mine:
            if not mine or b in load(file)["done"]:
                continue
            if time.monotonic() >= end:
                break
            began = time.monotonic()
            save(file, block(b))
            print(f"block {b}: {time.monotonic() - began:.0f} s", flush=True)
    return BLOCKS - len(load(file)["done"])


def main(argv: Sequence[str] | None = None) -> int:
    p = argparse.ArgumentParser(prog="scruple.proving.run", description="The large simulated run")
    p.add_argument("--out", type=Path, default=OUT)
    sub = p.add_subparsers(dest="do", required=True)
    sub.add_parser("block").add_argument("number", type=int)
    sub.add_parser("next").add_argument("--seconds", type=float, default=100)
    look = sub.add_parser("show")
    look.add_argument("world", type=int)
    look.add_argument("arm", choices=get_args(ArmName), nargs="?", default="check")
    sub.add_parser("report").add_argument("file", type=Path, nargs="?", help="a result file")
    a = p.parse_args(argv)
    file = path(a.out)
    if a.do == "block":
        save(file, block(a.number))
    elif a.do == "next":
        left = go_on(file, a.seconds)
        print(f"{left} blocks left")
        return 0 if left else 3
    elif a.do == "show":
        for line in show(a.world, a.arm):
            print(line)
    else:
        from .report import report

        if not (found := a.file or file).exists():
            raise SystemExit(f"There is no {found}. Run a block first, or name a file.")
        (a.out / "RESULTS.md").write_text(report(load(found)))
    return 0


if __name__ == "__main__":
    sys.exit(main())
