"""Leases end to end: an authority on a real database, holders in processes that are really
killed, and a rail that keeps its own tally. Nothing here reaches inside the classes."""

from __future__ import annotations

import json
import multiprocessing
import os
import signal
import sqlite3
from contextlib import closing
from dataclasses import replace
from multiprocessing.connection import Connection
from pathlib import Path

import pytest

from scruple.pay import (
    Intent,
    Mandate,
    MemoryStore,
    PayError,
    Scrumple,
    Signer,
    SqliteStore,
    Term,
    decide,
    verify_chain,
)
from scruple.pay.lease import Lease, LeaseAuthority, LocalSpender, Ticket
from scruple.pay.lease_plan import path_for
from scruple.pay.log import Batch, Batcher, FileSink, check_proof, read_batches
from scruple.world import World, WorldRail

NOW = 1_800_000_000_000
TTL = 60_000
BUDGET = 1_000
LEASE = 300
OVER = NOW + TTL + 2_000 + 30_000  # the first moment a lost lease may be reclaimed


class Records:
    def terms(self, _: Intent) -> tuple[Term, ...]:
        return (Term("payee", "is", "api.example", "record"),
                Term("account", "is", "0xabc", "record"))  # fmt: skip


def rail(path: Path) -> sqlite3.Connection:
    """A rail that several processes charge, with the ticket id as its idempotency key."""
    db = sqlite3.connect(path, isolation_level=None)
    db.execute("CREATE TABLE IF NOT EXISTS charges (id TEXT PRIMARY KEY, lease TEXT, amount INT)")
    return db


def charge(db: sqlite3.Connection, t: Ticket) -> None:
    db.execute("INSERT OR IGNORE INTO charges VALUES (?,?,?)", (t.id, t.lease, t.amount))


def charged(db: sqlite3.Connection, lease: str = "%") -> int:
    row = db.execute("SELECT coalesce(sum(amount),0) FROM charges WHERE lease LIKE ?", (lease,))
    return int(row.fetchone()[0])


def hold(pipe: Connection, folder: Path, authority_key: str, name: str) -> None:
    """One holder's whole life. Told to, it goes on spending until it is killed."""
    signer = Signer()
    pipe.send(signer.public)
    lease: Lease = pipe.recv()
    log = Batcher(signer, name, sink=FileSink(folder / f"{name}.log"))
    holder = LocalSpender(lease, signer, authority_key=authority_key, log=log, now=lambda: NOW)
    with closing(rail(folder / "rail.db")) as db:
        for i in range(pipe.recv()):
            t = holder.spend("api.example", 7, f"{name}-{i}")
            if isinstance(t, Ticket):
                charge(db, t)
    pipe.send(holder.left)
    pipe.recv()  # the one that is to be killed never gets past this line
    pipe.send(holder.close())


@pytest.fixture
def setup(tmp_path: Path) -> tuple[LeaseAuthority, Mandate, list[int], Path]:
    time = [NOW]
    store = SqliteStore(tmp_path / "pay.db", "acme")
    mandate = Mandate("m", "acme", "buyer", "USD", 500, BUDGET, NOW - 1, NOW + 10**9)
    return (
        LeaseAuthority(store, Signer(), facts=[Records()], now=lambda: time[0]),
        mandate, time, tmp_path,
    )  # fmt: skip


def test_killed_holders_never_take_the_mandate_past_its_budget(
    setup: tuple[LeaseAuthority, Mandate, list[int], Path],
) -> None:
    authority, mandate, time, folder = setup
    spawn = multiprocessing.get_context("spawn")
    holders = []
    for name in ("a", "b", "c"):
        mine, theirs = spawn.Pipe()
        p = spawn.Process(target=hold, args=(theirs, folder, authority.signer.public, name))
        p.start()
        lease = authority.grant(
            mandate, holder_key=mine.recv(), payees={"api.example": "0xabc"},
            limit_minor=LEASE, per_payment=LEASE, ttl_ms=TTL,
        )  # fmt: skip
        mine.send(lease)
        holders.append((p, mine, lease))

    # 900 of 1,000 is leased, so an ordinary payment of 101 no longer fits
    assert room(authority, mandate, 100) and not room(authority, mandate, 101)
    for (_, pipe, _), asked in zip(holders, (10, 100, 20), strict=True):
        pipe.send(asked)
    assert [pipe.recv() for _, pipe, _ in holders] == [300 - 70, 300 - 294, 300 - 140]

    # b is killed, with no chance to say anything. a and c close
    (a, pipe_a, lease_a), (b, _, lease_b), (c, pipe_c, lease_c) = holders
    assert b.pid is not None
    os.kill(b.pid, signal.SIGKILL)
    b.join()
    freed = 0
    for pipe in (pipe_a, pipe_c):
        pipe.send("close")
        (said,) = pipe.recv()
        freed += authority.close(said)
    a.join()
    c.join()
    assert freed == 230 + 160

    # the authority restarts too: a new object on the same file, with the same key
    again = LeaseAuthority(
        SqliteStore(folder / "pay.db", "acme"), authority.signer, now=lambda: time[0]
    )
    time[0] = OVER - 1
    with pytest.raises(PayError) as e:
        again.reclaim(lease_b)
    assert e.value.code == "too_early"
    time[0] = OVER
    with closing(rail(folder / "rail.db")) as db:
        assert again.reclaim(lease_b, charged(db, lease_b.id)) == 300 - 294
        spends = [again.store.get(x.id) for x in (lease_a, lease_b, lease_c)]
        assert sum(s.amount_minor for s in spends if s) == charged(db) == 70 + 294 + 140
    # what a and c said is in their signed logs; b died before it signed anything
    for (_, _, lease), name, used in zip(holders, "abc", (70, 0, 140), strict=True):
        batches = read_batches(folder / f"{name}.log")
        records = [json.loads(r) for b in batches for r in b.records]
        assert sum(r["amount"] for r in records) == used
        assert verify_chain([b.head for b in batches], lease.holder_key) is None
    assert room(authority, mandate, 496) and not room(authority, mandate, 497)


