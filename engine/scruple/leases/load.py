"""How fast is a lease, next to the other ways to check a payment? An open-loop load test.

    python -m scruple.leases.load                 every case, about 15 minutes
    python -m scruple.leases.load lease_20000     one case

Runs are added to the results file and none is dropped; delete the file to start again.
Payments are due at a fixed rate, and latency counts from when a payment was *due*, not from
when we got round to it, so a stall delays everything behind it, as it would for a real caller.
Time inside the call is reported beside it. Garbage collection stays on. Everything is
Python on one machine: the generator shares its processor cores, and for a lease also its
interpreter, with the work being measured. No network is crossed and no money moves."""

from __future__ import annotations

import argparse
import http.client
import json
import multiprocessing
import os
import platform
import select
import shutil
import socket
import sqlite3
import subprocess
import sys
import tempfile
import threading
import time
from array import array
from collections.abc import Callable, Iterator, Sequence
from contextlib import contextmanager
from dataclasses import dataclass
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from importlib.metadata import version
from multiprocessing.connection import Connection
from pathlib import Path
from typing import Any

from ..pay import Intent, Mandate, MemoryStore, Scrumple, Signer, Term
from ..pay.canon import plain
from ..pay.lease import LeaseAuthority, LocalSpender, Ticket
from ..pay.log import Batch, Batcher, FileSink

RESULTS = Path(__file__).parents[2] / "results" / "leases" / "load.json"
Call = Callable[[int], bool]  # pay number i; True if approved
ns = time.perf_counter_ns
DAY = 86_400_000
BUDGET = 10**12


@dataclass
class Case:
    """One thing under test: a call per worker, and what it can add to the report."""

    calls: Sequence[Call]
    after: Callable[[list[int]], dict[str, Any]] = lambda due: {}  # given each yes's due time


# --- the clock ---------------------------------------------------------------------------


def drive(calls: Sequence[Call], n: int, rate: int) -> tuple[array[int], ...]:
    """Make n payments, one thread per call, due `rate` a second (0: as fast as possible).
    Returns due, start and end in nanoseconds, and whether each was approved."""
    due, start, end, ok = (array("q", bytes(8 * n)) for _ in range(4))
    pause = select.poll()
    t0, turn = ns() + 5_000_000, iter(range(n))

    def work(call: Call) -> None:
        for i in turn:
            at = t0 + i * 1_000_000_000 // rate if rate else ns()
            while (wait := at - ns()) > 0:
                # A sleep wakes up to 0.1 ms late, so the last 2 ms are spent polling. Each
                # poll lets go of the interpreter, so other threads can run.
                if wait > 2_000_000:
                    time.sleep(wait / 1e9 - 0.001)
                else:
                    pause.poll(0)
            due[i], start[i] = at, ns()
            ok[i] = call(i)
            end[i] = ns()

    threads = [threading.Thread(target=work, args=(c,)) for c in calls[1:]]
    for t in threads:
        t.start()
    work(calls[0])
    for t in threads:
        t.join()
    return due, start, end, ok


