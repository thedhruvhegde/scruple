"""How fast `Net.authorize` is on PostgreSQL with several worker processes, and whether the
books still balance afterwards. Everything is made up and stays on this machine.

    python -m tests.net.load_store --tenants 1 --history 100000

Each worker process has its own `SqlDb` and four threads that ask for payments as fast as they
can, one after another. The server writes every commit to disk before it answers (fsync on)."""

from __future__ import annotations

import argparse
import json
import os
import random
import subprocess
import sys
import threading
import time
from collections.abc import Iterator, Sequence
from contextlib import contextmanager
from typing import Any

import psycopg

from scruple.net.keys import Keyring
from scruple.net.model import Caller
from scruple.net.service import Net
from scruple.net.store import SqlDb
from scruple.pay import Intent, Mandate, PayError, verify_chain
from scruple.pay.client import clock
from scruple.storage.postgres import PostgresStorage
from tests import pgcluster

SEED = bytes(range(32))
DAY = 86_400_000
AMOUNT = 1_000


@contextmanager
def server() -> Iterator[str]:
    """A PostgreSQL cluster of our own. The test cluster skips fsync; this one does not."""
    os.environ.pop(pgcluster.ENV_URL, None)
    c = pgcluster.start()
    if c is None or c._pg_ctl is None or c._dir is None:
        raise SystemExit("PostgreSQL is not installed here")
    try:
        port = c.url.rsplit(":", 1)[1].split("/")[0]
        opts = f"-p {port} -k {c._dir} -c listen_addresses=127.0.0.1 -c fsync=on"
        subprocess.run(
            [*c._pg_ctl, "restart", "-D", str(c._dir / "data"), "-w", "-m", "fast",
             "-l", str(c._dir / "log"), "-o", opts], capture_output=True, check=True)  # fmt: skip
        yield c.url
    finally:
        c.stop()


def open_net(dsn: str) -> Net:
    db = SqlDb.of(PostgresStorage(dsn, create_schema=False))
    return Net(db, Keyring(db, [SEED], clock()))


def set_up(net: Net, tenant: str, total: int = 10**14, period_ms: int | None = 30 * DAY) -> None:
    now, owner = clock(), Caller(tenant, "owner")
    net.put_mandate(owner, Mandate(
        "m1", tenant, "buyer", "USD", 50_000, total, now - DAY, now + 90 * DAY,
        period_ms=period_ms))  # fmt: skip
    net.put_record(owner, "payee", "s1", {"name": "Oak Furniture"})


def fill(dsn: str, tenant: str, n: int) -> None:
    """`n` settled payments over the last 29 days, written straight to the tables."""
    now = clock()
    spends = (
        "INSERT INTO net_spends SELECT %(t)s, 'old-'||g, md5(g::text), 'm1', 's1', 'OLD-'||g, "
        "'old'||g, 'USD', NULL, NULL, 1000, 1000, 0, %(now)s - (g * %(step)s)::bigint, 'spent' "
        "FROM generate_series(1, %(n)s) g"
    )
    totals = (
        "INSERT INTO net_totals SELECT tenant_id, mandate, h, SUM(amount_minor), COUNT(*) "
        "FROM net_spends, LATERAL (VALUES (-1), (at / 3600000)) v(h) "
        "WHERE tenant_id = %(t)s GROUP BY 1, 2, 3"
    )
    docs = (
        "INSERT INTO net_docs SELECT %(t)s, 'authorization', 'old-'||g, 1, g + 1000, "
        "'{}', %(now)s, 'buyer', 'approved', '', 1 FROM generate_series(1, %(n)s) g"
    )
    with psycopg.connect(dsn) as c:
        args = {"t": tenant, "now": now, "n": n, "step": 29 * DAY / max(n, 1)}
        for sql in (spends, totals, docs):
            c.execute(sql, args)
        c.execute("UPDATE net_tenants SET seq = seq + %(n)s + 1000 WHERE tenant_id = %(t)s", args)
    with psycopg.connect(dsn, autocommit=True) as c:
        c.execute("VACUUM ANALYZE")


def payment(id: str) -> Intent:
    return Intent(id, "buyer", "m1", AMOUNT, "USD", "s1", reference=f"INV-{id}")


