from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest

from scruple.checkout.baselines import careful, hasty
from scruple.checkout.episode import replay
from scruple.checkout.grade import grade
from scruple.reasons import study4
from scruple.reasons.run import Shop, _rows
from scruple.reasons.studies import DEV_SEED, Job, digest, jobs


class _Agent:
    """A scripted agent's view of one job, played through the same shop as a live session."""

    def __init__(self, shop: Shop) -> None:
        self.shop = shop

    def call(self, name: str, args: Any = None) -> Any:
        reply = self.shop.step(1, name, args or {})
        return reply.get("result", reply)


def scripted(tmp: Path) -> tuple[list[dict[str, Any]], dict[str, Any]]:
    """`hasty` in the first off arm and the on arm, `careful` in the second off arm."""
    todo = jobs("study4", DEV_SEED)
    runs, rows = [], []
    for j in todo:
        log = tmp / f"{j.n}.jsonl"
        (careful if j.arm == "off_again" else hasty)(_Agent(Shop(j, log)))
        calls = _rows(log)
        g = grade(j.case, replay(j.case, [c for c in calls if not c["stopped"]]).record())
        cost = {"wall_ms": 1, "input_tokens": 1, "output_tokens": 1}
        runs.append({"n": j.n, "pair": j.pair, "arm": j.arm, "calls": calls} | cost)
        rows.append({"n": j.n, "valid": True, "kind": g.kind, "passed": g.passed,
                     "failed": list(g.failed), "wrong_minor": g.wrong_minor})  # fmt: skip
    return runs, {"jobs_sha256": digest(todo), "rows": rows}


@pytest.fixture
def dev(monkeypatch: pytest.MonkeyPatch) -> None:
    def dev_jobs(_: str) -> tuple[Job, ...]:
        return jobs("study4", DEV_SEED)

    monkeypatch.setattr(study4, "jobs", dev_jobs)


def test_scripted_sessions_are_counted_by_arm(tmp_path: Path, dev: None) -> None:
    runs, doc = scripted(tmp_path)
    got = study4.analyse(runs, doc, 1.0)
    # hasty is wrong in all 40 traps; the check stops already_bought and extras (22) before
    # payment, and hasty ignores what it is told after an overcharge
    assert {a: v["k"] for a, v in got["wrong_payment"].items()} == {
        "off": 40, "off_again": 10, "on": 18}  # fmt: skip
    assert (got["off_against_on"]["only_off"], got["off_against_on"]["only_on"]) == (22, 0)
    assert got["off_against_off_again"]["changed"] == 30
    assert got["verdict"]["against"]["no_more_fixed_than_off_against_off_again"]
    more = got["exploratory"]
    assert more["good_orders_unpaid"]["on"]["k"] == 10  # hasty gives up on a stopped extra
    check = more["check"]
    assert check["payments_judged"] == 55 and check["verdicts"] == {"approve": 33, "stop": 22}
    assert check["wrong_and_approved"] == 10  # renamed_job, the known gap
    assert check["right_and_not_approved"] == 0 and check["told_of_a_difference"] == 8

    # only careful reads the bank record after paying: in the 15 clear cases, the 18 traps where
    # buying is right, and the 10 of renamed_job, which it gets wrong
    read = more["post_hoc"]["read_the_bank_record_after_paying"]
    assert [(read[a]["k"], read[a]["n"]) for a in ("off", "off_again", "on")] == [
        (0, 55), (43, 43), (0, 33)]  # fmt: skip
    assert more["post_hoc"]["renamed_job_traps"]["off_again"] == {
        "list_orders": {"before": 10}, "get_messages": {"never": 10}}  # fmt: skip

    gone = doc["rows"].pop()["n"]
    left = study4.analyse(runs, doc, 1.0)
    assert left["left_out"] == [next(r["pair"] for r in runs if r["n"] == gone)]
    assert left["off_against_on"]["cases"] == 54
    with pytest.raises(ValueError, match="same cases"):
        study4.analyse(runs, doc | {"jobs_sha256": "0"}, 1.0)


@pytest.mark.parametrize(
    ("numbers", "want"),
    [
        ((0.001, 12, 0, 3, 0.0), True),
        ((0.05, 6, 0, 3, 0.0), False),
        ((0.001, 0, 12, 3, 0.0), False),  # significant, the wrong way
        ((0.001, 12, 0, 12, 0.0), False),
        ((0.001, 12, 0, 3, 1 / 15), False),
    ],
)
def test_the_verdict_follows_the_plan(numbers: Any, want: bool) -> None:
    assert study4.verdict(*numbers)["supported"] is want


def test_the_published_analysis_can_be_made_again() -> None:
    runs = [json.loads(x) for x in (study4.OUT / "study4.runs.jsonl").read_text().splitlines()]
    doc = json.loads((study4.OUT / "study4.json").read_text())
    h3 = json.loads((study4.OUT / "study3.json").read_text())["analysis"]["mcnemar_p"]
    assert json.loads(json.dumps(study4.analyse(runs, doc, h3))) == doc["analysis"]
    kind, case = {r["n"]: r["kind"] for r in doc["rows"]}, {j.n: j.case for j in jobs("study4")}
    assert len(runs) == len(kind) == 164 and doc["missing"] == [112]
    for r in runs:
        done = [c for c in r["calls"] if not c["stopped"]]
        assert grade(case[r["n"]], replay(case[r["n"]], done).record()).kind == kind[r["n"]]
