"""The service as a customer runs it: two uvicorn workers on PostgreSQL, over real HTTP."""

from __future__ import annotations

import http.client
import os
import signal
import threading
from collections import Counter
from collections.abc import Iterator
from contextlib import contextmanager, suppress
from pathlib import Path
from typing import Any
from uuid import uuid4

import psycopg
import pytest
from psycopg import sql

from scruple.auth.keys import ApiKeyService, ScryptParams
from scruple.auth.rbac import key_permissions
from scruple.pay import plain
from scruple.storage.postgres import PostgresStorage

from .load_http import call, serving
from .load_store import AMOUNT, check_books, open_net, payment, set_up

pytestmark = [pytest.mark.postgres, pytest.mark.slow]
CALLERS = 8


@contextmanager
def company(url: str, budget: int) -> Iterator[tuple[str, str]]:
    """A database of its own with one tenant, and the key of its agent."""
    name = f"net_e2e_{uuid4().hex[:8]}"
    with psycopg.connect(url, autocommit=True) as c:
        c.execute(sql.SQL("CREATE DATABASE {}").format(sql.Identifier(name)))
    dsn = url.rpartition("/")[0] + f"/{name}"
    try:
        keys = ApiKeyService(
            PostgresStorage(dsn), params=ScryptParams(), permissions_for=key_permissions
        )
        key = keys.create("buyer", [], "e2e", tenant="t0", roles=["agent"])[1]
        net = open_net(dsn)
        set_up(net, "t0", budget, period_ms=None)
        net.db.close()
        yield dsn, key.get_secret_value()
    finally:
        with psycopg.connect(url, autocommit=True) as c:
            c.execute(sql.SQL("DROP DATABASE {} WITH (FORCE)").format(sql.Identifier(name)))


def ask(c: http.client.HTTPConnection, key: str, id: str) -> dict[str, Any]:
    status, said = call(c, "POST", "/v1/authorizations", key, {"intent": plain(payment(id))})
    assert status == 200, said
    return dict(said)


def storm(port: int, key: str, ids: list[list[str]]) -> list[dict[str, Any]]:
    """One thread and one connection for each list. Stops quietly when the server dies."""
    said: list[dict[str, Any]] = []
    start = threading.Barrier(len(ids))

    def run(mine: list[str]) -> None:
        c = http.client.HTTPConnection("127.0.0.1", port, timeout=30)
        start.wait()
        try:
            for id in mine:
                said.append(ask(c, key, id))
        except (OSError, http.client.HTTPException):
            return

    pool = [threading.Thread(target=run, args=(mine,)) for mine in ids]
    for t in pool:
        t.start()
    for t in pool:
        t.join()
    return said


def test_callers_racing_across_workers_keep_the_budget_and_send_once(postgres_url: str) -> None:
    with company(postgres_url, 10 * AMOUNT) as (dsn, key), serving(dsn, 2) as port:
        same = storm(port, key, [["one"]] * CALLERS)
        assert {a["status"] for a in same} == {"approved"}
        assert sum(a["fresh"] for a in same) == 1
        said = storm(port, key, [[f"p{n}-{k}" for k in range(4)] for n in range(CALLERS)])
        assert Counter(a["status"] for a in said) == {"approved": 9, "stopped": 23}
        check_books(dsn, "t0", 10 * AMOUNT)


def test_workers_killed_under_load_never_tell_the_agent_to_pay_twice(postgres_url: str) -> None:
    with company(postgres_url, 10**9) as (dsn, key):
        ids = [[f"p{n}-{k}" for k in range(400)] for n in range(CALLERS)]
        before: list[dict[str, Any]] = []
        with serving(dsn, 2) as port:
            caller = threading.Thread(target=lambda: before.extend(storm(port, key, ids)))
            caller.start()
            seen = 0
            while seen < 40:  # wait for work in the database, not for time
                assert caller.is_alive()
                with psycopg.connect(dsn) as c:
                    row = c.execute("SELECT COUNT(*) FROM net_receipts").fetchone()
                seen = row[0] if row else 0
            os.killpg(server_on(port), signal.SIGKILL)
            caller.join()
        assert 0 < len(before) < CALLERS * 400
        done = {a["id"] for a in before}
        with serving(dsn, 2) as port:
            again = storm(port, key, [[i for i in mine if i in done] for mine in ids])
        assert len(again) == len(done)
        assert all(a["status"] == "approved" and not a["fresh"] for a in again)
        check_books(dsn, "t0", 10**9)


def server_on(port: int) -> int:
    """The process that was told to serve this port. It leads the group of its workers."""
    for p in Path("/proc").glob("[0-9]*/cmdline"):
        with suppress(OSError):
            said = p.read_bytes().split(b"\0")
            if b"uvicorn" in said and str(port).encode() in said:
                return int(p.parent.name)
    raise AssertionError(f"nothing serves {port}")
