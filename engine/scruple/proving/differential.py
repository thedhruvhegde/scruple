"""The same run on two parts of Scrumple that must give the same answers.

    python -m scruple.proving.differential ts 100000       Python and TypeScript
    python -m scruple.proving.differential stores 5000     memory, SQLite and the service's SQL
    python -m scruple.proving.differential postgres 1000   memory and PostgreSQL
    python -m scruple.proving.differential remote 1000     in this process and over HTTP
    python -m scruple.proving.differential remote-well 1000  the same, with a bank that never fails
    python -m scruple.proving.differential rules 20000     one payer, a bad bank, every invariant
    python -m scruple.proving.differential lease 20000     a lease and the full decision
    python -m scruple.proving.differential overlap 5000    payers at once, some of them killed
    python -m scruple.proving.differential overlap-file 500  the same, each with the file open

It prints every kind of failure with the number of its first run. `--start 195 1` makes run 195
again. `postgres` needs `--url postgresql://...`, of a database it may write to."""

from __future__ import annotations

import argparse
import json
import re
import sys
import tempfile
import time
import uuid
from collections import Counter
from collections.abc import Callable, Iterable, Iterator
from contextlib import contextmanager
from dataclasses import dataclass, replace
from itertools import batched, repeat
from pathlib import Path
from random import Random
from threading import Thread
from typing import Any, cast

from scruple.net.model import Caller, RecordKind
from scruple.net.service import Net
from scruple.net.store import SqlDb
from scruple.pay import (
    Mandate,
    MemoryStore,
    Outcome,
    RemoteScrumple,
    Scrumple,
    Signer,
    SqliteStore,
    Store,
    plain,
)
from scruple.pay.client import Result
from scruple.pay.state import Spend
from scruple.storage import SQLiteStorage
from scruple.world.types import HOUR, START, Row

from .bank import Bank
from .invariants import broken
from .languages import disagreements, question
from .leasing import lease_run
from .overlap import overlap
from .trace import BOOK, Client, Make, Seen, Step, Trace, play, trace_from

SIGNER = Signer.from_seed(b"proving")


class PerCall:
    """A `pay.Store` over the service's database: every call is a transaction of its own."""

    def __init__(self, db: SqlDb, tenant: str) -> None:
        self._db, self._tenant = db, tenant

    def __getattr__(self, name: str) -> Any:
        def call(*args: Any, **kwargs: Any) -> Any:
            with self._db.begin(self._tenant) as tx:
                return getattr(tx, name)(*args, **kwargs)

        return call


class Keeps(MemoryStore):
    """A store in which an agent's word never gives budget back, as in the service."""

    def release(self, intent_id: str) -> Spend:
        return self._change(intent_id, lambda s: s)

    def commit(self, intent_id: str, amount_minor: int, at: int | None = None) -> Spend:
        most = max(amount_minor, s.amount_minor if (s := self.get(intent_id)) else 0)
        return super().commit(intent_id, most, at)


def local(store: Callable[[], Store], tenant: str = "birch") -> Make:
    """`store` is called at the start and after every restart."""

    def make(m: Mandate, bank: Bank, now: Callable[[], int]) -> Client:
        return Scrumple(m, bank, [BOOK], store=store(), signer=SIGNER, tenant=tenant, now=now)

    return make


def memory(store: type[MemoryStore] = MemoryStore, tenant: str = "birch") -> Make:
    """What a restart must not change, seen from a store that has no restarts."""
    kept = store()
    return local(lambda: kept, tenant)


@dataclass
class Remote(RemoteScrumple):
    """The agent's own client over HTTP. The approver and the store are reached in this process,
    because the agent's key may use neither."""

    net: Net = None  # type: ignore[assignment]  # every field after a default needs one
    tenant: str = ""

    @property
    def store(self) -> Store:
        return cast(Store, PerCall(cast(SqlDb, self.net.db), self.tenant))

    def approve(self, result: Result, by: str, facts: Iterable[str] | None = None) -> None:
        a = self.net.authorization(Caller(self.tenant, "agent"), result.intent.id)
        hold = a["hold"]["id"] if "hold" in a else "none"
        self.net.approve(Caller(self.tenant, by), hold, facts)

    def refund(self, intent_id: str) -> Outcome:
        raise NotImplementedError("leave refunds out: only the bank's feed can report one")


