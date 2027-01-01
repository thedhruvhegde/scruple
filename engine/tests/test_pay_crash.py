"""Two processes pay from one budget and are killed at random points, again and again.

A killed process is not a power cut: what the system had not yet written to disk survives the
first and not the second. For a power cut we rely on SQLite's `synchronous=FULL`."""

from __future__ import annotations

import random
import sqlite3
import subprocess
import sys
from collections import Counter
from contextlib import suppress
from dataclasses import replace
from pathlib import Path

import pytest

from scruple.pay import Intent, Outcome, PayError, Scrumple, Signer, Term, verify_chain
from scruple.pay.sqlite import SqliteStore
from tests.pay_store_contract import NOW, M, left, pay

EACH = 1_000
ROOM = 300 * EACH  # each turn adds this much budget, so some processes reach the end of it


class FileRail:
    """A bank in a file: one line for each payment made, and it never forgets an id."""

    name = "file"

    def __init__(self, path: Path) -> None:
        self.path = path

    def made(self) -> list[str]:
        return self.path.read_text().split() if self.path.exists() else []

    def pay(self, i: Intent) -> Outcome:
        with self.path.open("a") as f:
            f.write(i.id + "\n")
        return Outcome(i.id, "succeeded", i.amount_minor, i.currency)

    def status(self, intent_id: str) -> Outcome | None:
        paid = intent_id in self.made()
        return Outcome(intent_id, "succeeded", EACH, "USD") if paid else None

    def refund(self, intent_id: str, amount_minor: int, key: str) -> Outcome:
        raise NotImplementedError


class Known:
    def terms(self, i: Intent) -> tuple[Term, ...]:
        return (Term("payee", "is", "s1", "record", "vendor master"),)


def client(where: Path, budget: int) -> Scrumple:
    return Scrumple(replace(M, total_minor=budget), FileRail(where / "bank"), [Known()],
                    now=lambda: NOW,
                    store=SqliteStore(where / "p.db"),
                    signer=Signer.from_file(where / "key"))  # fmt: skip


def child(where: Path, name: str, budget: int) -> None:
    """Pay for ever, saying each id before it is sent and after the answer is stored."""
    c, n = client(where, budget), 0
    while True:
        i = pay(f"{name}-{n}", EACH)
        print("try", i.id, flush=True)
        if not c.pay(i).paid:
            return
        print("done", i.id, flush=True)
        n += 1


@pytest.mark.slow
def test_nothing_is_lost_when_processes_are_killed(tmp_path: Path) -> None:
    rnd, tried, done = random.Random(4), set[str](), set[str]()
    budget = 0
    for turn in range(20):
        budget += ROOM
        run = [subprocess.Popen(
            [sys.executable, "-c",
             "import sys; from pathlib import Path; from tests.test_pay_crash import child; "
             "child(Path(sys.argv[1]), sys.argv[2], int(sys.argv[3]))",
             str(tmp_path), f"{turn}{who}", str(budget)],
            stdout=subprocess.PIPE, text=True, cwd=Path(__file__).parents[1],
        ) for who in "ab"]  # fmt: skip
        said = []
        for p in run:
            assert p.stdout is not None
            said += [p.stdout.readline() for _ in range(rnd.randint(1, 30))]
            for _ in range(rnd.randrange(150_000)):
                pass  # so that the kill lands anywhere in a payment, not only after a line
            p.kill()
        for p in run:
            assert p.stdout is not None
            said += p.stdout.read().splitlines()  # not `communicate`: it skips what is buffered
            p.wait()
        words = [line.split() for line in said]
        tried |= {w[1] for w in words if len(w) == 2 and w[0] == "try"}
        done |= {w[1] for w in words if len(w) == 2 and w[0] == "done"}
        check(tmp_path, done, budget)

    c = client(tmp_path, budget)
    assert isinstance(c.rail, FileRail)
    begun = {i for i in tried if c.store.get(i) is not None}
    open_ = {i for i in begun if (s := c.store.get(i)) and s.state == "held"}
    for i in sorted(tried):  # after a crash, a caller simply asks again
        with suppress(PayError):
            c.pay(pay(i, EACH))
    states = {s.state for i in begun if (s := c.store.get(i))}
    assert states == {"spent"}
    assert open_, "no process was killed inside a payment, so this run tested nothing"
    check(tmp_path, done, budget)


def check(where: Path, done: set[str], budget: int) -> None:
    c = client(where, budget)
    assert isinstance(c.rail, FileRail)
    made = Counter(c.rail.made())
    assert all(n == 1 for n in made.values())  # nothing was paid twice
    for i in made:  # money only moves inside a reservation that is still there
        s = c.store.get(i)
        assert s is not None and s.state != "released"
    for i in done:  # what was answered is still known, with both receipts
        s = c.store.get(i)
        assert s is not None and s.state == "spent" and len(c.store.receipts(i)) >= 2
    assert verify_chain(c.receipts, c.signer.public) is None
    with sqlite3.connect(where / "p.db") as db:
        count, net = db.execute("SELECT COUNT(*), SUM(net) FROM spends").fetchone()
        assert db.execute("PRAGMA integrity_check").fetchone() == ("ok",)
    db.close()
    assert net == count * EACH <= budget and left(c.store, c.mandate) == budget - net
    assert isinstance(c.store, SqliteStore)
    c.store.close()
