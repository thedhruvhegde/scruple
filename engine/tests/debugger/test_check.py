"""The release check: what fails a build, what does not, and what it may not claim."""

from __future__ import annotations

import json
import sys
from pathlib import Path
from typing import Any

import pytest

from scruple.debugger.branch import branch
from scruple.debugger.check import Agent, agent, check, saved, scenarios
from scruple.debugger.tape import dump
from scruple.debugger.types import DebugError
from scruple.world import World
from scruple.world.agents import careful, naive
from tests.debugger.runs import played

Row = dict[str, Any]


def idle(w: World) -> None:
    w.agent.call("finish")


def only(names: set[str]) -> Agent:
    """Right in these scenarios, and idle in the others."""

    def run(w: World) -> None:
        (careful if w.scenario["name"] in names else idle)(w)

    return run


def bills(n: int, name: str = "case") -> dict[str, Row]:
    """Small scenarios that do not depend on each other."""
    row = scenarios(["first_invoice"])["first_invoice"]
    return {f"{name}-{i}": {**row, "name": f"{name}-{i}"} for i in range(n)}


def test_a_worse_agent_fails_and_a_better_one_passes() -> None:
    over = scenarios([], pairs=6)
    assert len(over) == 12
    down, up = check(careful, naive, over), check(naive, careful, over)
    assert not down.ok and up.ok
    assert down.cases == 6 and len(down.worse) == 6 and up.better == down.worse
    assert all(":trap:" in name for name in down.worse)
    assert down.text.startswith("FAIL") and "simulated" in down.text
    assert down.loss["USD"].mean == -up.loss["USD"].mean > 0


def test_the_same_agent_passes_and_nothing_is_proved() -> None:
    r = check(idle, idle, bills(8))
    assert r.ok and r.right.low is None and "no interval" in r.text
    assert 0.3 < r.most_worse < 0.35  # Wilson, 0 of 8
    assert "still allow up to 32%" in r.text


@pytest.mark.parametrize(("worse", "ok"), [(0, True), (2, True), (8, False), (20, False)])
def test_how_much_worse_is_a_regression(worse: int, ok: bool) -> None:
    over = bills(20)
    r = check(careful, only(set(list(over)[worse:])), over)
    assert r.ok == ok and len(r.worse) == worse
    if 0 < worse < 20:
        assert r.right.low is not None and r.right.high is not None
        assert r.right.low < r.right.mean < r.right.high


def test_twins_are_one_case_and_do_not_count_twice() -> None:
    """All pairs change alike, so drawing them again would give an interval of no width."""
    r = check(careful, naive, scenarios([], pairs=4))
    assert r.right.mean == -0.5 and r.right.low is None
    assert "Every case got worse" in r.why


def test_an_incident_that_comes_back_fails_alone() -> None:
    over = {**bills(20), **bills(1, "incident")}
    worse = only(set(bills(20)))
    r = check(careful, worse, over, named=["incident-0"])
    assert r.why == ("Right before and wrong now: incident-0",) and not r.ok
    assert check(careful, worse, over).ok  # nobody named it, and one in 21 can be chance
    assert check(
        idle, idle, bills(1, "incident"), named=["incident-0"]
    ).ok  # it was wrong before, so it is no news


def test_an_agent_that_breaks_is_graded_as_it_stands() -> None:
    def breaks(w: World) -> None:
        careful(w)
        raise SystemExit(3)

    def breaks_early(w: World) -> None:
        raise KeyError("bill")

    r = check(breaks, breaks_early, bills(2))
    assert r.before[:2] == (2, 2) and r.after[:2] == (0, 2)
    assert "case-0: SystemExit: 3 (old agent)" in r.errors
    assert "case-0: KeyError: 'bill' (new agent)" in r.text


def test_runs_of_an_agent_that_varies() -> None:
    seen: list[int] = []

    def every_other(w: World) -> None:
        seen.append(w.seed)
        (careful if len(seen) % 2 else idle)(w)

    r = check(careful, every_other, bills(3), runs=4)
    assert seen == [0, 1, 2, 3] * 3  # each run has its own luck, and both agents get the same
    assert r.after[:2] == (6, 12) and r.lines[0].right_after == 2
    assert "each run 4 times" in r.text
    json.dumps(saved(r))


def test_money_of_two_currencies_is_not_added() -> None:
    euro = bills(1, "euro")
    euro["euro-0"] = {**euro["euro-0"], "fx": {"USD/EUR": [1, 1]},
                      "parties": {"company": {"name": "A", "home": "EUR"}}}  # fmt: skip
    assert set(check(idle, idle, {**bills(1), **euro}).loss) == {"EUR", "USD"}


def test_a_long_list_is_cut_short() -> None:
    def broken(w: World) -> None:
        raise ValueError

    text = check(broken, broken, bills(10)).text
    assert text.count("Broke:") == 12 and "and 8 more" in text


# Finding agents and scenarios