@contextmanager
def service(folder: Path) -> Iterator[Callable[[], Make]]:
    """A running service. Each call of what this yields signs up a new company on it."""
    import uvicorn

    from scruple.auth.authn import Authenticator
    from scruple.auth.config import key_service
    from scruple.net.app import create_net_app
    from scruple.net.keys import Keyring
    from scruple.settings import Settings

    storage = SQLiteStorage(str(folder / "net.db"))
    api_keys, db = key_service(Settings(), storage), SqlDb.of(storage)
    net = Net(db, Keyring(db, [b"proving".ljust(32, b"\0")], START), now=lambda: START)
    app = create_net_app(net, Authenticator(api_keys))
    server = uvicorn.Server(uvicorn.Config(app, port=0, log_level="warning", access_log=False))
    thread = Thread(target=server.run, daemon=True)
    thread.start()
    while not server.started:
        if not thread.is_alive():
            raise RuntimeError("the service did not start")
        time.sleep(0.01)
    url = f"http://127.0.0.1:{server.servers[0].sockets[0].getsockname()[1]}"

    def company() -> Make:
        tenant = f"t{uuid.uuid4().hex[:12]}"
        owner = Caller(tenant, "owner")
        key = api_keys.create("agent", [], "proving", tenant=tenant, roles=["agent"])[1]
        for kind, rows in (("payee", BOOK.payees), ("order", BOOK.orders)):
            for r in rows:
                body = {k: v for k, v in plain(r).items() if k != "id"}
                net.put_record(owner, cast(RecordKind, kind), r.id, body)

        def make(m: Mandate, bank: Bank, now: Callable[[], int]) -> Client:
            net.now = now
            net.put_mandate(owner, m)
            return Remote(url, key.get_secret_value(), bank, now=now, wait=lambda s: None,
                          net=net, tenant=tenant)  # fmt: skip

        return make

    try:
        yield company
    finally:
        server.should_exit = True
        thread.join()
        db.close()
        storage.close()


# --- one run of each pair: what was wrong, in words ----------------------------------------


def unlike(a: Seen, b: Seen, parts: Iterable[str] = ("answers", "moved", "left_minor", "receipts")
           ) -> list[str]:  # fmt: skip
    """Where two runs of one trace differ, at the first place for each part."""
    out = []
    for part in parts:
        x, y = getattr(a, part), getattr(b, part)
        if x != y and isinstance(x, tuple):
            n = next((n for n, (p, q) in enumerate(zip(x, y, strict=False)) if p != q),
                     min(len(x), len(y)))  # fmt: skip
            out.append(f"{part}[{n}]: {x[n : n + 1]} and {y[n : n + 1]}")
        elif x != y:
            out.append(f"{part}: {x} and {y}")
    return out


def stores(trace: Trace, folder: Path) -> list[str]:
    """Memory, a SQLite file that is opened again after every restart, and the service's SQL."""
    file = folder / f"{uuid.uuid4().hex}.db"
    house = SQLiteStorage(str(folder / "net.db"))
    db = SqlDb.of(house)
    tenant = f"t{uuid.uuid4().hex[:12]}"
    want = play(trace, memory(tenant=tenant))
    try:
        return [f"{name}: {x}" for name, make in (
            ("sqlite", local(lambda: SqliteStore(file, tenant), tenant)),
            ("net", local(lambda: cast(Store, PerCall(db, tenant)), tenant)),
        ) for x in unlike(want, play(trace, make))]  # fmt: skip
    finally:
        db.close()
        house.close()
        for path in folder.glob(f"{file.name}*"):
            path.unlink()


def postgres(trace: Trace, db: SqlDb) -> list[str]:
    tenant = f"t{uuid.uuid4().hex[:12]}"
    make = local(lambda: cast(Store, PerCall(db, tenant)), tenant)
    return unlike(play(trace, memory(tenant=tenant)), play(trace, make))


# Where the service is meant to differ, and how `remote` allows for it. Anything else is a bug.
ALLOWED = {
    "failed, voided or less than approved keeps its budget": "`Keeps`; API.md, After the payment",
    "a person's yes sets the money aside at once": "`fair`; API.md, When a person has to decide",
    "a payment that was made keeps its first verdict": "`same`; API.md, Ask before you pay",
    "a person approves with another key": "`Remote.approve`; API.md, the table of roles",
    "only the bank's feed reports a refund": "`fair`; `RemoteScrumple` has no `refund`",
    "an id belongs to the first details it was asked about": "`fair`; API.md, `intent_reused`",
    "a hold, and a yes to it, last one day": "`fair`; API.md, `hold_expired`",
    "another mandate is `not_found`, not a stop": "`fair`; API.md, `not_found`",
    "a hold keeps the reasons it was opened with": "`same`; `Core._hold`",
    "a payment that was never approved can be voided, which does nothing": "`same`; finding J-D6",
    "an unknown payment is `not_found`, not `unknown_intent`": "`remote`; API.md, `not_found`",
}


def fair(trace: Trace) -> Trace:
    """The trace without what `ALLOWED` names."""
    first: dict[str, Step] = {}
    steps, spent = [], 0
    for s in trace.steps:
        if "mandate" in s.changes:
            continue
        if s.do == "pay":
            s = first.setdefault(s.id, s)
        if s.do == "advance":
            s = replace(s, ms=min(s.ms, 23 * HOUR - spent))
            spent += s.ms
        if s.do != "refund":
            steps.append(s)
        if s.do == "approve" and s.id in first:
            steps.append(first[s.id])
    return replace(trace, steps=tuple(steps))


