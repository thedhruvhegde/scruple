"""Two or three payers at once, stopped and started at every store and rail call, and killed.

Each payer is a thread that runs only when it is given a turn, so an order of turns is a list of
numbers, and the same list gives the same run. Nothing waits for real time."""

from __future__ import annotations

import threading
from collections.abc import Callable, Sequence
from contextlib import suppress
from dataclasses import replace
from typing import Any, get_args

from scruple.pay import PayError, Scrumple, Signer, Store
from scruple.world.types import START

from .bank import Bank, Crash, Fault
from .invariants import broken
from .trace import BILL, BOOK, DUE, JOBS, MANDATE, Pick, room

SIGNER = Signer.from_seed(b"proving")
# `Scrumple.void` says it cannot see another process that is sending the payment. These follow.
OF_A_RACE = ("over_budget", "over_owed", "lost_money", "the store says")


class Turns:
    """Runs each of `jobs` in its own thread, one at a time. A job gives up its turn whenever it
    calls `pause`. `who` picks which of the live ones goes next, and whether it dies there."""

    def __init__(self, jobs: Sequence[Callable[[], object]]) -> None:
        self._go = [threading.Semaphore(0) for _ in jobs]
        self._back = threading.Semaphore(0)
        self._me = threading.local()
        self._dead = [False] * len(jobs)
        self._live = set(range(len(jobs)))
        self.errors: list[BaseException] = []
        self._threads = [threading.Thread(target=self._run, args=x) for x in enumerate(jobs)]

    def _run(self, n: int, job: Callable[[], object]) -> None:
        self._me.n = n
        self._go[n].acquire()
        try:
            job()
        except Crash:
            pass
        except BaseException as e:
            self.errors.append(e)
        self._live.discard(n)
        self._back.release()

    def pause(self) -> None:
        n = getattr(self._me, "n", None)
        if n is None:  # not one of the jobs
            return
        self._back.release()
        self._go[n].acquire()
        if self._dead[n]:
            raise Crash

    def play(self, who: Callable[[Sequence[int]], tuple[int, bool]]) -> None:
        for t in self._threads:
            t.start()
        while self._live:
            n, dies = who(sorted(self._live))
            self._dead[n] |= dies
            self._go[n].release()
            self._back.acquire()
        for t in self._threads:
            t.join()


class Paused:
    """Anything, with a pause before every method call and after it."""

    def __init__(self, inner: Any, pause: Callable[[], None]) -> None:
        self._inner, self._pause = inner, pause

    def __getattr__(self, name: str) -> Any:
        value = getattr(self._inner, name)
        if not callable(value) or name in ("word", "now"):
            return value

        def call(*args: Any, **kwargs: Any) -> Any:
            self._pause()
            out = value(*args, **kwargs)
            self._pause()
            return out

        return call


def overlap(pick: Pick, store: Callable[[], Store]) -> list[str]:
    """Two or three processes pay, each with its own client over one store and one bank: the
    same payment, the same invoice under two ids, or two that do not both fit. Some die on the
    way. Then everyone asks again, and nothing may be lost, paid twice or over the budget.
    `store()` opens the shared store, once for each process."""
    # `forget` is left out: a bank may only forget what its caller had the time to write down
    sick = [f for f in get_args(Fault) if f != "forget"]
    bank = Bank(lambda: START, {pick(12): sick[pick(len(sick))] for _ in range(pick(4))})
    m = replace(MANDATE, total_minor=(60_000, 100_000)[pick(2)],
                max_payments=(None, 1)[pick(2)])  # fmt: skip
    wants = [replace(BILL, id="ab"[pick(2)], **JOBS[pick(len(JOBS))]) for _ in range(2 + pick(2))]

    def client(pause: Callable[[], None]) -> Scrumple:
        return Scrumple(m, Paused(bank, pause), [BOOK], store=Paused(store(), pause),
                        signer=SIGNER, now=lambda: START)  # fmt: skip

    def pay(n: int) -> Callable[[], None]:
        def job() -> None:
            c = client(turns.pause)
            with suppress(PayError):
                c.pay(wants[n])

        return job

    def void() -> None:
        try:
            client(turns.pause).void(wants[0].id)
        except PayError:
            return
        except Crash:  # perhaps after its work was done
            spend = store().get(wants[0].id)
            if spend is None or spend.state != "released":
                raise
        voided.append(wants[0].id)

    voided: list[str] = []
    deaths, at = pick(3), -1
    turns = Turns([*(pay(n) for n in range(len(wants))), *[void] * (not pick(4))])

    def who(live: Sequence[int]) -> tuple[int, bool]:
        nonlocal deaths, at
        if at not in live or not pick(6):  # a long run on its own finds more than taking turns
            at = live[pick(len(live))]
        dies = deaths > 0 and not pick(12)
        deaths -= dies
        return at, dies

    turns.play(who)
    out = [f"raised {type(e).__name__}: {e}" for e in turns.errors]
    bank.faults = {}
    after = client(lambda: None)
    for i in wants:
        with suppress(PayError):
            after.pay(i)
    left = room(after.store, m, START)
    out += broken(bank.moved, after.receipts, SIGNER.public, m, left, DUE)
    real = m.total_minor - sum(x.amount_minor for x in bank.moved) - bank.extra
    if left != max(real, 0):
        out.append(f"the store says {left} is left, and {real} is")
    if any(x.intent in voided for x in bank.moved):
        out = [f"known: voided while it was being sent, {x}" if x.startswith(OF_A_RACE) else x
               for x in out]  # fmt: skip
    return out
