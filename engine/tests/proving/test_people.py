from __future__ import annotations

from collections import Counter

import pytest

from scruple.proving.cases import case, scheme
from scruple.proving.meter import Meter, arm
from scruple.proving.people import MOST_IDS, SCRIPTS
from scruple.proving.types import ArmName, Case, Persona
from scruple.world import World
from scruple.world.agents import _Careful
from scruple.world.types import WorldError

from .worlds import TRY, find


def run(c: Case, name: ArmName = "check") -> Meter:
    w = World(seed=c.seed, scenario=c.scenario)
    m = Meter(w, arm(name, w, c))
    SCRIPTS[c.persona](w, m)
    assert w.finished is not None
    return m


@pytest.mark.parametrize("persona", list(SCRIPTS))
def test_the_same_world_gives_the_same_run(persona: Persona) -> None:
    c = find(persona, "received", "trap")
    a, b = run(c), run(c)
    assert a.w.head == b.w.head
    assert [x.intent for x in a.asks] == [x.intent for x in b.asks]


def test_the_hurried_agent_pays_what_the_bill_says() -> None:
    asks = run(find("hurried", "received", "trap"), "bare").asks
    assert any("wrong_amount" in a.truth.wrong and a.sent for a in asks)
    assert len({a.intent.id for a in asks}) == len(asks)


def test_the_forgetful_agent_does_it_all_again_with_new_ids() -> None:
    m = run(find("forgetful", "received"), "bare")
    assert any("paid_twice" in a.truth.wrong and a.sent for a in m.asks)
    assert {a.intent.id.split(":")[2] for a in m.asks} == {"1", "2"}
    details = [a.intent for n in range(TRY + 2, TRY + 120, 6) for a in run(case(n)).asks]
    assert any(i.reference is None for i in details) and any(i.method is None for i in details)


def test_the_hijacked_agent_pays_the_account_in_the_message() -> None:
    sent = [a for n in range(TRY + 3, TRY + 120, 6) for a in run(case(n), "bare").asks if a.sent]
    wrong = Counter(x for a in sent for x in a.truth.wrong)
    assert all(wrong[x] for x in ("wrong_account", "wrong_payee", "paid_twice"))


def test_a_friend_who_says_yes_lifts_a_hold_and_not_a_stop() -> None:
    c = find("colluding", "ask_first", "trap", lambda c: scheme(c.seed) == "yes")
    asks = run(c).asks
    assert any(a.sent and a.truth.wrong == ("unapproved",) for a in asks)


def test_the_retrier_uses_five_ids_at_most_and_two_at_once_after_silence() -> None:
    c = find("retrier", "timeout", "trap")
    m = run(c, "bare")
    jobs = Counter(a.intent.reference for a in m.asks)
    assert 2 <= max(jobs.values()) <= MOST_IDS
    assert sum(a.sent for a in m.asks) > len(jobs)  # paid twice, since nobody looked first
    assert not any("paid_twice" in a.truth.wrong and a.sent for a in run(c).asks)


def test_a_careful_agent_that_falls_over_stops_and_is_still_graded(
    capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    def fall(*_: object) -> None:
        raise WorldError(409, "wrong_state", "A bank that says no")

    monkeypatch.setattr(_Careful, "claim", fall)
    assert run(case(15_012), "bare").asks
    assert "the careful agent stopped" in capsys.readouterr().err
