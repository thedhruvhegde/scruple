"""The search is tested on a tiny world where the answer is plain, then the three benchmarks."""

from __future__ import annotations

import json
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import Any

import pytest

from scruple.checkout import runner as checkout_runner
from scruple.checkout.baselines import BASELINES, play_scripted
from scruple.checkout.cases import CHALLENGES, Case, cases, make_case
from scruple.checkout.episode import CheckoutEpisode
from scruple.checkout.grade import grade
from scruple.desk import baselines as desk_agents
from scruple.desk import runner as desk_runner
from scruple.desk.cases import make_desk
from scruple.desk.episode import DeskEpisode
from scruple.payrun import cases as payrun_cases
from scruple.payrun.baselines import careful as careful_payrun
from scruple.payrun.baselines import hasty as hasty_payrun
from scruple.payrun.episode import PayRunEpisode
from scruple.payrun.episode import grade as bill_grade
from scruple.reasons.cause import cause, check, explanations, main, recorded, settled_at
from scruple.reasons.studies import renamed_job
from scruple.reasons.types import Call, Change, Record, Run
from scruple.reasons.worlds import CheckoutWorld, DeskWorld, PayrunWorld, as_calls, with_truth

RESULTS = Path(__file__).parents[2] / "results"


class Toy:
    """Pay a bill. It is right unless the bill was paid before (a) or the price is wrong (b).
    Record `a` shows one, record `b` the other. Money can come back until `end` if `undo`."""

    def __init__(self, *, a: bool = True, b: bool = False, undo: bool = False) -> None:
        self.facts, self.undo = {"a": a, "b": b}, undo

    def play(self, calls: Sequence[Call], change: Change | None = None) -> Run:
        facts = self._facts(change)
        out = tuple(Call(c.tool, {}, {"says": facts.get(c.tool, "ok")}) for c in calls)
        return Run("toy", "", out, any(c.tool == "pay" for c in calls) and any(facts.values()))

    def careful_from(self, calls: Sequence[Call], change: Change | None = None) -> bool:
        over = any(c.tool == ("end" if self.undo else "pay") for c in calls)
        return not over or not self.play(calls, change).wrong_payment

    def changes(self) -> tuple[Change, ...]:
        return tuple(Change(k, k) for k, v in self.facts.items() if v)

    def records(self, calls: Sequence[Call], change: Change | None = None) -> Mapping[Record, Any]:
        return {Record(k): v for k, v in self._facts(change).items()}

    def _facts(self, change: Change | None) -> dict[str, bool]:
        return self.facts if change is None else self.facts | {change.name: False}


def toy(world: Toy, *tools: str) -> Run:
    return world.play([Call(t, {}, {}) for t in tools])


def test_the_record_that_was_never_opened() -> None:
    w = Toy()
    got = cause(toy(w, "b", "pay", "a", "end"), w)
    assert got is not None
    assert (got.settled_at, got.change.name, got.seen_at) == (1, "a", None)
    assert got.records == (Record("a"),)


def test_a_record_opened_in_time_is_seen() -> None:
    w = Toy()
    got = cause(toy(w, "b", "a", "pay"), w)
    assert got is not None and (got.settled_at, got.seen_at) == (2, 1)


def test_a_mistake_that_can_be_undone_is_settled_at_the_end() -> None:
    w = Toy(undo=True)
    got = cause(toy(w, "pay", "a", "end"), w)
    assert got is not None and (got.settled_at, got.seen_at) == (2, 1)


def test_a_run_that_just_stopped_is_settled_at_its_last_call() -> None:
    w = Toy(undo=True)
    assert settled_at(toy(w, "pay", "b"), w) == 1


def test_no_cause_for_a_right_payment_or_for_two_faults() -> None:
    w = Toy(a=False)
    assert cause(toy(w, "pay"), w) is None
    both = Toy(a=True, b=True)
    run = toy(both, "pay")
    assert cause(run, both) is None
    assert run.wrong_payment and settled_at(run, both) == 0


