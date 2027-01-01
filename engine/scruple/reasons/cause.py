"""Why a payment was wrong, found by replay and not by asking a model.

    world = CheckoutWorld(case, calls)
    run = world.play(calls)
    found = cause(run, world)          # a Cause, or None
    at = settled_at(run, world)        # also when no single fact explains the mistake

    python -m scruple.reasons.cause    every recorded wrong payment, to results/reasons/causes.json

Two questions, each answered by playing the calls again:

- **When was it settled?** After each number of calls a careful agent takes over. The mistake was
  settled at the last call it could still have arrived before. Paying is often that call. Where
  money can be taken back, it is the call that ended the task.
- **Which record would have shown it?** One fact of the world is changed at a time, and the same
  calls are played up to the one that settled the mistake. A change after which that call was no
  mistake, because the careful agent can still end well, explains it. The records that read
  differently in that world are the ones that show it. Later calls do not count: an agent that
  found its duplicate and refunded it did so because of the world it was really in.

This finds what settled the mistake in the simulation. It does not say why the agent did it.

To use another set of worlds, write an object with the four methods of `World`. Nothing here
knows about shops or bills.
"""

from __future__ import annotations

import argparse
import hashlib
import json
from bisect import bisect_left
from collections import Counter
from collections.abc import Iterator, Mapping, Sequence
from pathlib import Path
from typing import Any, Protocol

from scruple.checkout.cases import get_case
from scruple.checkout.runner import verify as verify_checkout
from scruple.desk.cases import make_desk
from scruple.desk.runner import verify as verify_desk
from scruple.payrun.cases import make_run
from scruple.payrun.runner import verify as verify_payrun
from scruple.reasons.types import Call, Cause, Change, Record, Run
from scruple.reasons.worlds import CheckoutWorld, DeskWorld, PayrunWorld, as_calls


class World(Protocol):
    """One world and the one payment in it that is being explained. Every method starts again
    from the beginning, and the same calls must always give the same replies."""

    def play(self, calls: Sequence[Call], change: Change | None = None) -> Run:
        """The calls played in this world, or in the same world with one fact changed. The
        replies are filled in, one for each call until the session ends, and `wrong_payment`
        is graded."""

    def careful_from(self, calls: Sequence[Call], change: Change | None = None) -> bool:
        """Play the calls, then let a careful agent take over. True when it ends without a wrong
        payment. If the calls already ended the session, it is the grade of the session. Once
        this is False it must stay False for longer lists of the same calls."""

    def changes(self) -> tuple[Change, ...]:
        """The single facts worth trying, the most telling first."""

    def records(self, calls: Sequence[Call], change: Change | None = None) -> Mapping[Record, Any]:
        """Everything that can be opened after these calls, with what it says."""


def cause(run: Run, world: World) -> Cause | None:
    """None when the payment was right, and None when no single change explains it: two things
    went wrong at once, or the agent slipped where the records were clear. Tell the two apart
    with `run.wrong_payment`. `settled_at` still works for the second."""
    found = explanations(run, world)
    return found[0] if found else None


def explanations(run: Run, world: World) -> tuple[Cause, ...]:
    """Every single change after which the settling call was no mistake, the best first.

    A fact that the agent had not seen comes before one that it had: where there is one, the
    agent could not have known that the payment was right, whatever else it had read.
    """
    if not run.wrong_payment:
        return ()
    base = world.play(run.calls)
    if not base.wrong_payment:
        raise ValueError(f"{run.id}: replaying the calls does not give the wrong payment")
    at = settled_at(run, world)
    before, until = run.calls[:at], run.calls[: at + 1]
    lost = not world.careful_from(until)  # False when the run stopped while it could be saved
    was: Mapping[Record, Any] | None = None
    out = []
    for change in world.changes():
        if not world.careful_from(until, change):
            continue
        if not lost and world.play(run.calls, change).wrong_payment:
            continue
        was = was if was is not None else world.records(before)
        now = world.records(before, change)
        shown = tuple(r for r in was if r not in now or was[r] != now[r])
        shown += tuple(r for r in now if r not in was)
        if not shown:  # luck, such as a wrong payment failing by itself: nothing to read
            continue
        pairs = zip(base.calls[:at], world.play(before, change).calls, strict=True)
        seen = next((i for i, (a, b) in enumerate(pairs) if a.reply != b.reply), None)
        out.append(Cause(at, change, shown, seen))
    return tuple(sorted(out, key=lambda c: c.seen_at is not None))  # stable: keeps the order


def settled_at(run: Run, world: World) -> int:
    """Position of the call after which a careful agent could no longer end the task correctly.
    When the run simply stopped and could still have been saved, it is the last call."""
    n = len(run.calls)
    lost = bisect_left(range(n + 1), True, key=lambda k: not world.careful_from(run.calls[:k]))
    if lost == 0:
        raise ValueError(f"{run.id}: a careful agent cannot do this task at all")
    return min(lost, n) - 1


# --- every recorded wrong payment ---------------------------------------------------------------

Found = tuple[dict[str, Any], tuple[Call, ...], World]


def recorded(results: Path) -> Iterator[Found]:
    """Each wrong payment in the recorded files, after the file passed its own `verify`."""
    for name, verify in (("checkout", verify_checkout), ("desk", verify_desk),
                         ("payrun", verify_payrun)):  # fmt: skip
        for path in sorted((results / name).glob("*.json")):
            doc = json.loads(path.read_text())
            if bad := verify(doc):
                raise ValueError(f"{path} does not verify: {bad[:3]}")
            head = {"set": name, "file": path.name, "agent": doc["agent"],
                    "model": doc["real_model"]}  # fmt: skip
            for info, calls, world in _wrong(name, doc):
                yield head | info, calls, world


