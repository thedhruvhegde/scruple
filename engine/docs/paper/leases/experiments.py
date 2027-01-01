"""The runs made for the leases paper, beyond those in `results/leases`.

    python docs/paper/leases/experiments.py load CASE [CASE ...]   timed runs, added to load.json
    python docs/paper/leases/experiments.py group CASE [CASE ...]  the same, added to group.json
    python docs/paper/leases/experiments.py kill      real processes, ended with SIGKILL
    python docs/paper/leases/experiments.py planted   the simulation, with one rule removed
    python docs/paper/leases/experiments.py empty     what leases cost when a budget runs out
    python docs/paper/leases/experiments.py pgbench   PostgreSQL with its own test client
    python docs/paper/leases/experiments.py stale     the overspend of shared, stale totals

A CASE is METHOD@RATE or METHOD@RATE:SECONDS, or a name ending in _max from
`scruple.leases.load`. `runs.sh` has the whole list."""

from __future__ import annotations

import json
import mmap
import os
import random
import select
import signal
import sqlite3
import struct
import subprocess
import sys
import tempfile
import time
from array import array
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from multiprocessing import get_context
from multiprocessing.connection import Connection
from pathlib import Path
from typing import Any

from scruple.leases import load, million
from scruple.leases.record import save
from scruple.pay import Signer, SqliteStore
from scruple.pay.lease import Lease, LeaseAuthority
from scruple.pay.lease_holder import LocalSpender, Ticket
from scruple.pay.log import Batcher, FileSink, read_batches
from scruple.pay.receipt import verify_chain
from scruple.pay.state import MemoryStore

DATA = Path(__file__).resolve().parent / "data"
SEED = 20270101
PAYEE = {"api.example": "0xabc"}


def write(name: str, result: dict[str, Any]) -> None:
    command = " ".join(["python docs/paper/leases/experiments.py", *sys.argv[1:]])
    save(name, {"command": command, **result}, DATA)


# --- timed runs --------------------------------------------------------------------------


@contextmanager
def nothing(where: Path, rate: int) -> Iterator[load.Case]:
    """No check at all: what the clock, the interpreter and the machine cost by themselves."""
    yield load.Case([lambda i: True])


@contextmanager
def alone(where: Path, rate: int) -> Iterator[load.Case]:
    """`LocalSpender` with one large lease and no background thread: no log and no refills."""
    holder, owner = Signer(), load.mandate()
    authority = LeaseAuthority(MemoryStore(), {owner.id: owner}.get, facts=[load.Records()])
    lease = authority.grant(owner.id, holder_key=holder.public, payees=PAYEE, scale=4,
                            per_payment=1, limit_minor=1_000, max_count=10**7,
                            ttl_ms=600_000)  # fmt: skip
    spender = LocalSpender(lease, holder, authority_key=authority.signer.public)
    yield load.Case([lambda i: type(spender.spend("api.example", 1, f"pi_{i:09d}")) is Ticket])


METHODS = {
    "nothing": nothing, "stale": load.stale, "lease": load.lease, "authorize": load.authorize,
    "sqlite": load.sqlite, "postgres": load.postgres_one, "http": load.http_check, "alone": alone,
}  # fmt: skip


@contextmanager
def sqlite_group(where: Path) -> Iterator[Callable[[list[str]], bool]]:
    db = sqlite3.connect(where / "pay.db", isolation_level=None)
    db.executescript(
        "PRAGMA journal_mode=WAL; PRAGMA synchronous=FULL;"
        "CREATE TABLE budget (id INTEGER PRIMARY KEY, used INTEGER, total INTEGER);"
        "CREATE TABLE paid (id TEXT PRIMARY KEY) WITHOUT ROWID;"
        "INSERT INTO budget VALUES (0, 0, 1000000000000);"
    )

    def decide(ids: list[str]) -> bool:
        n = len(ids)
        db.execute("BEGIN IMMEDIATE")
        room = db.execute("UPDATE budget SET used = used + ? WHERE used + ? <= total", (n, n))
        db.executemany("INSERT INTO paid VALUES (?)", ((x,) for x in ids))
        db.execute("COMMIT" if room.rowcount else "ROLLBACK")
        return room.rowcount == 1

    yield decide
    db.close()


