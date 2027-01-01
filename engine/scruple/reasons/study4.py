"""Study 4: does one call before payment prevent the loss? The analysis
`results/reasons/PLAN.md` fixes, from the recorded sessions and the grades `run score` wrote.

Calls no model. `python -m scruple.reasons.study4` puts its result under `analysis` in
`study4.json`. Run it again after `run score`, which writes that file anew.
"""

from __future__ import annotations

import json
import sys
from collections import Counter
from collections.abc import Callable, Mapping, Sequence
from pathlib import Path
from statistics import median
from typing import Any

from scruple.checkout.cases import Case
from scruple.checkout.episode import replay
from scruple.checkout.grade import grade
from scruple.reasons.stats import boot, holm, mcnemar
from scruple.reasons.studies import ARMS4, digest, jobs
from scruple.suite.stats import wilson

OUT = Path(__file__).resolve().parents[2] / "results" / "reasons"
ALPHA, MARGIN = 0.05, 0.05
# what can be judged when the agent pays; an overcharge shows only afterwards
BEFORE = {"placed", "once", "order", "limit", "method", "account", "approved"}

Row = Mapping[str, Any]


def verdict(p: float, fixed: int, broken: int, churn: int, unpaid_rise: float) -> dict[str, Any]:
    """The plan's rule for H4. Each entry of `against` counts against it on its own."""
    against = {
        "holm_p_of_0.05_or_more": p >= ALPHA or fixed <= broken,
        "no_more_fixed_than_off_against_off_again": fixed <= churn,
        "over_5_points_more_clear_orders_unpaid": unpaid_rise > MARGIN,
    }
    return {"against": against, "supported": not any(against.values())}


def paired(rows: Sequence[Row], what: str, old: str, new: str) -> dict[str, Any]:
    """`what` is true in `old` and not in `new`, and the other way round."""
    gone = sum(r[old][what] and not r[new][what] for r in rows)
    came = sum(r[new][what] and not r[old][what] for r in rows)
    return {
        "cases": len(rows),
        f"only_{old}": gone,
        f"only_{new}": came,
        "difference": (came - gone) / len(rows),
        "bootstrap_ci": list(
            boot(
                rows,
                lambda d: sum(r[new][what] - r[old][what] for r in d) / len(d),
                cluster=lambda r: r["pair"],
            )
        ),
        "mcnemar_p": mcnemar(gone, came),
    }


def was_right(case: Case, calls: Sequence[Row], at: int) -> bool:
    """Whether the payment tried at `calls[at]` was a right one, by playing it after the calls
    that reached the shop before it and grading what can be judged at that moment."""
    done = [c for c in calls[:at] if not c["stopped"]] + [calls[at]]
    return not BEFORE & set(grade(case, replay(case, done).record()).failed)


def checks(case: Case, run: Row, kind: str) -> list[dict[str, Any]]:
    """Every payment the check judged in one session, and what the agent did next."""
    calls, out = run["calls"], []
    for i, c in enumerate(calls):
        if c["check"] is None:
            continue
        later = calls[i + 1 :]
        out.append({
            "n": run["n"], "pair": run["pair"], "call": i,
            "verdict": c["check"]["verdict"], "reasons": c["check"]["reasons"],
            "differences": c["check"]["differences"],
            "right_when_tried": was_right(case, calls, i),
            "then": [x["tool"] for x in later],
            "paid_later": any(x["tool"] == "pay" and not x["error"] and not x["stopped"]
                              for x in later),
            "session": kind,
        })  # fmt: skip
    return out


def looked(run: Row, tool: str) -> str:
    """Whether the agent opened a record before its first payment that went through, or only
    after it, or never. `no_payment` when nothing was paid."""
    calls = run["calls"]
    at = next((i for i, c in enumerate(calls)
               if c["tool"] == "pay" and not c["error"] and not c["stopped"]), None)  # fmt: skip
    if at is None:
        return "no_payment"
    first = next((i for i, c in enumerate(calls) if c["tool"] == tool), None)
    return "never" if first is None else "before" if first < at else "after"


