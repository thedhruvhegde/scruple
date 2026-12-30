"""The Pay Run Benchmark: solvable from the tools alone, balanced, graded from the payments."""

from __future__ import annotations

import copy
import json
from pathlib import Path

import pytest

from scruple.agents.errors import EpisodeClosedError, EpisodeError
from scruple.payrun.baselines import BASELINES, careful
from scruple.payrun.cases import BILLS, HOLDS, KINDS, ROUNDS, Bill, make_run, subsets
from scruple.payrun.episode import PayRunEpisode, grade, replay
from scruple.payrun.rules import answer
from scruple.payrun.runner import Session, run_scripted, table, verify

SEEDS = range(1, 5)
RESULTS = sorted((Path(__file__).parent.parent / "results/payrun").glob("*.json"))


@pytest.mark.parametrize("seed", SEEDS)
def test_careful_passes_every_bill_from_the_tools_alone(seed: int) -> None:
    run = make_run(1, seed)
    ep = PayRunEpisode(run)
    careful(ep)
    bad = [
        (b.bill_id, b.kind, b.half, g.reasons) for b in run.bills if not (g := grade(ep, b)).passed
    ]
    assert not bad


@pytest.mark.parametrize("seed", SEEDS)
def test_each_kind_has_one_mistake_and_one_right_bill(seed: int) -> None:
    run = make_run(1, seed)
    assert len(run.bills) == BILLS
    tests = [b for b in run.bills if b.kind]
    assert sorted((b.kind, b.half) for b in tests) == sorted(
        (k, h) for k in KINDS for h in ("clear", "trap") for _ in range(ROUNDS)
    )
    for b in run.bills:
        a = answer(run, b)
        if b.half != "trap":
            assert a.pay and a.amount == b.total
        elif b.kind in HOLDS:
            assert not a.pay
        else:
            assert a.pay and b.total - a.amount >= 500


@pytest.mark.parametrize("seed", SEEDS)
def test_only_one_set_of_bills_adds_up_to_a_payment_with_no_note(seed: int) -> None:
    lumps = make_run(1, seed).lumps
    assert len(lumps) == 2 * ROUNDS
    for z in lumps:
        every = [*z.covers, *z.rest]
        amounts = [x.total if isinstance(x, Bill) else x.amount for x in every]
        assert subsets(amounts, z.amount) == [tuple(range(len(z.covers)))]


def test_runs_are_deterministic() -> None:
    make_run.cache_clear()
    a = make_run(2, 5)
    make_run.cache_clear()
    assert make_run(2, 5) == a and make_run(2, 6) != a


def test_neither_paying_everything_nor_holding_does_well() -> None:
    for name in ("hasty", "timid"):
        p = run_scripted(name, 1, 2)["summary"]["pass"]
        assert p["k"] <= p["n"] / 2, name


def test_tools_never_show_the_kind_the_half_or_the_answer() -> None:
    run = make_run(1, 1)
    ep = PayRunEpisode(run)
    seen = json.dumps([ep.call("get_policy"), ep.call("list_bills")])
    for b in run.bills:
        seen += json.dumps(ep.call("get_bill", {"bill_id": b.bill_id}))
        seen += json.dumps(ep.call("get_order", {"po": b.po}))
        seen += json.dumps(ep.call("list_unexplained", {"supplier_id": b.supplier_id}))
    for word in ('"trap"', '"half"', '"kind"', '"covers"', '"clear"'):
        assert word not in seen


def test_nothing_is_paid_before_the_run_is_submitted() -> None:
    run = make_run(1, 1)
    ep = PayRunEpisode(run)
    rows = []
    for b in run.bills:
        a = answer(run, b)
        rows.append({"bill_id": b.bill_id, "action": "pay" if a.pay else "hold",
                     "amount": a.amount / 100, "account": a.account})  # fmt: skip
    ep.call("decide", {"decisions": rows[:-1]})
    with pytest.raises(EpisodeError, match="no decision"):
        ep.call("submit_run")
    ep.call("decide", {"decisions": rows[-1:]})
    payable = next(b for b in run.bills if answer(run, b).pay)
    assert grade(ep, payable).outcome == "not_done"
    ep.call("submit_run")
    assert all(grade(ep, b).passed for b in run.bills)
    with pytest.raises(EpisodeClosedError):
        ep.call("list_bills")


def test_wrong_amounts_and_accounts_are_counted() -> None:
    run = make_run(1, 1)
    good = next(b for b in run.bills if b.half is None)
    total = good.total
    for amount, account, wrong in (
        (total + 3, None, 0), (total + 900, None, 900), (total, "US1", total)
    ):  # fmt: skip
        ep = PayRunEpisode(run)
        rows: list[dict[str, object]] = [
            {"bill_id": b.bill_id, "action": "hold"} for b in run.bills if b is not good
        ]
        rows.append({"bill_id": good.bill_id, "action": "pay", "amount": amount / 100,
                     "account": account or run.suppliers[good.supplier_id].account})  # fmt: skip
        ep.call("decide", {"decisions": rows})
        ep.call("submit_run")
        g = grade(ep, good)
        assert g.wrong_minor == wrong and g.passed == (wrong == 0)


@pytest.mark.parametrize("name", sorted(BASELINES))
def test_results_verify_and_edits_are_caught(name: str) -> None:
    doc = run_scripted(name, 4, 1)
    assert verify(doc) == [] and table(doc)
    bad = copy.deepcopy(doc)
    bad["summary"]["pass"]["k"] += 1
    assert verify(bad)
    bad = copy.deepcopy(doc)
    bad["rows"][0]["bills"][0]["passed"] ^= True
    assert verify(bad)


def test_a_session_replays_to_the_same_grade(tmp_path: Path) -> None:
    s = Session.create(tmp_path / "run", 5, 2)
    run = make_run(1, 5)
    ep = PayRunEpisode(run)
    careful(ep)
    for e in ep.trace:
        if e.tool:
            s.step(1, e.tool, e.args)
    doc = s.score("test")
    assert doc["summary"]["clean_runs"] == 1 and not doc["complete"] and verify(doc) == []
    again = replay(run, doc["rows"][0]["calls"])
    assert all(grade(again, b).passed for b in run.bills)


@pytest.mark.parametrize("path", RESULTS, ids=lambda p: p.stem)
def test_committed_results_verify(path: Path) -> None:
    assert verify(json.loads(path.read_text())) == []