@contextmanager
def postgres_group(where: Path) -> Iterator[Callable[[list[str]], bool]]:
    import psycopg

    with load.cluster() as url, psycopg.connect(url, autocommit=True) as link:
        link.execute("CREATE TABLE budget (id int PRIMARY KEY, used bigint, total bigint)")
        link.execute("CREATE TABLE paid (id text PRIMARY KEY)")
        link.execute("INSERT INTO budget VALUES (0, 0, %s)", (load.BUDGET,))
        ask = ("WITH room AS (UPDATE budget SET used = used + %s WHERE used + %s <= total"
               " RETURNING id) INSERT INTO paid SELECT unnest(%s::text[]) FROM room")  # fmt: skip
        yield lambda ids: link.execute(ask, (len(ids), len(ids), ids)).rowcount == len(ids)


GROUPED = {"sqlite_group": sqlite_group, "postgres_group": postgres_group}


def grouped(method: str, rate: int, n: int, where: Path) -> dict[str, Any]:
    """One loop takes every payment that is due and decides them in one synced transaction.
    An approval counts when its transaction is on disk. Only the case where a whole group
    fits the budget is written, because no budget runs out here."""
    due, start, end = (array("q", bytes(8 * n)) for _ in range(3))
    before, pause, i, groups = os.getloadavg()[0], select.poll(), 0, 0
    with GROUPED[method](where) as decide:
        t0 = load.ns() + 1_000_000_000  # filling in a million due times takes a while
        for k in range(n):
            due[k] = t0 + k * 1_000_000_000 // rate
        assert load.ns() < t0
        while i < n:
            began = load.ns()
            if began < due[i]:
                pause.poll(0)
                continue
            j = min(n, (began - t0) * rate // 1_000_000_000 + 1)
            assert decide([f"pi_{k:09d}" for k in range(i, j)])
            done = load.ns()
            for k in range(i, j):
                start[k], end[k] = began, done
            i, groups = j, groups + 1
    return {"what": " ".join((grouped.__doc__ or "").split()), "rate": rate, "n": n, "approved": n,
            "workers": 1, "per_second": round(n / ((end[-1] - start[0]) / 1e9)), "groups": groups,
            "from_schedule_us": load.spread(due, end), "service_us": load.spread(start, end),
            "load_before": round(before, 2), "load_after": round(os.getloadavg()[0], 2),
            "nice": os.nice(0), "at": int(time.time())}  # fmt: skip


def timed(cases: list[str], file: str) -> None:
    for case in cases:
        name, _, seconds = case.partition(":")
        method, _, rate = name.partition("@")
        n = int(rate or 0) * int(seconds or 4)
        with tempfile.TemporaryDirectory() as where:
            if method in GROUPED:
                got = grouped(method, int(rate), n, Path(where))
            else:
                if rate:
                    load.CASES[name] = (METHODS[method], int(rate), n)
                got = load.measure(name, Path(where))
        path = DATA / f"{file}.json"
        runs = json.loads(path.read_text())["runs"] if path.exists() else []
        runs.append({"case": name, **{k: v for k, v in got.items() if k != "what"}})
        write(file, {"command": "sh docs/paper/leases/runs.sh", "runs": runs})
        print(json.dumps(runs[-1]), flush=True)


def pgbench(seconds: int = 10) -> None:
    """The PostgreSQL rows again with its own test client, which is not held back by Python:
    eight callers, as fast as they will go, in the same statement as `load.postgres_one`."""
    import psycopg

    tool = sorted(Path("/usr/lib/postgresql").glob("*/bin/pgbench"))[-1]
    rows: dict[str, list[float]] = {}
    with load.cluster() as url, tempfile.TemporaryDirectory() as where:
        with psycopg.connect(url, autocommit=True) as link:
            link.execute("CREATE TABLE budget (id int PRIMARY KEY, used bigint, total bigint)")
            link.execute("CREATE TABLE paid (id text PRIMARY KEY)")
            link.execute("INSERT INTO budget SELECT n, 0, %s FROM generate_series(0, 999) n",
                         (load.BUDGET,))  # fmt: skip
            version = link.info.server_version // 10_000
        script = Path(where) / "pay.sql"
        script.write_text(
            "\\set b random(0, :last)\n"
            "WITH room AS (UPDATE budget SET used = used + 1 WHERE id = :b AND used < total"
            " RETURNING id) INSERT INTO paid SELECT gen_random_uuid()::text FROM room;\n"
        )
        host = url.split()[0].removeprefix("host=")
        for _ in range(3):
            for budgets in (1, 1_000):
                said = subprocess.run(  # noqa: S603
                    [str(tool), "-n", "-M", "prepared", "-c", "8", "-j", "2", "-T", str(seconds),
                     "-D", f"last={budgets - 1}", "-f", str(script), "-h", host, "-U", "load",
                     "postgres"],
                    check=True, capture_output=True, text=True).stdout  # fmt: skip
                tps = float(said.split("tps = ")[1].split()[0])
                rows.setdefault(str(budgets), []).append(round(tps))
                print(budgets, tps, flush=True)
    write("pgbench", {"what": " ".join((pgbench.__doc__ or "").split()), "version": version,
                      "seconds": seconds, "per_second_by_budgets": rows})  # fmt: skip


# --- a real crash ------------------------------------------------------------------------

KILLS, KILL_RATE = 60, 20_000


def doomed(link: Connection, shared: str, log: str, issuer: str) -> None:
    """A holder in its own process. It counts its approvals in a file mapped into memory,
    which outlives the process, so the count does not depend on the holder's log."""
    key = Signer()
    link.send(key.public)
    lease = link.recv()
    spender = LocalSpender(lease, key, authority_key=issuer,
                           log=Batcher(key, lease.id, FileSink(Path(log))))  # fmt: skip
    with open(shared, "r+b") as f:
        count = mmap.mmap(f.fileno(), 8)
    spender.start()
    link.send(key.public)

    def call(i: int) -> bool:
        ok = type(spender.spend("api.example", 1, f"p{i}")) is Ticket
        if ok:
            struct.pack_into("q", count, 0, i + 1)
        return ok

    load.drive([call], 2 * KILL_RATE, KILL_RATE)


def kill() -> None:
    """Kill a busy holder at a random moment, then settle its lease both ways."""
    rng, rows, context = random.Random(SEED), [], get_context("spawn")
    issuer, owner, late = Signer(), load.mandate(), [0]  # ms this clock is put ahead
    for n in range(KILLS):
        with tempfile.TemporaryDirectory() as where:
            folder = Path(where)
            authority = LeaseAuthority(
                SqliteStore(folder / "pay.db"), {owner.id: owner}.get, issuer,
                facts=[load.Records()], now=lambda: time.time_ns() // 1_000_000 + late[0],
            )  # fmt: skip
            (folder / "count").write_bytes(bytes(8))
            here, there = context.Pipe()
            paths = str(folder / "count"), str(folder / "log")
            p = context.Process(target=doomed, args=(there, *paths, issuer.public))
            p.start()
            public = here.recv()
            lease = authority.grant(owner.id, holder_key=public, payees=PAYEE, scale=4,
                                    limit_minor=2 * KILL_RATE // 10_000, per_payment=1)  # fmt: skip
            here.send(lease)
            here.recv()
            time.sleep(rng.uniform(0.1, 1.5))
            assert p.pid is not None
            os.kill(p.pid, signal.SIGKILL)
            p.join()
            approved = struct.unpack("q", (folder / "count").read_bytes())[0]
            batches = read_batches(folder / "log")
            assert verify_chain([b.head for b in batches], public) is None
            late[0] = lease.not_after + lease.skew_ms + authority.rail_ms - lease.not_before
            total = -(-approved // 10**lease.scale) if n % 2 else None
            authority.reclaim(authority.overdue()[0], total)
            late[0] = 0
            spend = authority.store.get(lease.id)
            assert spend is not None
            rows.append({
                "approved": approved, "on_disk": sum(len(b.records) for b in batches),
                "limit": lease.limit, "rail_total_given": total is not None,
                "booked": spend.amount_minor * 10**lease.scale,
            })  # fmt: skip
            print(n, rows[-1], flush=True)
    write("kill", {"what": "real processes ended with SIGKILL; no money moves", "seed": SEED,
                   "rate": KILL_RATE, "rows": rows})  # fmt: skip


# --- one rule removed --------------------------------------------------------------------


class NoRailDelay(LeaseAuthority):
    def _settle(self, lease: Lease, used: int, said: Any = None) -> int:
        rail_ms, self.rail_ms = self.rail_ms, 0
        try:
            return super()._settle(lease, used, said)
        finally:
            self.rail_ms = rail_ms


class NoWait(LeaseAuthority):
    def _over(self, lease: Lease) -> int:
        return 0


class NothingAfterCrash(LeaseAuthority):
    def reclaim(self, lease: Lease, charged_minor: int | None = None) -> int:
        return super().reclaim(lease, charged_minor or 0)


class OneLess(LeaseAuthority):
    def _settle(self, lease: Lease, used: int, said: Any = None) -> int:
        return super()._settle(lease, max(used - 1, 0), said)


class Deaf(LeaseAuthority):
    def live(self, lease: Lease) -> bool:
        return True


PLANTED: dict[str, type[LeaseAuthority]] = {
    "nothing removed": LeaseAuthority, "rail delay": NoRailDelay, "reclaim waits": NoWait,
    "whole lease": NothingAfterCrash, "rounding": OneLess, "revocation": Deaf,
}  # fmt: skip


def planted(worlds: int = 200) -> None:
    """How many simulated worlds notice each missing rule?"""
    found = {}
    for name, authority in PLANTED.items():
        played = [million.play(n, authority=authority) for n in range(worlds)]
        bad = [w for w in played if w.broken]
        found[name] = {"worlds": worlds, "broken": len(bad),
                       "approved": sum(w.tally["approved"] for w in played),
                       "example": bad[0].broken[0] if bad else ""}  # fmt: skip
        print(name, found[name], flush=True)
    write("planted", {"what": "simulated worlds, one rule of the authority removed",
                      "seed": million.SEED, "found": found})  # fmt: skip


# --- the end of a budget -----------------------------------------------------------------


def drain(size_minor: int, total_minor: int, seed: int) -> dict[str, float]:
    """Four holders with unequal traffic share one budget until every one of them is refused.
    Simulated time, 20,000 payments of 1 unit a second, and a tick every 5 ms."""
    rng, at, unit = random.Random(seed), [load.mandate().valid_from + load.DAY], 100
    authority = LeaseAuthority(MemoryStore(), {"m1": load.mandate(total_minor)}.get,
                               facts=[load.Records()], now=lambda: at[0])  # fmt: skip
    holders = []
    for _ in range(4):
        key = Signer()
        first = authority.grant("m1", holder_key=key.public, payees=PAYEE, scale=2,
                                limit_minor=size_minor, per_payment=1)  # fmt: skip
        holders.append(LocalSpender(first, key, authority_key=authority.signer.public,
                                    source=authority, now=lambda: at[0]))  # fmt: skip
    spent, first_no, no, i = 0, 0, [False] * 4, 0
    while not all(no):
        if i % 100 == 0:
            at[0] += 5
            for h in holders:
                h.tick()
        who = rng.choices(range(4), (1, 2, 3, 4))[0]
        ok = type(holders[who].spend("api.example", 1, str(i))) is Ticket
        spent, no[who], i = spent + ok, not ok, i + 1
        if not ok and not first_no:
            first_no = spent
    for h in holders:
        h.close()
    budget = total_minor * unit
    return {"first_refusal": first_no / budget, "spent": spent / budget}


def empty(total_minor: int = 2_000) -> None:
    rows = []
    for parts in (8, 16, 40, 100, 400):
        runs = [drain(total_minor // parts, total_minor, SEED + k) for k in range(10)]
        rows.append({"leases_in_budget": parts, **{
            k: {"mean": sum(r[k] for r in runs) / 10, "least": min(r[k] for r in runs)}
            for k in ("first_refusal", "spent")}})  # fmt: skip
        print(rows[-1], flush=True)
    write("empty", {"what": " ".join((drain.__doc__ or "").split()), "seed": SEED,
                    "total_minor": total_minor, "rows": rows})  # fmt: skip


def stale() -> None:
    write("stale", load.overspends())


RUNS: dict[str, Callable[[], None]] = {
    "kill": kill, "planted": planted, "empty": empty, "stale": stale, "pgbench": pgbench,
}  # fmt: skip

if __name__ == "__main__":
    if sys.argv[1:2] in (["load"], ["group"]):
        timed(sys.argv[2:], sys.argv[1])
    elif len(sys.argv) == 2 and sys.argv[1] in RUNS:
        RUNS[sys.argv[1]]()
    else:
        sys.exit(__doc__)
