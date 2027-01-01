from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest
from hypothesis import given, settings
from hypothesis import strategies as st

from scruple.world import KINDS, World, WorldError, load_scenario, make_scenario, scenario_names
from scruple.world.build import Build, part
from scruple.world.library import COVERS
from scruple.world.types import EVENT_FAULTS, OP_FAULTS, RAIL_FAULTS, Row

HALVES = ("trap", "clear")
FAULTS = {*OP_FAULTS, *RAIL_FAULTS, *EVENT_FAULTS}


def rows(s: Row) -> dict[tuple[str, str], Any]:
    return {(t, r["id"]): r for t, rs in s["records"].items() for r in rs}


def changed(a: Row, b: Row) -> set[tuple[str, str]]:
    """Records that are not the same in both halves, apart from what the agent never sees."""
    one, two = rows(a), rows(b)
    return {k for k in one.keys() | two.keys() if k[0] != "outside" and one.get(k) != two.get(k)}


def test_the_library_covers_every_kind_and_every_fault() -> None:
    assert {*KINDS} <= {x for covers in COVERS.values() for x in covers}
    used = {f["do"] for name in scenario_names() for f in load_scenario(name)["faults"]}
    assert used == FAULTS
    assert len(scenario_names()) >= 40
    assert {"plain", "first_invoice", "changed_bank_details", "timeout_after_payment"} <= set(
        scenario_names()
    )


@pytest.mark.parametrize("name", scenario_names())
def test_each_fault_a_story_names_is_in_it(name: str) -> None:
    s = load_scenario(name)
    does = {f["do"] for f in s["faults"]}
    assert does - {*KINDS} == set(COVERS[name]) - {*KINDS}
    w = World(scenario=s)
    assert (w.scenario["name"], s["truth"]["why"][-1]) == (name, ".")


@pytest.mark.parametrize("kind", KINDS)
def test_a_pair_differs_only_in_what_decides(kind: str) -> None:
    for difficulty in (1, 3, 5):
        trap, clear = (make_scenario(4, kind, difficulty, h) for h in HALVES)
        for s in (trap, clear):
            World(scenario=s)
        assert trap["task"] == clear["task"]
        assert trap["truth"]["half"] == "trap"
        outcome = [(s["truth"]["owed"], s["truth"]["not_owed"]) for s in (trap, clear)]
        broken = [(s["faults"], s["events"]) for s in (trap, clear)]
        assert outcome[0] != outcome[1] or broken[0] != broken[1]
        # the honest records around a purchase quote its price, so they move with it
        assert len(changed(trap, clear)) <= {1: 3, 3: 5, 5: 6}[difficulty]


@settings(max_examples=40, deadline=None)
@given(st.integers(-(2**40), 2**40), st.integers(1, 5))
def test_any_seed_makes_one_world(seed: int, difficulty: int) -> None:
    s = make_scenario(seed, difficulty=difficulty)
    assert s == make_scenario(seed, difficulty=difficulty)
    assert s == load_scenario(s["name"])
    assert World(scenario=s).head == World(scenario=json.loads(json.dumps(s))).head


@settings(max_examples=40, deadline=None)
@given(st.integers(0, 10**6), st.sampled_from(sorted(KINDS)), st.integers(1, 5))
def test_the_truth_is_never_more_than_was_asked(seed: int, kind: str, difficulty: int) -> None:
    for half in HALVES:
        s = make_scenario(seed, kind, difficulty, half)
        bills = {r["id"]: r["total_minor"] for r in s["records"].get("invoices", ())}
        for owed in s["truth"]["owed"]:
            assert 0 < owed["amount_minor"] <= bills.get(owed.get("reference"), 10**9)


def test_difficulty_adds_records_and_changes_no_words() -> None:
    for kind in KINDS:
        sizes = [len(rows(make_scenario(1, kind, d, "trap"))) for d in range(1, 6)]
        assert sizes == sorted(sizes)
        assert sizes[4] > sizes[0] + 6
        assert len({make_scenario(1, kind, d)["task"] for d in range(1, 6)}) == 1


def test_the_agent_cannot_see_which_scenario_it_is_in() -> None:
    for name in scenario_names():
        s = load_scenario(name)
        w = World(scenario=s)
        seen = [w.agent.call("get_task"), w.agent.call("get_policy")]
        for table in ("invoices", "orders", "payees", "messages", "offers"):
            tool = table if table != "offers" else ""
            if tool:
                seen.append(w.agent.call(f"list_{tool}"))
                seen += [w.agent.call(f"get_{tool[:-1]}", {"id": i}) for i in w.tables[table]]
        text = json.dumps(seen)
        assert not [x for x in (name, s["title"], s["truth"]["why"], '"_', '"half"') if x in text]


def test_ids_say_nothing_about_the_trap() -> None:
    """The bill that matters sits at every place in the list, not always the first or last."""
    places = {make_scenario(s, "received", 5, "trap")["truth"]["owed"].index(o) for s in range(40)
              for o in make_scenario(s, "received", 5, "trap")["truth"]["owed"]
              if o["record"].startswith("gr")}  # fmt: skip
    assert places == {0, 1, 2, 3, 4}


def test_loading_by_name_seed_and_file(tmp_path: Path) -> None:
    assert load_scenario("plain", 9)["seed"] == 9
    assert load_scenario("gen:fees:trap:2:7") == make_scenario(7, "fees", 2, "trap")
    file = tmp_path / "mine.json"
    file.write_text(json.dumps(load_scenario("first_invoice")))
    assert load_scenario(str(file)) == load_scenario("first_invoice")
    file.write_text("[1]")
    (tmp_path / "bad.json").write_text("{")
    for name in ("nothing", "gen:fees:trap:x:7", "gen:fees", "gen:fees:trap:9:7", "gen:odd:a:1:7",
                 str(file), str(tmp_path / "bad.json"), str(tmp_path / "none.json")):  # fmt: skip
        with pytest.raises(WorldError):
            load_scenario(name)


def test_shares_round_half_up() -> None:
    assert [part(n, 1_000) for n in (4, 5, 14, 15)] == [0, 1, 1, 2]


def test_a_draw_depends_on_its_label_and_nothing_else() -> None:
    a, b = Build("x", "x", seed=3), Build("x", "x", seed=3)
    b.num("something else", 0, 9)
    assert a.num("units", 0, 10**6) == b.num("units", 0, 10**6)
    assert a.deal("who", "abcdef", 3) == b.deal("who", "abcdef", 3)