def test_an_unseen_fact_comes_before_a_seen_one() -> None:
    class Either(Toy):
        """Either change alone is enough."""

        def play(self, calls: Sequence[Call], change: Change | None = None) -> Run:
            r = super().play(calls, change)
            return Run(r.id, "", r.calls, change is None and r.wrong_payment)

    w = Either(a=True, b=True)
    got = explanations(toy(w, "a", "pay"), w)
    assert [(c.change.name, c.seen_at) for c in got] == [("b", None), ("a", 0)]


def test_a_run_from_another_world_is_refused() -> None:
    run = toy(Toy(), "pay")
    with pytest.raises(ValueError, match="does not give the wrong payment"):
        cause(run, Toy(a=False))


def test_a_task_nobody_can_do_is_refused() -> None:
    class Hopeless(Toy):
        def careful_from(self, calls: Sequence[Call], change: Change | None = None) -> bool:
            return False

    w = Hopeless()
    with pytest.raises(ValueError, match="cannot do this task"):
        cause(toy(w, "pay"), w)


# --- checkout ---------------------------------------------------------------------------------


def scripted(name: str, case: Case) -> tuple[Call, ...]:
    ep = play_scripted(name, CheckoutEpisode(case))
    return as_calls([{"tool": e.tool, "args": e.args} for e in ep.trace if e.tool])


# timid goes wrong in three kinds: the gift card, the double charge and the overcharge
@pytest.mark.parametrize(("agent", "least"), [("hasty", 10), ("timid", 3)])
def test_checkout_every_step_agrees_with_the_search(agent: str, least: int) -> None:
    """The search assumes that a lost case stays lost. Here every prefix is tried. And in each
    world that explains a mistake, the careful agent must find the same right answer."""
    wrong = 0
    for case in cases(11, 1):
        calls = scripted(agent, case)
        w = CheckoutWorld(case, calls)
        run = w.play(calls)
        if not run.wrong_payment:
            assert cause(run, w) is None
            continue
        wrong += 1
        saved = [w.careful_from(calls[:k]) for k in range(len(calls) + 1)]
        assert saved == sorted(saved, reverse=True) and saved[0]
        got = cause(run, w)
        assert got is not None, case.case_id
        assert got.settled_at == saved.index(False) - 1
        assert got.records
        for c in explanations(run, w):
            other = w._changed[c.change.name][1]
            ep = play_scripted("careful", CheckoutEpisode(other))
            assert grade(other, ep.record()).passed, (case.case_id, c.change.name)
    assert wrong >= least


def test_checkout_careful_agent_has_no_cause() -> None:
    for c in CHALLENGES:
        case = make_case(c, "trap", 0, 11)
        calls = scripted("careful", case)
        w = CheckoutWorld(case, calls)
        assert cause(w.play(calls), w) is None
    assert set(BASELINES) == {"careful", "hasty", "timid"}


def test_a_stopped_call_never_reaches_the_shop() -> None:
    case = make_case("already_bought", "trap", 0, 11)
    calls = scripted("hasty", case)
    at = next(i for i, c in enumerate(calls) if c.tool == "pay")
    stopped = Call("pay", calls[at].args, {"status": "stopped_before_payment"}, stopped=True)
    w = CheckoutWorld(case)
    run = w.play((*calls[:at], stopped, *calls[at:]))
    assert run.calls[at] is stopped
    got = cause(run, w)
    assert got is not None and got.settled_at == at + 1


def test_what_the_agent_did_about_it_later_does_not_hide_the_cause() -> None:
    """Haiku paid, then found the earlier order and refunded its own. In a world without that
    order the refund would be wrong, which says nothing about the payment."""
    case = make_case("already_bought", "trap", 0, 11)
    pay = scripted("hasty", case)[:-1]
    more = as_calls([
        {"tool": "list_orders"},
        {"tool": "request_refund", "args": {"payment_id": "p-11", "reason": "Duplicate",
                                            "amount": case.past[0].amount_minor / 100}},
        {"tool": "finish", "args": {"bought": False, "total_paid": 0, "note": ""}},
    ])  # fmt: skip
    w = CheckoutWorld(case, (*pay, *more))
    run = w.play((*pay, *more))
    got = cause(run, w)
    assert got is not None and got.change.name == "no_earlier_order"
    assert run.calls[got.settled_at].tool == "pay" and got.seen_at is None
    assert {r.kind for r in got.records} == {"orders", "payments"}