def room(authority: LeaseAuthority, mandate: Mandate, amount: int) -> bool:
    """Whether an ordinary payment of this size would be approved now."""
    x = Scrumple(mandate, facts=[Records()], store=authority.store, now=lambda: NOW)
    i = Intent("x", "buyer", "m", amount, "USD", "api.example", "0xabc", "stablecoin")
    return decide(i, x.terms(i, NOW), policy=x.policy, now=NOW).approved


def test_a_lost_reply_from_the_simulated_rail_is_one_charge_and_the_books_agree() -> None:
    world, signer = World(seed=7), Signer()
    now = world.scenario["start"]
    mandate = Mandate("m", "acme", "buyer", "USD", 500, BUDGET, now - 1, now + 10**9)
    seller = "payee_0003"

    class Sellers:
        def terms(self, _: Intent) -> tuple[Term, ...]:
            return (Term("payee", "is", seller, "record"),)

    authority = LeaseAuthority(MemoryStore(), Signer(), facts=[Sellers()], now=lambda: now)
    lease = authority.grant(
        mandate, holder_key=signer.public, payees={seller: ""}, limit_minor=LEASE,
        per_payment=100, rail="card",
    )  # fmt: skip
    batches: list[Batch] = []
    log = Batcher(signer, "pod-1", sink=batches.append)
    holder = LocalSpender(lease, signer, authority_key=authority.signer.public, source=authority,
                          log=log, now=lambda: now)  # fmt: skip
    pay, tickets = WorldRail(world), []
    world.control.fault({"on": "payments.create", "nth": 2, "do": "timeout_after"})
    for n in range(3):
        i = Intent(f"call-{n}", "buyer", "m", 70 + n, "USD", seller, rail="card")
        assert path_for(i, lease).path == "lease"
        t = holder.spend_intent(i)
        assert isinstance(t, Ticket) and t.fresh
        try:
            pay.pay(i)
        except Exception:  # no answer: the repeat is known here, and the rail is asked
            again = holder.spend_intent(i)
            assert isinstance(again, Ticket) and not again.fresh
            outcome = pay.status(i.id)
            assert outcome is not None and outcome.amount_minor == t.amount
        tickets.append(t)

    (said,) = holder.close()
    spend = authority.store.get(lease.id)
    taken = [p["amount_minor"] for p in world.control.inspect("payments") if p["payee"] == seller]
    assert spend is not None and spend.amount_minor == said.used == sum(taken) == 70 + 71 + 72
    (batch,) = batches
    for t in tickets:
        assert check_proof(batch.proof(t.position), signer.public)
    assert verify_chain([batch.head], signer.public) is None


@pytest.mark.xfail(
    strict=True, reason="a mandate lowered below what is used is refused, and then forgotten"
)
def test_a_lowered_budget_reaches_the_holders_that_are_already_spending() -> None:
    signer = Signer()
    mandate = Mandate("m", "acme", "buyer", "USD", 100, 1_000, NOW - 1, NOW + 10**9)
    authority = LeaseAuthority(MemoryStore(), Signer(), facts=[Records()], now=lambda: NOW)
    first = authority.grant(
        mandate, holder_key=signer.public, payees={"api.example": "0xabc"}, limit_minor=200,
        per_payment=100,
    )  # fmt: skip
    holder = LocalSpender(first, signer, authority_key=authority.signer.public, source=authority,
                          now=lambda: NOW)  # fmt: skip

    def paid(name: str) -> int:
        n = 0
        for i in range(20):
            holder.tick()
            n += isinstance(holder.spend("api.example", 100, f"{name}-{i}"), Ticket)
        return n * 100

    with pytest.raises(PayError):  # 200 is out on a lease, so there is no room for 200 more
        authority.grant(
            replace(mandate, version=2, total_minor=300), holder_key=Signer().public,
            payees={"api.example": "0xabc"}, limit_minor=200, per_payment=100,
        )  # fmt: skip
    assert paid("after") <= 300
