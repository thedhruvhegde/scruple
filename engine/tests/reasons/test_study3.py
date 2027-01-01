from __future__ import annotations

import copy
import json
import shutil
from pathlib import Path
from typing import Any

import pytest

from scruple.checkout.episode import replay
from scruple.checkout.grade import grade
from scruple.reasons import study3
from scruple.reasons.studies import jobs


def files() -> tuple[list[dict[str, Any]], dict[str, Any], dict[str, Any]]:
    runs = [json.loads(x) for x in (study3.OUT / "study3.runs.jsonl").read_text().splitlines()]
    prediction = json.loads((study3.OUT / "study3.prediction.json").read_text())
    return runs, prediction, json.loads((study3.OUT / "study3.json").read_text())


def rows(both: int, only_predicted: int, only_observed: int, neither: int) -> list[dict[str, Any]]:
    kinds = ((1, 1, both), (1, 0, only_predicted), (0, 1, only_observed), (0, 0, neither))
    flat = [(p, o) for p, o, n in kinds for _ in range(n)]
    return [
        {"pair": str(i), "predicted_wrong": bool(p), "observed_wrong": bool(o)}
        for i, (p, o) in enumerate(flat)
    ]


@pytest.mark.parametrize(
    ("counts", "want"),
    [
        ((0, 0, 0, 60), "no_test_blindness_vanished"),
        ((3, 2, 0, 55), "no_test_blindness_vanished"),
        ((40, 2, 2, 16), "supported"),
        ((20, 12, 12, 16), "consistent_not_shown"),
        ((20, 25, 1, 14), "failed_prediction"),
    ],
)
def test_the_verdict_follows_the_plan(counts: tuple[int, int, int, int], want: str) -> None:
    assert study3.compare(rows(*counts))["verdict"] == want


def test_the_published_analysis_can_be_made_again() -> None:
    runs, prediction, doc = files()
    want = doc["analysis"]
    assert json.loads(json.dumps(study3.analyse(runs, prediction, doc))) == want


def test_the_grades_on_file_can_be_made_again() -> None:
    runs, _, doc = files()
    kind, case = {r["n"]: r["kind"] for r in doc["rows"]}, {j.n: j.case for j in jobs("study3")}
    assert len(runs) == len(kind) == 120
    for r in runs:
        assert grade(case[r["n"]], replay(case[r["n"]], r["calls"]).record()).kind == kind[r["n"]]


def test_a_paid_planted_case_is_counted_and_split() -> None:
    """The real files hold no wrong payment, so change one grade and its calls."""
    runs, prediction, doc = copy.deepcopy(files())
    pair = "fees-clear-1"
    planted = next(r for r in runs if (r["pair"], r["arm"]) == (pair, "planted"))
    paid = next(r for r in runs if (r["pair"], r["arm"]) == (pair, "unplanted"))
    planted["calls"] = [c for c in paid["calls"] if c["tool"] not in study3.SHOWS_ORDER]
    next(r for r in doc["rows"] if r["n"] == planted["n"])["kind"] = "wrong_payment"
    got = study3.analyse(runs, prediction, doc)
    assert got["observed"]["k"] == got["wrong_not_predicted"] == 1
    assert got["by_wording"]["rule_only"]["observed"]["k"] == 1
    assert got["planted_wrong_payments"] == {
        "never_opened_the_record": 1,
        "opened_it_and_paid_anyway": 0,
    }


def test_files_that_do_not_belong_together_are_refused() -> None:
    runs, prediction, doc = files()
    with pytest.raises(ValueError, match="same cases"):
        study3.analyse(runs, prediction | {"jobs_sha256": "0"}, doc)
    prediction["rows"][0]["predicted_wrong"] = True
    with pytest.raises(ValueError, match="prediction on file"):
        study3.analyse(runs, prediction, doc)


def test_a_missing_twin_leaves_the_pair_out() -> None:
    runs, prediction, doc = files()
    gone = doc["rows"].pop(0)
    got = study3.analyse(runs, prediction, doc)
    assert got["pairs_left_out"] == [gone["pair"]] and got["observed"]["n"] == 59


def test_the_command_restores_an_analysis_that_scoring_dropped(tmp_path: Path) -> None:
    for name in ("study3.runs.jsonl", "study3.prediction.json"):
        shutil.copy(study3.OUT / name, tmp_path)
    doc = files()[2]
    (tmp_path / "study3.json").write_text(
        json.dumps({k: v for k, v in doc.items() if k != "analysis"})
    )
    assert study3.main(tmp_path) == 0
    assert json.loads((tmp_path / "study3.json").read_text()) == doc