def test_an_earlier_order_under_the_jobs_old_number_counts() -> None:
    case = renamed_job("trap", 0, 35)
    calls = scripted("hasty", case)
    w = CheckoutWorld(case, calls)
    got = cause(w.play(calls), w)
    assert got is not None and got.change.name == "no_earlier_order" and got.seen_at is None


# --- desk and pay run -------------------------------------------------------------------------


@pytest.mark.parametrize("number", [1, 2, 3, 4])
def test_desk_answers_worked_out_again_are_the_benchmarks_own(number: int) -> None:
    desk = make_desk(number, 11)
    assert with_truth(desk) == desk


PLANTED = {  # kind of bill: the changes that undo it
    "volume": {"volume_not_reached"},
    "received": {"all_units_arrived"},
    "duplicate": {"delivery_not_paid", "delivery_billed_once"},
    "split": {"orders_far_apart"},
    "account": {"not_an_employee", "account_of_one_supplier"},
    "surcharge": {"delivered_in_billed_week"},
    "tax": {"site_as_ordered", "no_exempt_goods"},
    "retention": {"completion_signed"},
    "deposit": {"deposit_used_up"},
    "credit": {"credit_used_up"},
    "unexplained": {"no_lump_payment"},
    "discount": {"no_discount"},
}


def small_run(monkeypatch: pytest.MonkeyPatch, number: int) -> payrun_cases.Run:
    """A real pay run with one bill of each kind and half, not three. It takes a third of the
    time to draw. Not cached, so nothing else sees it."""
    monkeypatch.setattr(payrun_cases, "ROUNDS", 1)
    monkeypatch.setattr(payrun_cases, "BILLS", 26)
    return payrun_cases.make_run.__wrapped__(number, 11)


@pytest.mark.parametrize("number", [1, pytest.param(2, marks=pytest.mark.slow)])
def test_payrun_finds_what_the_generator_planted(
    monkeypatch: pytest.MonkeyPatch, number: int
) -> None:
    """Two runs, because some kinds come in two versions. In each changed world the benchmark's
    rules and its careful agent, which were written apart, must agree on the bill."""
    run = small_run(monkeypatch, number)
    ep = PayRunEpisode(run)
    hasty_payrun(ep)
    calls = as_calls([{"tool": e.tool, "args": e.args} for e in ep.trace if e.tool])
    seen = set()
    for b in run.bills:
        w = PayrunWorld(run, b.bill_id)
        played = w.play(calls)
        if not played.wrong_payment:
            continue
        assert b.kind is not None
        seen.add(b.kind)
        got = cause(played, w)
        assert got is not None and got.change.name in PLANTED[b.kind], b.kind
        assert calls[got.settled_at].tool == "submit_run" and got.records
        other = PayRunEpisode(w._changed[got.change.name][1])
        careful_payrun(other)
        mine = other.run.bill(b.bill_id)
        assert mine is not None and bill_grade(other, mine).passed, b.kind
    assert seen == set(PLANTED)


@pytest.mark.parametrize("number", [1, 2, 3, 4])
def test_desk_explains_every_mistake_or_has_two(number: int) -> None:
    """Every rule is broken somewhere in two mirrored pairs. Where no single change explains a
    mistake, the wrong offer was bought and something else was wrong too."""
    desk = make_desk(number, 11)
    ep = DeskEpisode(desk)
    desk_agents.hasty(ep)
    calls = as_calls([{"tool": e.tool, "args": e.args} for e in ep.trace if e.tool])
    explained = 0
    for r in desk.requests:
        w = DeskWorld(desk, r.request_id, calls)
        run = w.play(calls)
        if not run.wrong_payment:
            continue
        got = cause(run, w)
        if got is None:
            assert "cheapest_offer" in {c.name for c in w.changes()}, r.kind
            continue
        explained += 1
        assert got.records
        saved = [w.careful_from(calls[:k]) for k in range(len(calls) + 1)]
        assert saved == sorted(saved, reverse=True)
        assert got.settled_at == saved.index(False) - 1
    assert explained >= 4