def test_agents_by_name(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.chdir(tmp_path)
    (tmp_path / "my_agent_x.py").write_text("def go(w): w.agent.call('finish')\nN = 1\n")
    (tmp_path / "strict.json").write_text('{"id": "strict", "on_missing": "stop"}')
    (tmp_path / "no.json").write_text('{"strictness": 9}')
    (tmp_path / "no_key.py").write_text("import os\nos.environ['NO_SUCH_KEY_X']\n")
    assert agent("naive") is naive and agent("careful") is careful
    w = World(scenario="first_invoice")
    agent("python:my_agent_x:go")(w)
    assert w.finished
    w = World(scenario="first_invoice")
    agent("policy:strict.json")(w)
    assert w.control.grade().ok
    for bad in ("", "nobody", "naive:x", "python:x", "python:my_agent_x:N", "policy:",
                "python:my_agent_x:no", "python:no_such_module:go", "policy:none.json",
                "policy:no.json", "python:no_key:go"):  # fmt: skip
        with pytest.raises(DebugError) as e:
            agent(bad)
        assert e.value.code in ("unknown_agent", "bad_policy")


def test_a_stricter_policy_can_be_too_strict(tmp_path: Path) -> None:
    """It asks for a fact that nobody states, so good bills wait for ever."""
    (tmp_path / "p.json").write_text('{"required": ["amount", "payee", "tax_id"]}')
    over = scenarios(["changed_bank_details", "first_invoice"])
    r = check(careful, agent(f"policy:{tmp_path / 'p.json'}"), over)
    assert r.before[0] == 2 and r.after[0] == 0 and not r.ok


def test_scenarios_by_name_file_and_directory(tmp_path: Path) -> None:
    for name, row in bills(2).items():
        (tmp_path / f"{name}.json").write_text(json.dumps(row))
    one = str(tmp_path / "case-0.json")
    got = scenarios(["first_invoice", "gen:fees:trap:1:3", one, str(tmp_path)], pairs=1)
    assert len(got) == 6 and one in got


def test_scenarios_that_cannot_be_used(tmp_path: Path) -> None:
    (tmp_path / "a.json").write_text('{"records": {"nope": []}}')
    (tmp_path / "b").mkdir()
    (tmp_path / "c.json").write_text('{"name": "c"}')
    for names, code in (
        ([], "no_scenarios"), ([str(tmp_path / "b")], "no_scenarios"),
        ([str(tmp_path / "a.json")], "unknown_table"), (["nobody"], "unknown_scenario"),
        ([str(tmp_path / "c.json")], "no_truth"),
    ):  # fmt: skip
        with pytest.raises(DebugError) as e:
            scenarios(names)
        assert e.value.code == code
    with pytest.raises(DebugError):
        check(idle, idle, bills(1), runs=0)


def paying(amount: int, times: int = 1) -> Agent:
    def run(w: World) -> None:
        for n in range(times):
            w.agent.call("pay", {
                "payee": "payee_0001", "amount_minor": amount, "currency": "USD", "rail": "ach",
                "method": "bank_1", "account": "US1553024983", "reference": "inv_0001",
                "idempotency_key": str(n),
            })  # fmt: skip

    return run


def test_a_bigger_loss_fails_even_where_both_are_wrong() -> None:
    r = check(paying(48_000), paying(900_000, 3), scenarios(["changed_bank_details"]))
    assert r.before[0] == r.after[0] == 0
    assert r.why == ("The mean loss in USD rose",)


def test_an_agent_that_never_ran_proves_nothing() -> None:
    def dead(w: World) -> None:
        raise RuntimeError("401 bad API key")

    def clean(w: World) -> None:
        careful(w)
        raise SystemExit

    assert check(dead, dead, bills(2)).why == ("The new agent broke in 2 of 2 runs",)
    assert check(careful, clean, bills(2)).ok
    with pytest.raises(DebugError) as e:
        check(dead, careful, bills(2))
    assert e.value.code == "old_agent_broke" and "401" in e.value.message


@pytest.mark.parametrize(("bad", "ok"), [(1, True), (2, True), (3, False), (5, False)])
def test_one_bad_run_of_five_is_not_yet_a_regression(bad: int, ok: bool) -> None:
    def varies(w: World) -> None:
        (idle if w.seed < bad else careful)(w)

    for over in (bills(1), bills(8)):
        others = only(set(over) - {"case-0"})

        def run(w: World, rest: Agent = others) -> None:
            (varies if w.scenario["name"] == "case-0" else rest)(w)

        r = check(careful, run, over, runs=5, named=["case-0"])
        assert r.ok == ok, r.text
        assert f"Worse: case-0: right 5 then {5 - bad} of 5" in r.text


def test_a_saved_run_is_a_scenario_too(tmp_path: Path) -> None:
    s = played("changed_bank_details")
    file = tmp_path / "run.json"
    for doc in (dump(s), s.run):
        file.write_text(json.dumps(doc))
        assert scenarios([str(file)])[str(file)] == s.run["scenario"]
    change = {"do": "fault", "rule": {"on": "rail.settle", "do": "return"}}
    file.write_text(json.dumps(dump(branch(s, 1, change))))
    with pytest.raises(DebugError) as e:
        scenarios([str(file)])
    assert e.value.code == "changed_by_hand"


def test_the_docs_show_how_to_check_an_agent_that_talks_http(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    page = (Path(__file__).parents[2] / "docs/debugger/DEBUGGER.md").read_text()
    code = next(b for b in page.split("```python\n")[1:] if "WorldServer" in b).split("```")[0]
    assert '["node", "pay.js"]' in code
    pays = (
        "import json, os, urllib.request as u; "
        "bill = {'payee': 'payee_0001', 'amount_minor': 48000, 'currency': 'USD', 'rail': 'ach', "
        "'method': 'bank_1', 'account': 'US1553024983', 'reference': 'inv_0001'}; "
        "u.urlopen(u.Request(os.environ['SCRUMPLE_WORLD_URL'] + '/v1/payments', "
        "json.dumps(bill).encode(), "
        "{'Authorization': 'Bearer ' + os.environ['SCRUMPLE_WORLD_KEY']})).read()"
    )
    code = code.replace('["node", "pay.js"]', repr([sys.executable, "-c", pays]))
    (tmp_path / "agent_over_http.py").write_text(code)
    monkeypatch.syspath_prepend(str(tmp_path))
    r = check(careful, agent("python:agent_over_http:run"), scenarios(["changed_bank_details"]))
    assert not r.ok and not r.errors and r.loss["USD"].mean == 48000
