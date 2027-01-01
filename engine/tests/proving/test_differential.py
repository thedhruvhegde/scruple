"""Few runs of each pair, to keep the code honest. `python -m scruple.proving.differential` makes
as many as you like, and says which were run for the results."""

from __future__ import annotations

import json
import shutil
from collections.abc import Callable, Iterator
from dataclasses import replace
from pathlib import Path
from random import Random
from threading import current_thread, main_thread
from typing import Any

import pytest
from hypothesis import HealthCheck, given, settings

from scruple.pay import Intent, Mandate, MemoryStore, PayError, Spend
from scruple.pay.lease_holder import LocalSpender
from scruple.proving import differential, languages, leasing
from scruple.proving.leasing import lease_run
from scruple.proving.overlap import Turns, overlap
from scruple.proving.trace import Make, Trace, trace_from

from .test_trace import traces

few = settings(deadline=None, suppress_health_check=[HealthCheck.function_scoped_fixture])
node = pytest.mark.skipif(shutil.which("node") is None, reason="needs Node 22")


def pick(n: int) -> Callable[[int], int]:
    return Random(n).randrange


@node
def test_python_and_typescript_agree() -> None:
    asked = [languages.question(pick(n)) for n in range(3_000)]
    assert languages.disagreements(asked) == []
    answers = [languages.python(json.dumps(q)) for q in asked]
    refused = sum("refused" in a for a in answers)
    assert refused > 300 and len(asked) - refused > 1_000  # about half is refused by both


@node
def test_a_rule_that_differs_is_seen(monkeypatch: pytest.MonkeyPatch) -> None:
    from scruple.pay import decide

    def other(*args: Any, **kwargs: Any) -> Any:
        d = decide(*args, **kwargs)
        return replace(d, covered=()) if d.approved else d

    monkeypatch.setattr(languages, "decide", other)
    assert languages.disagreements(languages.question(pick(n)) for n in range(3_000))


@settings(few, max_examples=25)
@given(trace=traces())
def test_the_stores_agree(trace: Trace, tmp_path: Path) -> None:
    assert differential.stores(trace, tmp_path) == []


@pytest.mark.slow
@pytest.mark.postgres
def test_postgres_agrees(postgres_url: str, tmp_path: Path) -> None:
    with differential.runs("postgres", tmp_path, postgres_url) as run:
        for n in range(100):
            assert run(n) == [], n


@pytest.fixture(scope="module")
def company(tmp_path_factory: pytest.TempPathFactory) -> Iterator[Callable[[], Make]]:
    with differential.service(tmp_path_factory.mktemp("net")) as sign_up:
        yield sign_up


@settings(few, max_examples=12)
@given(trace=traces())
def test_the_service_agrees_while_the_bank_is_well(
    trace: Trace, company: Callable[[], Make]
) -> None:
    """A bank that fails shows findings J-D1 and J-D2, and a void J-D6: `test_diff_found.py`."""
    assert differential.remote(differential.well(trace), company) == []


@pytest.mark.sweep
def test_the_service_agrees_when_the_bank_fails(company: Callable[[], Make]) -> None:
    wrong = {n: x for n in range(700)
             if (x := differential.remote(trace_from(pick(n)), company))}  # fmt: skip
    assert wrong == {}


def test_a_lease_never_says_yes_alone() -> None:
    done = [lease_run(pick(n)) for n in range(150)]
    assert [wrong for _, wrong in done if wrong] == []
    assert sum(asked for asked, _ in done) > 200


def test_a_lease_that_forgets_its_limit_is_seen(monkeypatch: pytest.MonkeyPatch) -> None:
    class Loose(LocalSpender):
        def _switch(self, at: int) -> bool:
            self._left, self._count = self._lease.limit, 0
            return True

    monkeypatch.setattr(leasing, "LocalSpender", Loose)
    assert any(lease_run(pick(n))[1] for n in range(150))


def one(store: MemoryStore) -> Callable[[], MemoryStore]:
    return lambda: store


def wrong(x: list[str]) -> list[str]:
    return [w for w in x if not w.startswith("known")]


def test_overlapping_payers_and_crashes_lose_nothing() -> None:
    for n in range(400):
        assert wrong(overlap(pick(n), one(MemoryStore()))) == [], n


def test_overlapping_payers_on_one_sqlite_file(tmp_path: Path) -> None:
    with differential.runs("overlap-file", tmp_path, "") as run:
        for n in range(25):
            assert wrong(run(n)) == [], n


def test_a_budget_that_is_read_too_early_is_seen() -> None:
    """A test of the harness: this store looks at the room in one step, and takes it in another."""

    class Racy(MemoryStore):
        def reserve(self, mandate: Mandate, intent: Intent, digest: str, now: int,
                    **k: Any) -> Spend:  # fmt: skip
            return super().reserve(replace(mandate, total_minor=10**9, max_payments=None), intent,
                                   digest, now, **k)  # fmt: skip

    found = {x for n in range(400) for x in overlap(pick(n), one(Racy()))}
    assert "over_budget" in found


def test_a_store_that_forgets_what_was_paid_is_seen() -> None:
    """V2. A test of the harness: with this store one bill is paid under two ids."""

    class Forgets(MemoryStore):
        def reserve(self, mandate: Mandate, intent: Intent, digest: str, now: int,
                    **k: Any) -> Spend:  # fmt: skip
            return super().reserve(mandate, replace(intent, reference=None), digest, now, **k)

    assert "over_owed" in {x for n in range(200) for x in overlap(pick(n), one(Forgets()))}


def test_a_crash_of_the_client_is_never_called_known() -> None:
    """V6. A void that races a send explains money over a limit and nothing else."""

    class Breaks(MemoryStore):
        def commit(self, *a: Any, **k: Any) -> Spend:
            if current_thread() is not main_thread():  # one of the payers at once
                raise RuntimeError("the disk is full")
            return super().commit(*a, **k)

    raised = [x for n in range(300) for x in overlap(pick(n), one(Breaks())) if "disk" in x]
    assert raised
    assert not any(x.startswith("known") for x in raised)


def test_turns_follow_the_given_order_and_report_errors() -> None:
    said: list[str] = []

    def job(name: str) -> Callable[[], None]:
        def run() -> None:
            for step in "12":
                said.append(name + step)
                turns.pause()
            if name == "b":
                raise PayError("odd", "b fails")

        return run

    turns = Turns([job("a"), job("b")])
    order = iter([0, 1, 1, 0, 0, 1])
    turns.play(lambda live: (next(order), False))
    assert said == ["a1", "b1", "b2", "a2"]
    assert [str(e) for e in turns.errors] == ["b fails"]


@pytest.mark.parametrize(
    "pair", ["ts", "stores", "remote-well", "rules", "lease", "overlap", "overlap-file"]
)
def test_the_command_makes_runs(pair: str, capsys: pytest.CaptureFixture[str]) -> None:
    assert differential.main([pair, "5"]) == 0
    assert f"{pair}: 5 runs, 0 wrong" in capsys.readouterr().out


def test_the_command_names_the_run_that_failed(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setattr(differential, "rules", lambda trace: ["paid_twice"])
    assert differential.main(["rules", "3", "--start", "7"]) == 1
    out = capsys.readouterr().out
    assert "3 times, first in run 7: paid_twice" in out and "3 runs, 3 wrong" in out