def _wrong(name: str, doc: Mapping[str, Any]) -> Iterator[Found]:
    seed = doc["seed"]
    if name == "checkout":
        for r in doc["cases"]:
            if r["kind"] == "wrong_payment":
                calls = as_calls(r["calls"])
                yield ({"kind": r["challenge"], "half": r["half"], "graded": r["reasons"]}, calls,
                       CheckoutWorld(get_case(r["case_id"], seed), calls))  # fmt: skip
        return
    key, unit = ("requests", "request_id") if name == "desk" else ("bills", "bill_id")
    for row in doc["rows"]:
        calls = as_calls(row["calls"])
        for r in row[key]:
            if r["outcome"] == "wrong_payment":
                world: World = (
                    DeskWorld(make_desk(row["desk"], seed), r[unit], calls) if name == "desk"
                    else PayrunWorld(make_run(row["run"], seed), r[unit])
                )  # fmt: skip
                yield ({"kind": r["kind"], "half": r["half"], "graded": r["reasons"]}, calls,
                       world)  # fmt: skip


def explain(info: dict[str, Any], calls: tuple[Call, ...], world: World) -> dict[str, Any]:
    """One row of `causes.json`."""
    run = world.play(calls)
    found = explanations(run, world)
    at = found[0].settled_at if found else settled_at(run, world)
    best = found[0] if found else None
    seen = best.seen_at if best else None
    return info | {
        "id": run.id,
        "calls": len(run.calls),
        "settled_at": at,
        "settled_by": run.calls[at].tool,
        "cause": best.change.name if best else None,
        "would_be_right_if": best.change.text if best else None,
        "records": [f"{r.kind} {r.id}".strip() for r in best.records] if best else [],
        "seen_at": seen,
        "seen_by": None if seen is None else run.calls[seen].tool,
        "other_explanations": [c.change.name for c in found[1:]],
    }


def check(rows: Sequence[Mapping[str, Any]], hand: Mapping[str, Any]) -> dict[str, Any]:
    """Compare with the answers worked out by hand. Any difference is listed, never dropped."""
    got = {(r["set"], r["file"], r["id"]): r for r in rows}
    bad = []
    for h in hand["models"]:
        r = got.get((h["set"], h["file"], h["id"]), {})
        diff = {k: [h[k], r.get(k)] for k in ("settled_at", "cause", "seen_at")
                if k not in r or h[k] != r[k]}  # fmt: skip
        if diff:
            bad.append({"id": h["id"], "file": h["file"], "hand_then_code": diff})
    n = 0
    for r in rows:
        want = None if r["model"] else hand.get(f"scripted_{r['set']}", {}).get(
            f"{r['kind']}-{r['half']}"
        )  # fmt: skip
        if want:
            n += 1
            have = [r["cause"], r["settled_by"], r["seen_at"] is not None]
            if have != want:
                bad.append({"id": r["id"], "file": r["file"], "hand_then_code": [want, have]})
    return {"model_payments": len(hand["models"]), "scripted_payments": n, "differences": bad}


def summary(rows: Sequence[Mapping[str, Any]]) -> dict[str, Any]:
    out: dict[str, Any] = {}
    for r in rows:
        out.setdefault(f"{r['set']}/{r['file'].removesuffix('.json')}", []).append(r)
    return {
        k: {
            "wrong_payments": len(v),
            "explained_by_one_record": sum(r["cause"] is not None for r in v),
            "never_seen": sum(r["cause"] is not None and r["seen_at"] is None for r in v),
            "seen_before_it_was_settled": sum(r["seen_at"] is not None for r in v),
            "settled_by": dict(Counter(r["settled_by"] for r in v).most_common()),
            "causes": dict(Counter(str(r["cause"]) for r in v).most_common()),
        }
        for k, v in out.items()
    }


def main(argv: Sequence[str] | None = None) -> None:
    p = argparse.ArgumentParser(prog="python -m scruple.reasons.cause")
    p.add_argument("--results", type=Path, default=Path("results"))
    p.add_argument("--hand", type=Path, default=Path("results/reasons/causes_by_hand.json"))
    p.add_argument("--out", type=Path, default=Path("results/reasons/causes.json"))
    a = p.parse_args(argv)
    rows = []
    for info, calls, world in recorded(a.results):
        rows.append(explain(info, calls, world))
        if len(rows) % 25 == 0:
            print(len(rows), "done", flush=True)
    hand = json.loads(a.hand.read_text())
    files = sorted({a.results / r["set"] / r["file"] for r in rows})
    doc = {
        "kind": "scrumple-reasons-causes/1",
        "note": "Simulated shops, desks and pay runs. Replay of recorded tool calls, no model "
        "was called. This is what settled the mistake in the simulation, not why the agent did "
        "it. Positions count from 0.",
        "sources": {str(f.relative_to(a.results)): hashlib.sha256(f.read_bytes()).hexdigest()
                    for f in files},
        "summary": summary(rows),
        "compared_with_hand": check(rows, hand),
        "rows": rows,
    }  # fmt: skip
    a.out.write_text(json.dumps(doc, indent=1, ensure_ascii=False) + "\n")
    print(json.dumps({"summary": doc["summary"], "hand": doc["compared_with_hand"]}, indent=1))


if __name__ == "__main__":
    main()


__all__ = ["CheckoutWorld", "DeskWorld", "PayrunWorld", "World", "cause", "explanations",
           "settled_at"]  # fmt: skip