def well(trace: Trace) -> Trace:
    """The trace without what the findings J-D1, J-D2 and J-D6 need: a bank that fails, a void."""
    return replace(trace, faults={}, steps=tuple(s for s in trace.steps if s.do != "void"))


def same(answer: Row) -> Row:
    """An answer in the words that both sides use."""
    if answer.get("outcome") and not answer["fresh"]:
        return {k: v for k, v in answer.items() if k not in ("verdict", "found")}
    if answer.get("verdict") == "hold":
        return {**answer, "found": "left out"}
    never = ({"refused": "unknown_intent"}, {"refused": "not_found"}, {"settled": "voided"})
    return {"nothing": "was sent"} if answer in never else answer


def remote(trace: Trace, company: Callable[[], Make]) -> list[str]:
    """The receipts are not compared: the service signs one answer once, where a local retry
    decides, and signs, again."""
    here, there = (play(fair(trace), make) for make in (memory(Keeps), company()))
    here, there = (replace(x, answers=tuple(map(same, x.answers))) for x in (here, there))
    return unlike(here, there, ("answers", "moved", "left_minor"))


def rules(trace: Trace) -> list[str]:
    seen = play(trace, memory())
    return list(broken(seen.moved, seen.receipts, SIGNER.public, trace.mandate, seen.left_minor))


def ts(numbers: Iterable[int]) -> Iterator[tuple[int, list[str]]]:
    for some in batched(numbers, 5_000):  # one Node process each
        asked = [question(Random(n).randrange) for n in some]
        found = {json.dumps(q): [f"python {py}, typescript {ts}"[:600]]
                 for q, py, ts in disagreements(asked)}  # fmt: skip
        yield from ((n, found.get(json.dumps(q), [])) for n, q in zip(some, asked, strict=True))


@contextmanager
def runs(pair: str, folder: Path, url: str) -> Iterator[Callable[[int], list[str]]]:
    """A function from a number to what went wrong in that run."""
    if pair.startswith("remote"):
        change = well if pair == "remote-well" else lambda trace: trace
        with service(folder) as company:
            yield lambda n: remote(change(trace_from(Random(n).randrange)), company)
    elif pair == "postgres":
        from scruple.storage.postgres import PostgresStorage

        house = PostgresStorage(url, schema=f"j_{uuid.uuid4().hex[:12]}")
        db = SqlDb.of(house)
        try:
            yield lambda n: postgres(trace_from(Random(n).randrange), db)
        finally:
            db.close()
            house.close()
    else:
        simple: dict[str, Callable[[int], list[str]]] = {
            "stores": lambda n: stores(trace_from(Random(n).randrange), folder),
            "rules": lambda n: rules(trace_from(Random(n).randrange)),
            "lease": lambda n: lease_run(Random(n).randrange)[1],
            "overlap": lambda n: overlap(Random(n).randrange, repeat(MemoryStore()).__next__),
            "overlap-file": lambda n: overlap(
                Random(n).randrange, lambda: SqliteStore(folder / f"{n}.db")
            ),
        }
        yield simple[pair]


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(prog="python -m scruple.proving.differential",
                                description=__doc__,
                                formatter_class=argparse.RawDescriptionHelpFormatter)  # fmt: skip
    p.add_argument("pair", choices=("ts", "stores", "postgres", "remote", "remote-well",
                                    "rules", "lease", "overlap", "overlap-file"))  # fmt: skip
    p.add_argument("count", type=int)
    p.add_argument("--start", type=int, default=0, help="the number of the first run")
    p.add_argument("--url", default="", help="the PostgreSQL database")
    a = p.parse_args(argv)
    numbers, began = range(a.start, a.start + a.count), time.monotonic()
    bad, kinds, first = 0, Counter[str](), dict[str, tuple[int, str]]()

    def note(n: int, wrong: list[str]) -> None:
        nonlocal bad
        bad += any(not x.startswith("known") for x in wrong)
        for x in wrong:
            kind = re.sub(r"[\d-]+", "#", x)[:60]
            kinds[kind] += 1
            first.setdefault(kind, (n, x))

    if a.pair == "ts":
        for n, wrong in ts(numbers):
            note(n, wrong)
    else:
        with tempfile.TemporaryDirectory() as folder, runs(a.pair, Path(folder), a.url) as run:
            for n in numbers:
                note(n, run(n))
    for kind, times in kinds.most_common(20):
        print(f"{times} times, first in run {first[kind][0]}: {first[kind][1]}")
    print(f"{a.pair}: {a.count} runs, {bad} wrong, {time.monotonic() - began:.0f} s")
    return 1 if bad else 0


if __name__ == "__main__":
    sys.exit(main())
