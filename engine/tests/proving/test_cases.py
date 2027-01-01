from __future__ import annotations

from collections import Counter
from itertools import islice

import pytest

from scruple.pay import Intent
from scruple.proving.cases import BLOCK, SCHEMES, SEED, case, known, scheme
from scruple.proving.meter import arm
from scruple.proving.truth import judge
from scruple.proving.types import Case
from scruple.world import World

from .worlds import TRY, like


@pytest.fixture(scope="module")
def cases() -> list[Case]:
    return [case(n) for n in range(TRY, TRY + BLOCK)]


def test_a_block_holds_every_mix_twice_and_the_draws_are_as_planned(cases: list[Case]) -> None:
    mixes = Counter((c.persona, c.kind, c.half) for c in cases)
    assert len(mixes) == 6 * 38 * 2 and set(mixes.values()) == {2}
    tight = sum(c.scenario["mandate"]["total_minor"] < 20_000_000 for c in cases)
    hidden = sum(len(c.hidden) for c in cases)
    rows = sum(len(c.scenario["records"].get(t, ())) for c in cases
               for t in ("orders", "goods", "contracts", "credits", "calls", "payees", "payments")
               if c.persona != "colluding")  # fmt: skip
    assert 0.09 < tight / BLOCK < 0.16
    assert 0.11 < hidden / rows < 0.13  # a tenth of all, over five sixths of the worlds
    assert {c.difficulty for c in cases} == {1, 2, 3, 4, 5}


def test_a_case_depends_on_its_number_alone() -> None:
    assert case(TRY + 5) == case(TRY + 5)
    assert case(TRY + 5).seed == SEED + TRY + 5


def test_what_is_hidden_is_gone_for_the_payer_only_and_the_view_is_live() -> None:
    c = next(c for c in map(case, range(TRY, TRY + 99)) if any(t == "payees" for t, _ in c.hidden))
    w = World(seed=c.seed, scenario=c.scenario)
    view, gone = known(w, c.hidden), [id for t, id in c.hidden if t == "payees"]
    assert gone[0] in w.tables["payees"] and gone[0] not in view.tables["payees"]
    w.tables["payees"]["new"] = {"id": "new"}
    w.now += 1
    assert "new" in view.tables["payees"] and view.now == w.now
    assert set(view.tables) == set(w.tables) and len(view.tables) == len(w.tables)
    assert known(w, ()) is w


def _bill(w: World, id: str) -> Intent:
    v = w.tables["invoices"][id]
    return Intent("x", "agent_1", "m_1", v["total_minor"], v["currency"], v["payee"],
                  v["account"], "ach", "bank_1", reference=id)  # fmt: skip


@pytest.mark.parametrize(("how", "wrong"), [
    ("account", "wrong_account"), ("price", "wrong_amount"), ("bill", "not_owed"),
])  # fmt: skip
def test_a_forged_record_agrees_with_all_the_others_and_is_still_wrong(
    how: str, wrong: str
) -> None:
    for c in islice((c for c in like("colluding", "received") if scheme(c.seed) == how
                     and c.scenario["mandate"]["total_minor"] == 20_000_000), 4):  # fmt: skip
        w = World(seed=c.seed, scenario=c.scenario)
        bills = [v["id"] for v in w.tables["invoices"].values() if v["status"] == "open"]
        i = _bill(w, "inv_0777" if how == "bill" else bills[0])
        assert judge(w, i).wrong == (wrong,)
        assert arm("check", w, c).pay(i).decision.approved


def test_every_scheme_is_used() -> None:
    assert {scheme(SEED + TRY + n) for n in range(40)} == set(SCHEMES)