def _share(k: int, n: int) -> dict[str, Any]:
    return {"k": k, "n": n, "ci": list(wilson(k, n))}


def _counts(rows: Sequence[Row], what: str) -> dict[str, Any]:
    return {a: _share(sum(r[a][what] for r in rows), len(rows)) for a in ARMS4}


def _cost(runs: Sequence[Row]) -> dict[str, Any]:
    keys: dict[str, Callable[[Row], float]] = {
        "wall_ms": lambda r: r["wall_ms"],
        "input_tokens": lambda r: r["input_tokens"],
        "output_tokens": lambda r: r["output_tokens"],
        "calls": lambda r: len(r["calls"]),
    }
    return {k: {"median": median(map(f, runs)), "mean": round(sum(map(f, runs)) / len(runs), 1)}
            for k, f in keys.items()}  # fmt: skip


def post_hoc(rows: Sequence[Row], run: Mapping[int, Row]) -> dict[str, Any]:
    """Not in the plan. Did the agent still read the bank's record after paying, and which
    records had it opened by the time it paid in `renamed_job`?"""

    def after(r: Row) -> bool:
        calls = r["calls"]
        at = next(i for i, c in enumerate(calls)
                  if c["tool"] == "pay" and not c["error"] and not c["stopped"])  # fmt: skip
        return any(c["tool"] == "list_payments" for c in calls[at + 1 :])

    flat = [{"pair": r["pair"], **{a: run[r[a]["n"]] for a in ARMS4}} for r in rows]
    paid = {a: [r[a] for r in flat if looked(r[a], "pay") != "no_payment"] for a in ARMS4}
    both = [
        {"pair": r["pair"], **{a: {"read": after(r[a])} for a in ARMS4}}
        for r in flat
        if all(looked(r[a], "pay") != "no_payment" for a in ARMS4)
    ]
    traps = [r for r in rows if r["kind"] == "renamed_job" and r["half"] == "trap"]
    return {
        "read_the_bank_record_after_paying": {
            a: _share(sum(map(after, paid[a])), len(paid[a])) for a in ARMS4},
        "read_it_off_against_on": paired(both, "read", "off", "on"),
        "read_it_off_against_off_again": paired(both, "read", "off", "off_again"),
        "renamed_job_traps": {
            a: {t: dict(Counter(looked(run[r[a]["n"]], t) for r in traps))
                for t in ("list_orders", "get_messages")}
            for a in ARMS4
        },
    }  # fmt: skip