def work(dsn: str, name: str, tenants: Sequence[str], seconds: float, threads: int) -> None:
    """One worker process. Prints a line of JSON for every answer."""
    net, end = open_net(dsn), time.monotonic() + seconds

    def run(n: int) -> None:
        pick, k = random.Random(f"{name}{n}"), 0
        while time.monotonic() < end:
            tenant, id = pick.choice(tenants), f"{name}-{n}-{k}"
            k += 1
            start = time.perf_counter()
            try:
                said = net.authorize(Caller(tenant, "buyer"), payment(id))["status"]
            except PayError as e:
                said = e.code
            ms = (time.perf_counter() - start) * 1000
            print(json.dumps([tenant, id, said, round(ms, 3)]) + "\n", end="", flush=True)

    pool = [threading.Thread(target=run, args=(n,)) for n in range(threads)]
    for t in pool:
        t.start()
    for t in pool:
        t.join()
    net.db.close()


def start_worker(dsn: str, name: str, tenants: Sequence[str], seconds: float = 5,
                 threads: int = 4) -> subprocess.Popen[str]:  # fmt: skip
    job = json.dumps([dsn, name, list(tenants), seconds, threads])
    return subprocess.Popen(
        [sys.executable, "-m", "tests.net.load_store", "--work", job],
        stdout=subprocess.PIPE, text=True)  # fmt: skip


def percentiles(ms: Sequence[float]) -> dict[str, float]:
    s = sorted(ms)
    return {f"p{p}_ms": round(s[min(len(s) - 1, len(s) * p // 100)], 1) for p in (50, 95, 99)}


def check_books(dsn: str, tenant: str, budget: int = 10**14) -> int:
    """Raise unless the receipts are one chain, the running totals equal the payments they
    stand for, and every approved payment holds money. Returns the number of receipts."""
    net = open_net(dsn)
    with net.db.begin(tenant, write=False) as tx:
        chain = tx.receipts()
    assert verify_chain(chain, net.keys.signer.public) is None
    net.db.close()
    with psycopg.connect(dsn) as c:
        totals = c.execute(
            "SELECT minor, payments FROM net_totals WHERE tenant_id = %s AND hour = -1", [tenant]
        ).fetchone()
        hours = c.execute(
            "SELECT SUM(minor), SUM(payments) FROM net_totals WHERE tenant_id = %s AND hour >= 0",
            [tenant],
        ).fetchone()
        spends = c.execute(
            "SELECT SUM(amount_minor - refunded_minor), COUNT(*) FROM net_spends "
            "WHERE tenant_id = %s AND state <> 'released'",
            [tenant],
        ).fetchone()
        approved = c.execute(
            "SELECT COUNT(*) FROM net_docs WHERE tenant_id = %s AND kind = 'authorization' "
            "AND latest = 1 AND state = 'approved'",
            [tenant],
        ).fetchone()
    assert totals and spends and approved and totals == hours == spends, (totals, hours, spends)
    assert approved[0] == spends[1] and spends[0] <= budget
    return len(chain)


def measure(dsn: str, tenants: int, history: int, workers: int, seconds: float) -> dict[str, Any]:
    names = [f"t{n}" for n in range(tenants)]
    net = open_net(dsn)
    for t in names:
        set_up(net, t)
    net.db.close()
    if history:
        fill(dsn, names[0], history)
    procs = [start_worker(dsn, f"w{n}", names, seconds) for n in range(workers)]
    answers = [json.loads(x) for p in procs for x in p.communicate()[0].splitlines()]
    assert all(p.returncode == 0 for p in procs) and {a[2] for a in answers} == {"approved"}
    assert sum(check_books(dsn, t) for t in names) == len(answers)
    return {"tenants": tenants, "earlier_payments": history, "workers": workers,
            "threads_per_worker": 4, "answers": len(answers),
            "per_second": round(len(answers) / seconds), **percentiles([a[3] for a in answers]),
            "load_average": round(os.getloadavg()[0], 1)}  # fmt: skip


def main() -> None:
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--tenants", type=int, default=1)
    p.add_argument("--history", type=int, default=0, help="earlier payments of the first tenant")
    p.add_argument("--workers", type=int, default=2)
    p.add_argument("--seconds", type=float, default=5)
    p.add_argument("--work", help=argparse.SUPPRESS)
    a = p.parse_args()
    if a.work:
        work(*json.loads(a.work))
        return
    with server() as dsn:
        PostgresStorage(dsn).close()
        print(json.dumps(measure(dsn, a.tenants, a.history, a.workers, a.seconds)))


if __name__ == "__main__":
    main()
