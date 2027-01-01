"""How fast the whole service is over HTTP: two uvicorn workers, PostgreSQL, real API keys.

    python -m tests.net.load_http --tenants 20

The caller is one process with `--callers` threads, each with its own open connection. The
server, the database and the caller share this machine, so a server of its own does better."""

from __future__ import annotations

import argparse
import http.client
import json
import os
import signal
import socket
import subprocess
import sys
import threading
import time
from base64 import urlsafe_b64encode
from collections import Counter
from collections.abc import Iterator, Sequence
from contextlib import contextmanager
from typing import Any

from scruple.auth.keys import ApiKeyService, ScryptParams
from scruple.auth.rbac import key_permissions
from scruple.pay import plain
from scruple.storage.postgres import PostgresStorage

from .load_store import SEED, check_books, open_net, payment, percentiles, server, set_up


@contextmanager
def serving(dsn: str, workers: int) -> Iterator[int]:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        port = int(s.getsockname()[1])
    env = os.environ | {
        "SCRUPLE_DATABASE_URL": dsn,
        "SCRUPLE_RATE_LIMIT_PER_MINUTE": "1000000",
        "SCRUPLE_RATE_LIMIT_BURST": "1000000",
        # a key a worker has not seen yet counts against this until it has been checked
        "SCRUPLE_RATE_LIMIT_AUTH_FAILURES_PER_MINUTE": "1000000",
        "SCRUPLE_RATE_LIMIT_AUTH_FAILURES_BURST": "1000000",
        "SCRUMPLE_RECEIPT_KEYS": "load:" + urlsafe_b64encode(SEED).decode(),
    }
    command = [sys.executable, "-m", "uvicorn", "scruple.net.app:from_env", "--factory",
               "--port", str(port), "--workers", str(workers), "--no-access-log",
               "--log-level", "warning"]  # fmt: skip
    p = subprocess.Popen(command, env=env, start_new_session=True)
    try:
        for _ in range(600):
            try:
                if call(http.client.HTTPConnection("127.0.0.1", port), "GET", "/health")[0] == 200:
                    break
            except OSError:
                time.sleep(0.1)
        yield port
    finally:
        os.killpg(p.pid, signal.SIGTERM)
        p.wait(20)


def call(c: http.client.HTTPConnection, method: str, path: str, token: str = "",
         body: object = None) -> tuple[int, Any]:  # fmt: skip
    c.request(method, path, None if body is None else json.dumps(body),
              {"X-API-Key": token, "Content-Type": "application/json"})  # fmt: skip
    r = c.getresponse()
    return r.status, json.loads(r.read())


def drive(port: int, name: str, tokens: Sequence[str], callers: int, seconds: float
          ) -> tuple[Counter[str], list[float]]:  # fmt: skip
    """Ask for as many payments as the service answers. Returns the answers and the times."""
    said: Counter[str] = Counter()
    times: list[float] = []
    end = time.monotonic() + seconds

    def run(n: int) -> None:
        c, k = http.client.HTTPConnection("127.0.0.1", port, timeout=30), 0
        while time.monotonic() < end:
            token = tokens[(n + k) % len(tokens)]
            start = time.perf_counter()
            status, got = call(c, "POST", "/v1/authorizations", token,
                               {"intent": plain(payment(f"{name}-{n}-{k}"))})  # fmt: skip
            times.append((time.perf_counter() - start) * 1000)
            said[got.get("status") or f"{status} {got}"] += 1
            k += 1

    pool = [threading.Thread(target=run, args=(n,)) for n in range(callers)]
    for t in pool:
        t.start()
    for t in pool:
        t.join()
    return said, times


def main() -> None:
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--tenants", type=int, default=1)
    p.add_argument("--workers", type=int, default=2)
    p.add_argument("--callers", type=int, default=8)
    p.add_argument("--seconds", type=float, default=5)
    a = p.parse_args()
    with server() as dsn:
        storage, names = PostgresStorage(dsn), [f"t{n}" for n in range(a.tenants)]
        keys = ApiKeyService(storage, params=ScryptParams(), permissions_for=key_permissions)
        tokens = [
            keys.create("buyer", [], "load", tenant=t, roles=["agent"])[1].get_secret_value()
            for t in names
        ]
        net = open_net(dsn)
        for t in names:
            set_up(net, t)
        net.db.close()
        with serving(dsn, a.workers) as port:
            warm, _ = drive(port, "warm", tokens, a.callers, 2)  # the first use of a key is slow
            said, times = drive(port, "load", tokens, a.callers, a.seconds)
        receipts = sum(check_books(dsn, t) for t in names)
        assert set(said | warm) == {"approved"} and receipts == (said + warm).total(), said + warm
        print(json.dumps({
            "tenants": a.tenants, "workers": a.workers, "callers": a.callers,
            "answers": len(times), "per_second": round(len(times) / a.seconds),
            **percentiles(times), "load_average": round(os.getloadavg()[0], 1),
        }))  # fmt: skip


if __name__ == "__main__":
    main()