def spread(begin: Sequence[int], end: Sequence[int]) -> dict[str, float]:
    """Percentiles in microseconds, by nearest rank."""
    took = sorted(e - b for b, e in zip(begin, end, strict=True))
    ranks = {"p50": 0.5, "p99": 0.99, "p99.9": 0.999, "max": 1.0}
    return {k: took[max(0, -int(-len(took) * q // 1) - 1)] / 1000 for k, q in ranks.items()}


# --- what is measured --------------------------------------------------------------------


class Records:
    """A payer's own vendor list with one seller on it."""

    def terms(self, _: Intent) -> tuple[Term, ...]:
        return (Term("payee", "is", "api.example", "record", "vendors"),
                Term("account", "is", "0xabc", "record", "vendors"))  # fmt: skip


def mandate(total: int = BUDGET) -> Mandate:
    now = time.time_ns() // 1_000_000
    return Mandate("m1", "acme", "buyer", "USD", 100, total, now - DAY, now + DAY)


def intent(i: int) -> Intent:
    return Intent(f"pi_{i:09d}", "buyer", "m1", 1, "USD", "api.example", "0xabc", "stablecoin")


@contextmanager
def lease(where: Path, rate: int) -> Iterator[Case]:
    """`LocalSpender` with refills and signing running in its own thread. A lease holds about
    two seconds of payments, and each batch is forced to disk."""
    holder, issuer = Signer(), Signer()
    authority = LeaseAuthority(MemoryStore(), issuer, facts=[Records()])
    terms = dict(holder_key=holder.public, payees={"api.example": "0xabc"}, scale=4)
    first = authority.grant(
        mandate(), limit_minor=max(1, 2 * (rate or 200_000) // 10_000), per_payment=1, **terms
    )
    file, landed = FileSink(where / "lease.log"), []

    def sink(batch: Batch) -> None:
        file(batch)
        landed.append((len(batch.records), ns()))

    spender = LocalSpender(
        first,
        holder,
        authority_key=issuer.public,
        source=authority,
        log=Batcher(holder, "load", sink),
    )

    def call(i: int) -> bool:
        return type(spender.spend("api.example", 1, f"pi_{i:09d}")) is Ticket

    def after(due: list[int]) -> dict[str, Any]:
        spender.close()
        done = [t for size, t in landed for _ in range(size)]
        return {"until_durable_us": spread(due, done), "batches": len(landed),
                "records_on_disk": len(done)}  # fmt: skip

    spender.start()
    yield Case([call], after)
    file.close()


@contextmanager
def authorize(where: Path, rate: int) -> Iterator[Case]:
    """The full decision in this process: records, rules, reservation in memory, signature."""
    pay = Scrumple(mandate(), facts=[Records()])
    yield Case([lambda i: pay.authorize(intent(i)).decision.approved])


@contextmanager
def sqlite(where: Path, rate: int) -> Iterator[Case]:
    """One row per payment and one running total, in SQLite, synced on every commit."""
    db = sqlite3.connect(where / "pay.db", isolation_level=None)
    db.executescript(
        "PRAGMA journal_mode=WAL; PRAGMA synchronous=FULL;"
        "CREATE TABLE budget (id INTEGER PRIMARY KEY, used INTEGER, total INTEGER);"
        "CREATE TABLE paid (id TEXT PRIMARY KEY) WITHOUT ROWID;"
        "INSERT INTO budget VALUES (0, 0, 1000000000000);"
    )

    def call(i: int) -> bool:
        db.execute("BEGIN IMMEDIATE")
        room = db.execute("UPDATE budget SET used = used + 1 WHERE id = 0 AND used < total")
        db.execute("INSERT INTO paid VALUES (?)", (f"pi_{i:09d}",))
        db.execute("COMMIT" if room.rowcount else "ROLLBACK")
        return room.rowcount == 1

    yield Case([call])
    db.close()


@contextmanager
def _postgres(budgets: int, workers: int = 8) -> Iterator[Case]:
    import psycopg

    with cluster() as url:
        links = [psycopg.connect(url, autocommit=True) for _ in range(workers)]
        links[0].execute("CREATE TABLE budget (id int PRIMARY KEY, used bigint, total bigint)")
        links[0].execute("CREATE TABLE paid (id text PRIMARY KEY)")
        links[0].execute(
            "INSERT INTO budget SELECT n, 0, %s FROM generate_series(0, %s) n",
            (BUDGET, budgets - 1),
        )

        def caller(link: psycopg.Connection[Any]) -> Call:
            def call(i: int) -> bool:
                return link.execute(
                    "WITH room AS (UPDATE budget SET used = used + 1"
                    " WHERE id = %s AND used < total RETURNING id)"
                    " INSERT INTO paid SELECT %s FROM room",
                    (i * 7919 % budgets, f"pi_{i:09d}"),
                ).rowcount == 1  # fmt: skip

            return call

        sync = links[0].execute("SHOW fsync").fetchone(), links[0].execute(
            "SHOW synchronous_commit").fetchone()  # fmt: skip
        assert sync == (("on",), ("on",)), "this baseline is only fair with syncing on"
        yield Case([caller(x) for x in links])
        for x in links:
            x.close()


def postgres_one(where: Path, rate: int) -> Any:
    """One row per payment in PostgreSQL over a local socket; every payment hits one budget."""
    return _postgres(1)


def postgres_many(where: Path, rate: int) -> Any:
    """The same with payments spread over 1,000 budgets."""
    return _postgres(1000)


@contextmanager
def cluster() -> Iterator[str]:
    """A private PostgreSQL with its normal, durable settings. It will not run as root."""
    tools = sorted(Path("/usr/lib/postgresql").glob("*/bin"))[-1]
    root = Path(tempfile.mkdtemp(prefix="lease-pg-"))
    who = []
    if os.geteuid() == 0:
        shutil.chown(root, "postgres")
        who = ["runuser", "-u", "postgres", "--"]

    def run(tool: str, *args: str) -> None:
        cmd = [*who, str(tools / tool), "-D", str(root / "data"), *args]
        subprocess.run(cmd, check=True, stdout=subprocess.DEVNULL, cwd="/")  # noqa: S603

    try:
        run("initdb", "-U", "load", "-A", "trust")
        run("pg_ctl", "start", "-w", "-l", str(root / "log"), "-o", f"-k {root} -h ''")
        try:
            yield f"host={root} user=load dbname=postgres"
        finally:
            run("pg_ctl", "stop", "-m", "fast")
    finally:
        shutil.rmtree(root, ignore_errors=True)


def serve(ready: Connection) -> None:
    """A minimal HTTP service, in its own process, that runs the full decision."""
    pay = Scrumple(mandate(), facts=[Records()])

    class Handler(BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.1"
        disable_nagle_algorithm = True
        wbufsize = -1

        def do_POST(self) -> None:
            body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
            r = pay.authorize(Intent(**body))
            data = json.dumps({"ok": r.decision.approved, "receipt": r.receipt.to_dict()}).encode()
            self.send_response(200)
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)

        def log_message(self, *_: Any) -> None:
            pass

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    ready.send(server.server_port)
    server.serve_forever()


@contextmanager
def http_check(where: Path, rate: int, workers: int = 4) -> Iterator[Case]:
    """One HTTP request per payment to another process on this machine. A real service adds
    the network, TLS, sign-in and a database."""
    here, there = multiprocessing.Pipe()
    server = multiprocessing.get_context("spawn").Process(target=serve, args=(there,), daemon=True)
    server.start()
    port = here.recv()

    def caller() -> Call:
        link = http.client.HTTPConnection("127.0.0.1", port)
        link.connect()
        link.sock.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)

        def call(i: int) -> bool:
            link.request("POST", "/", json.dumps(plain(intent(i))))
            return bool(json.loads(link.getresponse().read())["ok"])

        return call

    try:
        yield Case([caller() for _ in range(workers)])
    finally:
        server.terminate()
        server.join()


class Stale:
    """The common shortcut: check a local copy of the total, and share it now and then."""

    def __init__(self, total: int) -> None:
        self.total, self.known, self.mine = total, 0, 0
        self.seen: set[str] = set()
        self.lock = threading.Lock()

    def spend(self, id: str) -> bool:
        with self.lock:
            if id in self.seen:
                return True
            if self.known + self.mine >= self.total:
                return False
            self.seen.add(id)
            self.mine += 1
            return True


@contextmanager
def stale(where: Path, rate: int) -> Iterator[Case]:
    """A lock, an id set and a counter in memory. Nothing is recorded, signed or shared."""
    s = Stale(BUDGET)
    yield Case([lambda i: s.spend(f"pi_{i:09d}")])


def overspend(holders: int, share_ms: int, rate: int, total: int) -> int:
    """How far past `total` holders go when they share totals every `share_ms`. Simulated
    time: payments arrive evenly at `rate` a second and take turns between the holders. Each
    exchange is instant and never fails, which is kinder than a real one."""
    copies = [Stale(total) for _ in range(holders)]
    spent, every, i = 0, rate * share_ms // 1000, 0
    while any(c.known + c.mine < c.total for c in copies):
        if i % every == 0:
            for c in copies:
                c.known, c.mine = spent, 0
        spent += copies[i % holders].spend(str(i))
        i += 1
    return spent - total


def overspends(holders: int = 4, rate: int = 20_000, total: int = 100_000) -> dict[str, Any]:
    """Overspend depends on how close to an exchange the budget runs out, so try ten totals
    spread over one interval."""
    rows = {}
    for ms in (10, 100, 1_000):
        step = rate * ms // 10_000
        past = [overspend(holders, ms, rate, total + k * step) for k in range(10)]
        rows[str(ms)] = {"mean": sum(past) / 10, "worst": max(past)}
    return {"what": " ".join((overspend.__doc__ or "").split()), "holders": holders, "rate": rate,
            "total": total, "payments_past_total_by_share_ms": rows}  # fmt: skip


CASES: dict[str, tuple[Callable[[Path, int], Any], int, int]] = {
    "lease_20000": (lease, 20_000, 1_000_000),
    "stale_20000": (stale, 20_000, 1_000_000),
    # a rate that every way of checking can keep up with
    "lease_200": (lease, 200, 20_000),
    "authorize_200": (authorize, 200, 20_000),
    "sqlite_200": (sqlite, 200, 20_000),
    "postgres_one_200": (postgres_one, 200, 20_000),
    "postgres_many_200": (postgres_many, 200, 20_000),
    "http_200": (http_check, 200, 20_000),
    # as fast as it will go: read only the rate, because a caller that waits hides its queue
    "lease_max": (lease, 0, 200_000),
    "authorize_max": (authorize, 0, 10_000),
    "sqlite_max": (sqlite, 0, 20_000),
    "postgres_one_max": (postgres_one, 0, 20_000),
    "postgres_many_max": (postgres_many, 0, 20_000),
    "http_max": (http_check, 0, 4_000),
    "stale_max": (stale, 0, 500_000),
}


def measure(name: str, where: Path, n: int | None = None) -> dict[str, Any]:
    build, rate, usual = CASES[name]
    n = n or usual
    load = os.getloadavg()[0]
    with build(where, rate) as case:
        due, start, end, ok = drive(case.calls, n, rate)
        out: dict[str, Any] = {
            "what": " ".join((build.__doc__ or "").split()), "rate": rate, "n": n,
            "approved": sum(ok), "workers": len(case.calls),
            "per_second": round(n / ((max(end) - min(start)) / 1e9)),
        }  # fmt: skip
        if rate:
            out |= {"from_schedule_us": spread(due, end), "service_us": spread(start, end)}
        extra = case.after([d for d, yes in zip(due, ok, strict=True) if yes])
        out |= extra if rate else {}
    return out | {
        "load_before": round(load, 2),
        "load_after": round(os.getloadavg()[0], 2),
        "nice": os.nice(0),
        "at": int(time.time()),
    }


def machine() -> dict[str, Any]:
    cpu = next((x.split(":")[1].strip() for x in Path("/proc/cpuinfo").read_text().splitlines()
                if x.startswith("model name")), platform.machine())  # fmt: skip
    return {"cpu": cpu, "cores": os.cpu_count(), "system": platform.platform(),
            "python": sys.version.split()[0], "sqlite": sqlite3.sqlite_version,
            "cryptography": version("cryptography"), "psycopg": version("psycopg")}  # fmt: skip


def main(argv: Sequence[str] | None = None) -> None:
    p = argparse.ArgumentParser(description=__doc__.splitlines()[0] if __doc__ else "")
    p.add_argument("cases", nargs="*", help=f"from: overspend, {', '.join(CASES)}")
    p.add_argument("--out", type=Path, default=RESULTS)
    p.add_argument("--dir", type=Path, help="where the log and database files go")
    p.add_argument("-n", type=int, help="payments per case, for a quick look")
    a = p.parse_args(argv)
    got = json.loads(a.out.read_text()) if a.out.exists() else {"cases": {}}
    got |= {"command": "python -m scruple.leases.load", "machine": machine(),
            "seed": "none: arrivals are evenly spaced and every payment is alike"}  # fmt: skip
    for name in a.cases or ["overspend", *CASES]:
        if name == "overspend":
            got["overspend"] = overspends()
            print(name, json.dumps(got[name]))
        else:
            with tempfile.TemporaryDirectory(dir=a.dir) as where:
                run = measure(name, Path(where), a.n)
            got["cases"].setdefault(name, []).append(run)
            print(name, json.dumps({k: v for k, v in run.items() if k != "what"}), flush=True)
        a.out.parent.mkdir(parents=True, exist_ok=True)
        a.out.write_text(json.dumps(got, indent=1) + "\n")


if __name__ == "__main__":
    main()
