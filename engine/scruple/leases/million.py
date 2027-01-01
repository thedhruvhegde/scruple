"""A million simulated micropayments through the real lease code, with everything going wrong.

    python -m scruple.leases.million --seconds 100      run it again to go on where it stopped
    python -m scruple.leases.million --seed 7           another million, in its own file

Each world is one mandate with a small budget, a few holders and a seed. The real
`LeaseAuthority`, `LocalSpender`, `Batcher`, `MemoryStore` and `Scrumple` run in it. The
clock, the rail and the links between them are simulated, and misbehave at random: crashes,
clones, revocations, lost requests and replies, wrong clocks, slow or dead charges, repeated
ids, failed disks, an authority that restarts. A world asks for more than its budget, so the
limits are pressed all the time.

After every event the money the rail has moved is compared with the bound that applies. The
rail's tally is kept apart from the store's. One thread does everything: overlap between
threads, and a real `fork`, are tested in `tests/test_pay_lease.py`.

Charges land within `RAIL` and holders report honestly, as the protocol assumes. No broken
promise here is not proof that there is none. An earlier version of this run, with its one seed,
did not notice that a lease settled too early in a rolling period; the model check did. One
world in seven now aims at that case, and `tests/test_pay_lease_theory.py` plants the bug."""

from __future__ import annotations

import argparse
import heapq
import json
import random
import sys
import threading
import time
from collections import Counter, deque
from contextlib import suppress
from dataclasses import dataclass
from pathlib import Path

from ..pay import Intent, Mandate, MemoryStore, Outcome, PayError, Scrumple, Signer, Term
from ..pay.lease import Closing, Lease, LeaseAuthority
from ..pay.lease_holder import LocalSpender, Ticket
from ..pay.log import Batch, Batcher
from ..pay.receipt import Receipt, verify_chain
from .record import RESULTS, save

SEED = 20270101
START = 1_800_000_000_000
SKEW, RAIL = 500, 2_000
UNITS = 50_000  # a mandate's budget, in lease units; about a thousand payments
CAP = 100  # units in the largest payment
PAYEES = {"api.one": "0x1", "api.two": "0x2"}


@dataclass
class Issued:
    """What really happened under one lease, as the simulation knows it."""

    lease: Lease
    copies: int = 1
    approved: int = 0  # units
    charged: int = 0


class Flaky:
    """The link to the authority. A request can be lost, and so can a reply."""

    def __init__(self, w: World) -> None:
        self.w = w

    def _lost(self, what: str) -> None:
        if self.w.rng.random() < self.w.loss:
            self.w.tally[f"lost: {what}"] += 1
            raise ConnectionError(what)

    def renew(self, lease: Lease) -> Lease:
        self._lost("refill request")
        new = self.w.authority.renew(lease)
        self.w.issued[new.id] = Issued(new)
        self.w.tally["refills"] += 1
        self._lost("refill reply")
        return new

    def close(self, closing: Closing) -> int:
        self._lost("closing")
        try:
            freed = self.w.authority.close(closing)
        except PayError as e:
            self.w.tally[f"closing refused: {e.code}"] += 1
            raise
        self._lost("closing reply")
        return freed

    def live(self, lease: Lease) -> bool:
        self._lost("revocation check")
        return self.w.authority.live(lease)