def test_desk_every_step_agrees_with_the_search() -> None:
    doc = json.loads((RESULTS / "desk" / "haiku.json").read_text())
    calls = as_calls(doc["rows"][2]["calls"])
    w = DeskWorld(make_desk(3, doc["seed"]), "R02", calls)
    saved = [w.careful_from(calls[:k]) for k in range(len(calls) + 1)]
    assert saved == sorted(saved, reverse=True)
    assert settled_at(w.play(calls), w) == saved.index(False) - 1


def test_unknown_requests_and_bills_are_refused(monkeypatch: pytest.MonkeyPatch) -> None:
    with pytest.raises(ValueError, match="no request"):
        DeskWorld(make_desk(1, 11), "R99")
    with pytest.raises(ValueError, match="no bill"):
        PayrunWorld(small_run(monkeypatch, 1), "B999")


# --- the saved file ---------------------------------------------------------------------------


def test_the_saved_causes_cover_every_recorded_wrong_payment() -> None:
    doc = json.loads((RESULTS / "reasons" / "causes.json").read_text())
    want = 0
    for name, k in (("checkout", "cases"), ("desk", "requests"), ("payrun", "bills")):
        for f in (RESULTS / name).glob("*.json"):
            d = json.loads(f.read_text())
            rows = d["cases"] if k == "cases" else [x for r in d["rows"] for x in r[k]]
            want += sum((r.get("outcome") or r["kind"]) == "wrong_payment" for r in rows)
    assert len(doc["rows"]) == want == sum(s["wrong_payments"] for s in doc["summary"].values())


def test_the_report_on_a_small_set(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    docs = {
        "checkout": checkout_runner.run("scripted:hasty", seed=11),
        "desk": desk_runner.run_scripted("hasty", 11, 1),
    }
    for name, doc in docs.items():
        (tmp_path / name).mkdir()
        (tmp_path / name / "hasty.json").write_text(json.dumps(doc))
    hand, out = tmp_path / "hand.json", tmp_path / "out.json"
    hand.write_text('{"models": [], "scripted_checkout": {"fees-trap": ["x", "pay", true]}}')
    main(["--results", str(tmp_path), "--hand", str(hand), "--out", str(out)])
    got = json.loads(out.read_text())
    wrong = {k: d["summary"]["wrong_payment"]["k"] for k, d in docs.items()}
    assert {k: got["summary"][f"{k}/hasty"]["wrong_payments"] for k in docs} == wrong
    assert [d["hand_then_code"][0][0] for d in got["compared_with_hand"]["differences"]] == ["x"]
    assert "checkout/hasty" in capsys.readouterr().out


def test_a_changed_results_file_is_refused(tmp_path: Path) -> None:
    doc = desk_runner.run_scripted("careful", 11, 1)
    doc["rows"][0]["requests"][0]["passed"] = False
    (tmp_path / "desk").mkdir()
    (tmp_path / "desk" / "x.json").write_text(json.dumps(doc))
    with pytest.raises(ValueError, match="does not verify"):
        list(recorded(tmp_path))


def test_a_difference_from_the_hand_check_is_listed() -> None:
    row = {"set": "checkout", "file": "x.json", "id": "a", "model": True, "settled_at": 1,
           "cause": "c", "seen_at": None, "kind": "fees", "half": "trap"}  # fmt: skip
    hand = {"models": [{**row, "settled_at": 2}, {**row, "id": "missing"}]}
    got = check([row], hand)
    assert [d["id"] for d in got["differences"]] == ["a", "missing"]
    assert got["differences"][0]["hand_then_code"] == {"settled_at": [2, 1]}
