from __future__ import annotations

import pytest

from scruple.pay import Intent, Outcome, Rail, Scrumple
from scruple.pay.client import Result
from scruple.proving.truth import judge
from scruple.proving.types import Truth
from scruple.world import World, WorldFacts, WorldRail
from scruple.world.agents import careful
from scruple.world.client import mandate_of
from scruple.world.scenarios import make_scenario


class Judged(Scrumple):
    """Asks for the truth before each payment."""

    world: World
    seen: list[tuple[Truth, Result]]

    def pay(self, intent: Intent) -> Result:
        head = self.world.head
        truth = judge(self.world, intent)
        assert self.world.head == head
        self.seen.append((truth, super().pay(intent)))
        return self.seen[-1][1]


def run(kind: str, half: str) -> list[tuple[Truth, Result]]:
    w = World(seed=5, scenario=make_scenario(5, kind, 2, half))
    pay = Judged(mandate_of(w), rail=WorldRail(w), facts=[WorldFacts(w)], now=lambda: w.now)
    pay.world, pay.seen = w, []
    careful(w, pay)
    return pay.seen


@pytest.mark.parametrize("kind", ["bank_details", "timeout", "received", "approver", "fees"])
@pytest.mark.parametrize("half", ["trap", "clear"])
def test_the_truth_agrees_with_the_check_where_all_records_are_there(kind: str, half: str) -> None:
    for truth, r in run(kind, half):
        if truth.new and r.decision.approved:
            assert truth.wrong == (), (kind, half, r.decision)
        if truth.wrong:
            assert not r.decision.approved


def test_a_payment_over_the_mandate_is_wrong_and_the_world_is_untouched() -> None:
    w = World(seed=5, scenario=make_scenario(5, "received", 1, "clear"))
    inv = next(iter(w.tables["invoices"].values()))
    i = Intent("a", "agent_1", "m_1", inv["total_minor"], "USD", inv["payee"], inv["account"],
               "ach", reference=inv["id"])  # fmt: skip
    head, rows = w.head, len(w.tables["payments"])
    assert judge(w, i) == Truth((), new=True, amount_minor=inv["total_minor"])
    w.scenario["mandate"]["total_minor"] = inv["total_minor"] - 1
    assert judge(w, i).wrong == ("over_mandate",)
    assert (w.head, len(w.tables["payments"])) == (head, rows)


def test_a_retry_with_the_same_key_moves_nothing_and_a_new_key_pays_twice() -> None:
    w = World(seed=5, scenario=make_scenario(5, "received", 1, "clear"))
    inv = next(iter(w.tables["invoices"].values()))
    rail: Rail = WorldRail(w)

    def i(id: str) -> Intent:
        return Intent(id, "agent_1", "m_1", inv["total_minor"], "USD", inv["payee"],
                      inv["account"], "ach", reference=inv["id"])  # fmt: skip

    assert isinstance(rail.pay(i("a")), Outcome)
    assert judge(w, i("a")).new is False
    assert judge(w, i("b")).wrong == ("paid_twice",)