class World:
    name = "simulated"  # and the rail for direct payments

    def __init__(
        self, seed: int, authority: type[LeaseAuthority] = LeaseAuthority, run: int = SEED
    ) -> None:
        self.rng = rng = random.Random(f"{run}/{seed}")
        self.seed, self.at, self.tally = seed, START, Counter[str]()
        self.scale = rng.choice((0, 2, 4))
        self.unit = int(10**self.scale)
        budget = UNITS // self.unit
        self.period = rng.choice((None, None, 3_000, 15_000, 60_000))
        self.mandate = Mandate("m", "acme", "buyer", "USD", budget, budget, START - 1,
                               START + 10**9, period_ms=self.period)  # fmt: skip
        self.store, self.key = MemoryStore(), Signer.from_seed(rng.randbytes(32))
        self.make, self.leases = authority, dict[str, Lease]()
        self.direct = Scrumple(self.mandate, rail=self, facts=[self], store=self.store,
                               signer=self.key, now=self.now)  # fmt: skip
        # how this world misbehaves
        self.loss = rng.choice((0, 0.05, 0.4))
        self.faults = {
            "tick": 0.04, "direct": 0.004,
            "crash": rng.choice((0, 0.0005, 0.003)),
            "clone": rng.choice((0, 0, 0, 0.002)),
            "revoke": rng.choice((0, 0, 0.0005)),
            "restart": rng.choice((0, 0, 0.0005)),
            "early reclaim": 0.002, "close": 0.0005, "pause": 0.001, "rail changes speed": 0.005,
        }  # fmt: skip
        self.share = rng.randint(1, 20)
        self.ttl = rng.choice((1_000, 5_000, 30_000))
        self.gap = rng.choice((0.1, 1, 10, 40))  # ms between requests
        self.wanted = rng.randint(1, 3)
        self.delay = 0, RAIL  # ms until a charge lands
        if tight := self.period == 3_000 and rng.random() < 0.7:
            # one holder, a lease as large as the budget that is closed as soon as it is spent,
            # and charges that land at once or late
            self.share, self.ttl, self.wanted, self.gap = 1, 5_000, 1, rng.choice((0.1, 1))
            self.loss = 0
            self.faults |= {"crash": 0, "clone": 0, "direct": 0, "rail changes speed": 0.002}
        self.tight, self.join_chance = tight, 0.2 if tight else 0.01
        self.delays = ((0, 0), (RAIL, RAIL)) if tight else ((0, 50), (0, RAIL), (RAIL - 200, RAIL))
        # what really happened
        self.issued: dict[str, Issued] = {}
        self.holders: list[LocalSpender] = []
        self.logs: list[tuple[str, list[Receipt]]] = []
        self.coming: list[tuple[int, str, int, str]] = []  # due, id, units, lease
        self.sent: list[tuple[str, int, str]] = []
        self.charged: dict[str, int] = {}
        self.moved: deque[tuple[int, int]] = deque()
        self.total = self.ever = self.extra = 0
        self.after: int | None = None  # units that may still be approved after a revocation
        self.allowed = 0
        self.revoked = False
        self.use = {"budget": 0.0, "clones": 0.0, "revocation": 0.0}
        self.broken: list[str] = []
        self.restart()

    # --- the parts that only pretend -----------------------------------------------------

    def now(self) -> int:
        return self.at

    def terms(self, _: Intent) -> tuple[Term, ...]:
        return (Term("payee", "in", tuple(PAYEES), "record", "vendors"),
                Term("account", "in", tuple(PAYEES.values()), "record", "vendors"))  # fmt: skip

    def pay(self, i: Intent) -> Outcome:
        self.move(i.id, i.amount_minor * self.unit, None)
        return Outcome(i.id, "succeeded", i.amount_minor, i.currency, at=self.at)

    def status(self, intent_id: str) -> Outcome | None:
        return None

    def refund(self, intent_id: str, amount_minor: int, key: str) -> Outcome:
        raise NotImplementedError

    def move(self, id: str, units: int, lease: str | None) -> None:
        if id in self.charged:
            self.tally["second charge stopped by the rail's idempotency key"] += 1
            return
        self.charged[id] = units
        self.moved.append((self.at, units))
        self.total += units
        self.ever += units
        if lease is not None:
            self.issued[lease].charged += units

    def wait(self, ms: int) -> None:
        """Let time pass. Charges land on the way, each at its own time, with a check each."""
        now = self.at + ms
        while self.coming and self.coming[0][0] <= now:
            self.at, id, units, lease = heapq.heappop(self.coming)
            self.move(id, units, lease)
            self.check()
        self.at = now
        self.check()

    # --- events --------------------------------------------------------------------------

    def restart(self) -> None:
        """A new authority over the same store, key and list of leases."""
        self.authority = self.make(
            self.store, lambda _: None if self.revoked else self.mandate, self.key, facts=[self],
            now=self.now, skew_ms=SKEW, rail_ms=RAIL, leases=self.leases,
        )  # fmt: skip

    def join(self) -> None:
        """Start one more holder, with a new key, a wrong clock and its own log."""
        key, heads = Signer.from_seed(self.rng.randbytes(32)), list[Receipt]()
        off = self.rng.randint(-SKEW + 1, SKEW - 1)
        try:
            lease = self.authority.grant(
                "m", holder_key=key.public, payees=PAYEES, scale=self.scale,
                limit_minor=max(1, self.mandate.total_minor // self.share), per_payment=CAP,
                ttl_ms=self.ttl,
            )  # fmt: skip
        except PayError as e:
            self.tally[f"grant refused: {e.code}"] += 1
            return
        self.issued[lease.id] = Issued(lease)
        self.tally["grants"] += 1

        def sink(batch: Batch) -> None:
            if self.rng.random() < self.loss / 4:
                self.tally["log write failed"] += 1
                raise OSError("disk")
            heads.append(batch.head)
            self.tally["records signed"] += len(batch.records)

        self.logs.append((key.public, heads))
        self.holders.append(
            LocalSpender(lease, key, authority_key=self.key.public, source=Flaky(self),
                         log=Batcher(key, lease.id, sink), now=lambda: self.at + off)
        )  # fmt: skip

    def spend(self) -> None:
        rng = self.rng
        if self.sent and rng.random() < 0.03:
            payee, amount, id = self.sent[-rng.randint(1, min(len(self.sent), 400))]
            self.tally["repeated ids"] += 1
        else:
            payee, amount = rng.choice(tuple(PAYEES)), rng.randint(1, CAP)
            id = f"p{len(self.sent)}"
            self.sent.append((payee, amount, id))
        self.tally["attempted"] += 1
        t = rng.choice(self.holders).spend(payee, amount, id)
        if not isinstance(t, Ticket):
            self.tally[f"refused: {t.code}"] += 1
            return
        if not t.fresh:
            self.tally["repeats answered with the first ticket"] += 1
            return
        self.tally["approved"] += 1
        self.issued[t.lease].approved += amount
        if self.after is not None:
            self.after += amount
            self.tally["approved after a revocation"] += 1
        if rng.random() < 0.01:
            self.tally["charge never reached the rail"] += 1
        else:
            heapq.heappush(self.coming, (self.at + rng.randint(*self.delay), id, amount, t.lease))

    def clone(self) -> None:
        """Copy a holder as a machine snapshot would, with everything it knows."""
        old = self.rng.choice(self.holders)
        new = object.__new__(LocalSpender)
        new.__dict__.update(old.__dict__)
        new._lock, new._slow, new._log = threading.Lock(), threading.RLock(), None
        new._seen, new._before = dict(old._seen), dict(old._before)
        new._ended = list(old._ended)
        self.holders.append(new)
        for x in held(old):
            self.issued[x.id].copies += 1
            self.extra += x.limit
            self.allowed += x.limit

    def revoke(self) -> None:
        self.revoked = True
        could = self.authority.exposure("m") * self.unit
        if self.after is None:
            self.after, self.allowed = 0, sum(h.left for h in self.holders)
            clones = any(x.copies > 1 for x in self.issued.values())
            live = [h for h in self.holders if h._until > h._now()]
            if not clones and sum(h.left for h in live) > could:
                self.broken.append("exposure() is less than the holders can spend")

    def reclaim(self, early: bool) -> None:
        """Early: try leases that may still be in use. Otherwise, as an operator would."""
        leases = [x.lease for x in self.issued.values()] if early else self.authority.overdue()
        for lease in leases:
            x = self.issued[lease.id]
            if early and (self.at >= lease.not_after + SKEW + RAIL or lease.id not in self.leases):
                continue
            charged = -(-x.charged // self.unit) if self.rng.random() < 0.5 else None
            try:
                freed = self.authority.reclaim(x.lease, charged)
            except PayError as e:
                self.tally[f"reclaim refused: {e.code}"] += 1
                continue
            self.tally["reclaimed"] += 1
            if charged is None:
                self.tally["units stranded by a reclaim without the rail's total"] += (
                    x.lease.limit - x.charged
                )
            elif freed < 0:
                self.tally["clone seen in the rail's total"] += 1

    def close(self, h: LocalSpender) -> None:
        h.close()
        self.holders.remove(h)

    def tick(self, h: LocalSpender) -> None:
        def lost() -> int:
            return sum(n for what, n in self.tally.items() if what.startswith("lost"))

        before = lost()
        h.tick()
        if self.revoked and lost() == before and h.left:
            self.broken.append("a holder that could ask went on after the revocation")

    def step(self) -> None:
        rng = self.rng
        self.wait(int(2 * self.gap * rng.random() + rng.random()))
        for name, chance in self.faults.items():
            if rng.random() >= chance:
                continue
            if name in ("tick", "close", "crash", "clone") and not self.holders:
                continue
            self.tally[name] += 1
            if name == "tick":
                self.tick(rng.choice(self.holders))
            elif name == "close":
                self.close(rng.choice(self.holders))
            elif name == "direct":
                minor = rng.randint(1, max(1, self.mandate.total_minor // 50))
                i = Intent(f"d{self.at}-{rng.random()}", "buyer", "m", minor, "USD", "api.one",
                           "0x1", "stablecoin", made_at=self.at)  # fmt: skip
                with suppress(PayError):  # no room left
                    self.tally["direct payments made"] += self.direct.pay(i).paid
            elif name == "crash":
                self.holders.pop(rng.randrange(len(self.holders)))
            elif name == "clone":
                self.clone()
            elif name == "revoke":
                self.revoke()
            elif name == "restart":
                self.restart()
            elif name == "early reclaim":
                self.reclaim(early=True)
            elif name == "rail changes speed":
                self.delay = rng.choice(self.delays)
            elif name == "pause":
                self.wait(rng.randint(0, 2 * self.ttl))
        if rng.random() < self.join_chance:
            self.reclaim(early=False)
            self.holders = [h for h in self.holders if h._stopped is None]
            if len(self.holders) < self.wanted:
                self.join()
        if self.holders:
            self.spend()
            if self.tight and self.holders[0].left < CAP:
                self.close(self.holders[0])
        self.check()

    # --- what must always be true --------------------------------------------------------

    def check(self) -> None:
        if self.period is not None:
            while self.moved and self.moved[0][0] <= self.at - self.period:
                self.total -= self.moved.popleft()[1]
        over = self.total - UNITS
        self.use["budget"] = max(self.use["budget"], min(1.0, self.total / UNITS))
        if over > self.extra:
            self.broken.append(f"{over} units over the budget, and clones explain {self.extra}")
        elif over > 0:
            self.use["clones"] = max(self.use["clones"], over / self.extra)
        if self.after:
            if self.after > self.allowed:
                self.broken.append("more approved after the revocation than holders had left")
            else:
                self.use["revocation"] = max(self.use["revocation"], self.after / self.allowed)

    def end(self) -> None:
        """Close or lose every holder, let everything land, settle, and check the books."""
        for h in self.holders:
            if self.rng.random() < 0.7:
                h.close()
        self.wait(self.ttl + SKEW + RAIL)
        self.reclaim(early=False)
        for x in self.issued.values():
            spend = self.store.get(x.lease.id)
            if x.approved > x.copies * x.lease.limit:
                self.broken.append("a lease approved more than its limit for each copy")
            if spend is None or spend.state != "spent":
                self.broken.append("a lease was left unsettled")
            elif x.copies == 1 and spend.amount_minor * self.unit < x.charged:
                self.broken.append("the books show less than the rail took")
        for public, heads in self.logs:
            if verify_chain(heads, public) is not None:
                self.broken.append("a log does not verify")
        self.tally["units moved"] += self.ever


def held(h: LocalSpender) -> list[Lease]:
    return [x for x in (h._lease if h._open else None, h._standby) if x is not None]


def play(
    seed: int, steps: int = 4_000, authority: type[LeaseAuthority] = LeaseAuthority,
    run: int = SEED,
) -> World:  # fmt: skip
    w = World(seed, authority, run)
    w.join()
    idle = 0  # requests since one was last approved
    for _ in range(steps):
        before = w.tally["approved"]
        w.step()
        idle = 0 if w.tally["approved"] > before else idle + 1
        if w.broken or idle > 400:
            break
        if idle % 50 == 49:  # nothing to spend: come back when something may have changed
            w.wait(w.rng.randint(0, w.period or w.ttl))
    if not w.broken:
        w.end()
    return w


def main(argv: list[str] | None = None, where: Path = RESULTS) -> int:
    p = argparse.ArgumentParser(description=(__doc__ or "").splitlines()[0])
    p.add_argument("--approved", type=int, default=1_000_000, help="stop after this many")
    p.add_argument("--seconds", type=float, default=100, help="pause after this long")
    p.add_argument("--fresh", action="store_true", help="forget earlier pieces")
    p.add_argument("--seed", type=int, default=SEED)
    a = p.parse_args(argv)
    name = "million" if a.seed == SEED else f"million_{a.seed}"
    path, began = where / f"{name}.json", time.monotonic()
    old = json.loads(path.read_text()) if path.exists() and not a.fresh else {}
    tally, use = Counter[str](old.get("tally", {})), Counter[str](old.get("worst_use", {}))
    broken, world = old.get("broken", []), old.get("worlds", 0)
    shapes, spent = Counter[str](old.get("worlds_with", {})), old.get("seconds", 0.0)
    while tally["approved"] < a.approved and time.monotonic() - began < a.seconds:
        w = play(world, run=a.seed)
        world += 1
        tally.update(w.tally)
        use |= Counter(w.use)
        broken += [f"world {w.seed}: {x}" for x in w.broken]
        shapes.update(k for k in ("clone", "crash", "revoke", "restart") if w.tally[k])
        shapes.update(["rolling period" if w.period else "whole life"])
    save(name, {
        "seed": a.seed, "what": "simulated payments, clock, rail and links; real lease code",
        "done": tally["approved"] >= a.approved, "worlds": world, "worlds_with": shapes,
        "broken": broken, "worst_use": use, "tally": dict(sorted(tally.items())),
        "seconds": round(spent + time.monotonic() - began, 1),
    }, where, "million")  # fmt: skip
    print(
        f"{tally['approved']:,} approved of {tally['attempted']:,} attempted in {world:,} "
        f"worlds; {len(broken)} broken promises"
    )
    for x in broken[:10]:
        print(" ", x)
    return 1 if broken else 0


if __name__ == "__main__":
    sys.exit(main())