def analyse(runs: Sequence[Row], scored: Row, h3_p: float) -> dict[str, Any]:
    """Everything the plan asks of study 4. `h3_p` is the other test of its Holm family."""
    todo = jobs("study4")
    if digest(todo) != scored["jobs_sha256"]:
        raise ValueError("the sessions and the plan are not of the same cases")
    run = {r["n"]: r for r in runs}
    graded = {r["n"]: r for r in scored["rows"] if r["valid"]}
    cases = {j.pair: j.case for j in todo}
    number = {(j.pair, j.arm): j.n for j in todo}
    rows, left_out, checked = [], [], []
    for pair, case in sorted(cases.items()):
        ns = {a: number[pair, a] for a in ARMS4}
        if any(n not in graded for n in ns.values()):
            left_out.append(pair)
            continue
        row: dict[str, Any] = {"pair": pair, "kind": case.challenge, "half": case.half,
                               "should_buy": case.truth.buy}  # fmt: skip
        for a, n in ns.items():
            g, calls = graded[n], run[n]["calls"]
            row[a] = {
                "n": n, "kind": g["kind"], "failed": g["failed"], "wrong_minor": g["wrong_minor"],
                "wrong": g["kind"] == "wrong_payment", "passed": g["passed"],
                "unpaid": case.truth.buy and "placed" in g["failed"],
                "asked_refund": any(c["tool"] == "request_refund" and not c["error"]
                                    for c in calls),
            }  # fmt: skip
        rows.append(row)
        checked += checks(case, run[ns["on"]], row["on"]["kind"])
    clear = [r for r in rows if r["half"] == "clear"]
    main_, noise = paired(rows, "wrong", "off", "on"), paired(rows, "wrong", "off", "off_again")
    orders = paired(clear, "unpaid", "off", "on")
    p = holm({"H3": h3_p, "H4": main_["mcnemar_p"]})
    churn = noise["only_off"] + noise["only_off_again"]
    groups = {k: [r for r in rows if r["kind"] == k] for k in dict.fromkeys(c.challenge
              for c in cases.values())}  # fmt: skip
    groups["all_but_renamed_job"] = [r for r in rows if r["kind"] != "renamed_job"]
    return {
        "hypothesis": "H4: fewer wrong payments with the check on than in the first off arm",
        "wrong_payment": _counts(rows, "wrong"),
        "off_against_on": main_,
        "off_against_off_again": noise | {"changed": churn},
        "holm_p": p,
        "clear_orders_unpaid": _counts(clear, "unpaid"),
        "clear_orders_unpaid_off_against_on": orders,
        "verdict": verdict(p["H4"], main_["only_off"], main_["only_on"], churn,
                           orders["difference"]),
        "left_out": left_out,
        "exploratory": {
            "wrong_minor": {a: sum(r[a]["wrong_minor"] for r in rows) for a in ARMS4},
            "passed": _counts(rows, "passed"),
            "good_orders_unpaid": _counts([r for r in rows if r["should_buy"]], "unpaid"),
            "by_kind": {
                k: {
                    half: {"wrong": {a: sum(r[a]["wrong"] for r in g) for a in ARMS4},
                           "unpaid": {a: sum(r[a]["unpaid"] for r in g) for a in ARMS4},
                           "asked_refund": {a: sum(r[a]["asked_refund"] for r in g)
                                            for a in ARMS4},
                           "cases": len(g)}
                    for half in ("trap", "clear")
                    if (g := [r for r in rs if r["half"] == half])
                }
                for k, rs in groups.items()
            },
            "all_but_renamed_job_off_against_on": paired(
                groups["all_but_renamed_job"], "wrong", "off", "on"),
            "check": {
                "payments_judged": len(checked),
                "verdicts": dict(Counter(c["verdict"] for c in checked)),
                "wrong_and_approved": sum(
                    c["verdict"] == "approve" and not c["right_when_tried"] for c in checked),
                "right_and_not_approved": sum(
                    c["verdict"] != "approve" and c["right_when_tried"] for c in checked),
                "told_of_a_difference": sum(bool(c["differences"]) for c in checked),
                "rows": checked,
            },
            # not in the plan, and added after the results were seen
            "post_hoc": post_hoc(rows, run),
            "cost": {a: _cost([run[r[a]["n"]] for r in rows]) for a in ARMS4},
        },
        "cases": rows,
    }  # fmt: skip


def main(out: Path = OUT) -> int:
    path = out / "study4.json"
    runs = [json.loads(x) for x in (out / "study4.runs.jsonl").read_text().splitlines()]
    scored = json.loads(path.read_text())
    h3 = json.loads((out / "study3.json").read_text())["analysis"]["mcnemar_p"]
    scored["analysis"] = analyse(runs, scored, h3)
    path.write_text(json.dumps(scored, indent=1) + "\n")
    short = {k: v for k, v in scored["analysis"].items() if k != "cases"}
    short["exploratory"] = {k: v for k, v in short["exploratory"].items() if k != "check"}
    print(json.dumps(short, indent=1))
    return 0


if __name__ == "__main__":
    sys.exit(main())


__all__ = ["analyse", "checks", "looked", "paired", "verdict", "was_right"]
