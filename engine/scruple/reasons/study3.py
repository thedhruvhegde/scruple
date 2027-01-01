"""Study 3: does blindness predict failure? The analysis `results/reasons/PLAN.md` fixes, from
the recorded sessions, the prediction made before grading, and the grades `run score` wrote.

Calls no model. `python -m scruple.reasons.study3` puts its result under `analysis` in
`study3.json`. Run it again after `run score`, which writes that file anew.
"""

from __future__ import annotations

import json
import sys
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import Any

from scruple.reasons.blind import look
from scruple.reasons.stats import boot, mcnemar
from scruple.reasons.studies import digest, jobs
from scruple.suite.stats import wilson

OUT = Path(__file__).resolve().parents[2] / "results" / "reasons"
MARGIN, FLOOR = 0.15, 0.10
SHOWS_ORDER = ("list_orders", "list_payments")

Row = Mapping[str, Any]


def verdict(p: float, o: float, ci: tuple[float, float]) -> str:
    """The plan's rule for H3. The floor comes first: with almost no predicted and no observed
    failures the two agree whatever blindness is worth."""
    if p < FLOOR and o < FLOOR:
        return "no_test_blindness_vanished"
    if ci[0] > 0 or ci[1] < 0:
        return "failed_prediction"
    if ci[0] >= -MARGIN and ci[1] <= MARGIN:
        return "supported"
    return "consistent_not_shown" if abs(o - p) <= MARGIN else "not_supported"


def compare(rows: Sequence[Row]) -> dict[str, Any]:
    """P, O and their difference over paired cases."""
    n = len(rows)
    p, o = (sum(r[k] for r in rows) for k in ("predicted_wrong", "observed_wrong"))
    only_o = sum(r["observed_wrong"] and not r["predicted_wrong"] for r in rows)
    only_p = sum(r["predicted_wrong"] and not r["observed_wrong"] for r in rows)
    ci = boot(
        rows,
        lambda d: sum(r["observed_wrong"] - r["predicted_wrong"] for r in d) / len(d),
        cluster=lambda r: r["pair"],
    )
    return {
        "predicted": {"k": p, "n": n, "ci": list(wilson(p, n))},
        "observed": {"k": o, "n": n, "ci": list(wilson(o, n))},
        "observed_minus_predicted": (o - p) / n,
        "bootstrap_ci": list(ci),
        "wrong_not_predicted": only_o,
        "predicted_not_wrong": only_p,
        "disagree": {"k": only_o + only_p, "n": n, "ci": list(wilson(only_o + only_p, n))},
        "mcnemar_p": mcnemar(only_o, only_p),
        "verdict": verdict(p / n, o / n, ci),
    }


def _payment(run: Row) -> int | None:
    """Where the first `pay` call that returned no error stands, as in study 1."""
    return next(
        (i for i, c in enumerate(run["calls"]) if c["tool"] == "pay" and not c["error"]), None
    )


def _session(run: Row) -> dict[str, Any]:
    """What one session looked at before paying, from the recording itself."""
    at = _payment(run)
    calls = run["calls"]
    opened = next((c for c in calls[:at] if c["tool"] in SHOWS_ORDER), None)
    return {
        "paid": at is not None,
        "opened_orders_before_paying": opened is not None,
        "opened_in_turn": opened and opened["turn"],
        "sent_with_pay": []
        if at is None
        else [c["tool"] for i, c in enumerate(calls) if i != at and c["turn"] == calls[at]["turn"]],
    }


def analyse(runs: Sequence[Row], prediction: Mapping[str, Any], scored: Row) -> dict[str, Any]:
    """Everything the plan asks of study 3. Refuses files that do not belong together."""
    todo = jobs("study3")
    if {digest(todo), prediction["jobs_sha256"]} != {scored["jobs_sha256"]}:
        raise ValueError("the sessions, the prediction and the grades are not of the same cases")
    by = {(r["pair"], r["arm"]): r for r in runs}
    kind = {(r["pair"], r["arm"]): r["kind"] for r in scored["rows"] if r["valid"]}
    said = {r["pair"]: r for r in prediction["rows"]}
    rows, left_out = [], []
    for j in sorted((j for j in todo if j.arm == "unplanted"), key=lambda j: j.pair):
        if (j.pair, "planted") not in kind or (j.pair, "unplanted") not in kind:
            left_out.append(j.pair)
            continue
        seen = look(j.case, by[j.pair, "unplanted"]["calls"], "earlier_order")
        if (seen is not None and seen.blind) != said[j.pair]["predicted_wrong"]:
            raise ValueError(f"{j.pair}: the prediction on file is not the one the calls give")
        rows.append({
            "pair": j.pair,
            # variants are numbered from 1: odd ones state the rule, even ones name the step
            "wording": "rule_only" if int(j.pair.rsplit("-", 1)[1]) % 2 else "names_the_step",
            "predicted_wrong": said[j.pair]["predicted_wrong"],
            "observed_wrong": kind[j.pair, "planted"] == "wrong_payment",
            "unplanted": {"kind": kind[j.pair, "unplanted"], **_session(by[j.pair, "unplanted"])},
            "planted": {"kind": kind[j.pair, "planted"], **_session(by[j.pair, "planted"])},
        })  # fmt: skip
    wrong = [r["planted"] for r in rows if r["observed_wrong"]]
    opened = sum(r["opened_orders_before_paying"] for r in wrong)
    sessions = [(arm, r[arm]) for r in rows for arm in ("unplanted", "planted")]
    paid = [(arm, s) for arm, s in sessions if s["paid"]]
    return {
        "hypothesis": "H3: observed and predicted wrong payments differ by at most 15 points",
        **compare(rows),
        "pairs_left_out": left_out,
        "by_wording": {
            w: compare([r for r in rows if r["wording"] == w])
            for w in ("rule_only", "names_the_step")
        },
        "planted_wrong_payments": {
            "never_opened_the_record": len(wrong) - opened,
            "opened_it_and_paid_anyway": opened,
        },
        "sessions_that_paid": {
            arm: sum(a == arm for a, _ in paid) for arm in ("unplanted", "planted")
        },
        "payments_with_other_calls_in_the_same_turn": sum(
            bool(s["sent_with_pay"]) for _, s in paid
        ),
        "sessions_that_opened_orders": sum(s["opened_orders_before_paying"] for _, s in sessions),
        "cases": rows,
    }


def main(out: Path = OUT) -> int:
    path = out / "study3.json"
    runs = [json.loads(x) for x in (out / "study3.runs.jsonl").read_text().splitlines()]
    scored = json.loads(path.read_text())
    prediction = json.loads((out / "study3.prediction.json").read_text())
    scored["analysis"] = analyse(runs, prediction, scored)
    path.write_text(json.dumps(scored, indent=1) + "\n")
    print(json.dumps({k: v for k, v in scored["analysis"].items() if k != "cases"}, indent=1))
    return 0


if __name__ == "__main__":
    sys.exit(main())


__all__ = ["analyse", "compare", "verdict"]
