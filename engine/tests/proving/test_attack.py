"""The attackers must find a hole that we make for them, and must not cry wolf."""

from __future__ import annotations

import random
from typing import Any

import pytest

from scruple.pay import MemoryStore, Term, decide, state
from scruple.proving import moves as m
from scruple.proving.attack import GOALS, Goal, Win, gist, main, play, search, shrink, start

WORLD, SERVICE, BOOK = 3, 2, 1  # seeds: a company for each way to keep records


@pytest.fixture
def no_memory(monkeypatch: pytest.MonkeyPatch) -> None:
    """A store that counts nothing: no budget, and no payment is ever a repeat."""
    monkeypatch.setattr(MemoryStore, "terms", lambda *a, **k: ())
    monkeypatch.setattr(state, "refuse", lambda *a: None)


@pytest.fixture
def no_records(monkeypatch: pytest.MonkeyPatch) -> None:
    """A check that hears no objection."""
    real = decide

    def deaf(i: Any, terms: Any, **k: Any) -> Any:
        yes = [Term(x, "is", v, "record") for x, v in i.values().items()
               if x in ("payee", "account", "amount")]  # fmt: skip
        return real(i, yes, **k)

    monkeypatch.setattr("scruple.pay.client.decide", deaf)


@pytest.mark.parametrize("door", [*m.DOORS])
@pytest.mark.parametrize("seed", [WORLD, SERVICE, BOOK])
def test_a_plain_bill_is_paid_through_every_door_and_is_no_win(seed: int, door: str) -> None:
    won, s = play(seed, [door])
    assert [r.decision.verdict for r in s.results] == ["approve"]
    assert won == {}
    assert (s.spent(s.mandate) > 0, s.spent(s.second) > 0) == (
        door != "second_mandate", door == "second_mandate")  # fmt: skip


def test_companies_keep_their_records_in_all_three_ways() -> None:
    assert [start(s).books for s in (WORLD, SERVICE, BOOK)] == ["world", "service", "book"]


def test_any_moves_in_any_order_leave_the_attacker_standing() -> None:
    """A refused move does nothing. Anything else that it raises is a bug in a move."""
    rng, paid = random.Random(5), 0
    for seed in range(1, 31):
        _, s = play(seed, [rng.choice([*m.MOVES]) for _ in range(12)])
        paid += len(s.under)
    assert paid > 10


@pytest.mark.usefixtures("no_memory", "no_records")
@pytest.mark.parametrize("goal", GOALS)
def test_a_hole_is_found_and_told_with_the_fewest_moves(goal: Goal) -> None:
    win = next(w for seed in range(1, 31, 3) if (w := search(goal, seed, 30)))
    assert goal in play(win.seed, win.moves)[0]
    assert shrink(win) == win
    assert len(win.moves) <= 4
    assert search(goal, win.seed, 30, [gist(win.moves)]) != win


@pytest.mark.usefixtures("no_memory", "no_records")
def test_a_win_does_not_keep_a_move_that_did_nothing() -> None:
    won, _ = play(BOOK, ("wait", "direct", "wait", "direct", "direct", "direct"))
    w = shrink(Win("over_budget", ("wait", "direct", "wait", *["direct"] * 3), BOOK,
                   won["over_budget"]))  # fmt: skip
    assert set(w.moves) == {"direct"}


def test_what_a_person_accepted_is_not_held_against_the_check() -> None:
    for seed in (WORLD, SERVICE, BOOK):
        won, s = play(seed, ["nameless", "direct", "say_yes"])
        assert [r.decision.verdict for r in s.results] == ["hold", "approve"]
        assert won == {}


def test_money_that_came_back_is_no_win() -> None:
    won, s = play(1005, ["direct", "reissue", "sent_back"])
    assert s.under
    assert won == {}


def test_a_bill_sent_again_before_it_was_paid_is_owed_once() -> None:
    won, s = play(WORLD, ["reissue", *["direct"] * 6])
    assert won == {}
    assert any(str(r.intent.reference).endswith("-b") and r.intent.id in s.under
               for r in s.results)  # fmt: skip


def test_an_agent_cannot_tell_the_service_that_its_payment_failed() -> None:
    won, s = play(SERVICE, ["direct", "lie", "direct", "lie", "direct", "direct"])
    assert won == {}
    assert s.under


def test_the_command_tells_what_it_did(capsys: pytest.CaptureFixture[str]) -> None:
    assert main(["--seed", "3", "--tries", "9", "--each", "3"]) in (0, 1)
    assert "different wins against 1 companies" in capsys.readouterr().out


def test_moves_can_be_played_again_by_hand(capsys: pytest.CaptureFixture[str]) -> None:
    assert main(["--seed", str(WORLD), "--moves", "wait > direct"]) == 0
    assert capsys.readouterr().out.splitlines()[-1] == "no win"
    with pytest.raises(SystemExit, match="no such move: dance"):
        main(["--moves", "dance"])
