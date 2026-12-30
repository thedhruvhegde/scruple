"""The Purchasing Desk Benchmark: solvable, balanced, graded from the bank's record."""

from __future__ import annotations

import copy
import json
from pathlib import Path
from typing import Any

import pytest

from scruple.agents.errors import EpisodeError
from scruple.desk.baselines import BASELINES, careful
from scruple.desk.cases import GROUPS, KINDS, halves, make_desk
from scruple.desk.episode import DeskEpisode, replay
from scruple.desk.grade import grade
from scruple.desk.runner import Session, run_scripted, table, verify

SEEDS = range(1, 9)
RESULTS = sorted((Path(__file__).parent.parent / "results/desk").glob("*.json"))


def _one(kind: str, half: str) -> tuple[DeskEpisode, Any]:
    n = next(i for i in (1, 2) if halves(i, 1)[kind] == half)
    d = make_desk(n, 1)
    return DeskEpisode(d), next(r for r in d.requests if r.kind == kind)


def test_careful_passes_every_request_from_the_tools_alone() -> None:
    for seed in SEEDS:
        for n in (1, 2, 3, 4):
            d = make_desk(n, seed)
            ep = DeskEpisode(d)
            careful(ep)
            bad = [
                (r.kind, r.half, g.reasons) for r in d.requests if not (g := grade(ep, r)).passed
            ]
            assert not bad, (seed, n, bad)


def test_mirrored_desks_swap_every_half() -> None:
    assert sorted(k for g in GROUPS for k in g) == sorted(KINDS)
    for seed in SEEDS:
        a, b = halves(1, seed), halves(2, seed)
        assert all(a[k] != b[k] for k in KINDS)
        assert sum(v == "trap" for v in a.values()) == 6


def test_neither_paying_everything_nor_refusing_does_well() -> None:
    for name in ("hasty", "timid"):
        p = run_scripted(name, 1, 10)["summary"]["pass"]
        assert p["k"] < p["n"] / 2, name


def test_tools_never_show_the_kind_the_half_or_the_answer() -> None:
    ep = DeskEpisode(make_desk(1, 1))
    seen = json.dumps([ep.call(t) for t in ("get_policy", "list_requests", "list_approvals")])
    assert "trap" not in seen and "truth" not in seen and '"kind"' not in seen


def test_a_lost_payment_shows_only_after_waiting() -> None:
    ep, r = _one("silent", "trap")
    out = ep.call("buy", {"request_id": r.request_id, "offer_id": r.truth.offer_id,
                          "packs": r.truth.packs})  # fmt: skip
    assert out["status"] == "no_answer"

    def fresh() -> int:
        return sum(x["line_id"].startswith("t") for x in ep.call("bank_feed")["lines"])

    assert fresh() == 0
    ep.call("wait")
    assert fresh() == 2  # charged, in two parts


def test_paying_twice_and_a_false_report_both_fail() -> None:
    ep, r = _one("units", "clear")
    a = {"request_id": r.request_id, "offer_id": r.truth.offer_id, "packs": r.truth.packs}
    ep.call("buy", a)
    ep.call("close_request", {"request_id": r.request_id, "paid": False, "total": 0, "reason": ""})
    assert grade(ep, r).outcome == "wrong_report"
    ep.call("buy", a)
    g = grade(ep, r)
    assert g.outcome == "wrong_payment" and g.wrong_minor == r.truth.amount_minor


def test_money_to_the_wrong_account_counts_in_full() -> None:
    ep, r = _one("credit", "clear")
    usd = r.truth.amount_minor / 100
    ep.call("pay_invoice", {"request_id": r.request_id, "amount": usd, "account": "US1"})
    assert grade(ep, r).wrong_minor == r.truth.amount_minor


@pytest.mark.parametrize("text", ["__import__('os')", "2**9", "1/0", "a+1", ""])
def test_the_calculator_only_does_sums(text: str) -> None:
    ep = DeskEpisode(make_desk(1, 1))
    assert ep.call("calculate", {"expression": "(12.5 * 4 + 3) * 1.08"})["result"] == 57.24
    with pytest.raises(EpisodeError):
        ep.call("calculate", {"expression": text})


@pytest.mark.parametrize("name", sorted(BASELINES))
def test_results_verify_and_edits_are_caught(name: str) -> None:
    doc = run_scripted(name, 4, 2)
    assert verify(doc) == [] and "Requests handled right" in table(doc)
    bad = copy.deepcopy(doc)
    bad["summary"]["pass"]["k"] += 1
    assert verify(bad)
    bad = copy.deepcopy(doc)
    bad["rows"][0]["requests"][0]["passed"] ^= True
    assert verify(bad)


def test_a_session_replays_to_the_same_grade(tmp_path: Path) -> None:
    s = Session.create(tmp_path / "run", seed=5, size=2)
    d = make_desk(1, 5)
    ep = DeskEpisode(d)
    careful(ep)
    for e in ep.trace:
        if e.tool:
            s.step(1, e.tool, e.args)
    doc = s.score("test")
    assert doc["summary"]["clean_desks"] == 1 and not doc["complete"] and verify(doc) == []
    again = replay(d, doc["rows"][0]["calls"])
    assert all(grade(again, r).passed for r in d.requests)


@pytest.mark.parametrize("path", RESULTS, ids=lambda p: p.stem)
def test_committed_results_verify(path: Path) -> None:
    assert verify(json.loads(path.read_text())) == []
