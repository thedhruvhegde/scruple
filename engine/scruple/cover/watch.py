"""The alarm that stops new cover when losses come too often.

It looks after every payment, for ever, and still raises a false alarm with a chance of at
most `alpha`, as long as each payment's chance of loss stays at or below `p0`.

How it works. A payment that ends well multiplies a score by (1 - p1) / (1 - p0), and a loss
multiplies it by p1 / p0. Under `p0` such a score is a fair or losing bet, so it reaches
1 / alpha with a chance of at most alpha (Ville's inequality). One score alone is slow to see
a new fault after a long clean run, which has driven it close to zero. So a fresh score starts
every `BLOCK` payments, and the alarm watches their weighted sum. The weights add up to 1, so
the sum is still a fair or losing bet and the bound holds.

Losses are reported late. A payment counts as clean when it is made, and is corrected when the
loss is reported. Until then the score is too low, never too high, so delay costs time and
not false alarms.

What that costs, from `results/cover/alarm_race.json` (simulated). Against one score never
restarted it stops far sooner. CUSUM is quicker, most of all when reports come 60 days late,
but its false alarm rate is only what a simulation shows and has no bound. When reports are
late, a plain daily count of reported losses, held to 1% false alarms a year, is faster too: 14
days against 29 at a 60 day delay (`docs/paper/cover/extra.py`). Run one beside this alarm.

There is one stream per customer and one per agent version, and they share `alpha`. The i-th
stream gets a share that falls with i, so many made-up customers make the alarm slower for
those who come later. That is the price of a bound over streams nobody counted in advance."""

from __future__ import annotations

import math
from dataclasses import dataclass, field
from typing import Literal

from .types import Reason

BLOCK = 1_000  # payments between fresh scores; a judgement, tried in `experiments`
_BEFORE = -1

Kind = Literal["customer", "version"]


@dataclass(frozen=True, slots=True)
class Alarm:
    """Payments and losses are those of this stream since it began or was last reopened."""

    stream: str
    payments: int
    losses: int


@dataclass(slots=True)
class _Stream:
    alpha: float
    after: int = _BEFORE  # only payments made after this time count here
    newest: int = _BEFORE
    payments: int = 0
    losses: int = 0
    # one entry per block: losses among payments made after `starts[k]`
    starts: list[int] = field(default_factory=list)
    hits: list[int] = field(default_factory=list)


def score(payments: int, hits: list[int], p0: float, p1: float) -> float:
    """The weighted sum for one stream. `hits[k]` counts losses since block k began, at payment
    `k * BLOCK`. Block k has weight 1 / ((k + 1)(k + 2)); blocks not yet begun sit at 1."""
    loss = math.log(p1 / p0) - math.log1p(-p1) + math.log1p(-p0)
    clean = math.log1p(-p1) - math.log1p(-p0)
    total = 1 / (len(hits) + 1)
    for k, n in enumerate(hits):
        total += math.exp(min(n * loss + (payments - k * BLOCK) * clean, 600.0)) / (
            (k + 1) * (k + 2)
        )
    return total


class Watch:
    """`p0` is a loss rate the book can live with and `p1` one it must notice. Both defaults
    are judgements: 5 and 50 losses in 10,000 payments."""

    def __init__(self, p0: float = 5e-4, p1: float = 5e-3, alpha: float = 0.01) -> None:
        if not (0 < p0 < p1 < 1 and 0 < alpha < 1):
            raise ValueError("a watch needs 0 < p0 < p1 < 1 and alpha between 0 and 1")
        self.p0, self.p1, self.alpha = p0, p1, alpha
        self.alarms: dict[str, Alarm] = {}
        self._streams: dict[str, _Stream] = {}
        self._opened: dict[str, int] = {"customer": 0, "version": 0}

    def paid(self, customer: str, version: str, at: int) -> None:
        """Call once for each covered payment, when it is made."""
        for kind, name in _names(customer, version):
            s = self._streams.get(name) or self._open(kind, name)
            if s.payments % BLOCK == 0:
                s.starts.append(s.newest)
                s.hits.append(0)
            s.payments += 1
            s.newest = max(s.newest, at)

    def lost(self, customer: str, version: str, at: int) -> None:
        """Call once for each lost payment, when the loss is reported. `at` is when the payment
        was made, exactly as given to `paid`: a loss counts only in scores already running
        then. A payment made before its stream was reopened counts in none."""
        names = _names(customer, version)
        if any(name not in self._streams for _, name in names):
            raise ValueError("a loss was reported for a customer or version with no payments")
        for _, name in names:
            s = self._streams[name]
            if at <= s.after:
                continue
            s.losses += 1
            # Ties are left out. That can only lower the score, so the bound still holds.
            s.hits = [n + (at > start) for n, start in zip(s.hits, s.starts, strict=True)]
            if name not in self.alarms and score(s.payments, s.hits, self.p0, self.p1) >= (
                1 / s.alpha
            ):
                self.alarms[name] = Alarm(name, s.payments, s.losses)

    def stopped(self, customer: str, version: str) -> tuple[Reason, ...]:
        """Why new cover is stopped for this customer on this version. Empty if it is not."""
        found = []
        for kind, name in _names(customer, version):
            if alarm := self.alarms.get(name):
                # The version's counts belong to other customers too, so they stay in `alarms`.
                why = (
                    "everyone on this agent version: too many payments were lost"
                    if kind == "version"
                    else f"this customer: {alarm.losses} of {alarm.payments:,} payments were lost"
                )
                found.append(Reason(f"loss_alarm_{kind}", (
                    f"New cover is stopped for {why}. At the rate we accept, bad luck rarely "
                    "does this. A named person has to look and reopen it.")))  # fmt: skip
        return tuple(found)

    def reopen(self, stream: str, by: str, at: int) -> None:
        """Start cover again, with a fresh score. Only a named person should do this; the ledger
        keeps the name. Losses on payments made up to `at` no longer count towards an alarm."""
        if stream not in self.alarms:
            raise ValueError(f"{stream} has no alarm to clear")
        if not by.strip():
            raise ValueError("say who is reopening cover")
        old = self._streams[stream]
        del self.alarms[stream]
        kind: Kind = "customer" if stream.startswith("customer:") else "version"
        self._open(kind, stream, max(at, old.newest))

    def _open(self, kind: Kind, name: str, after: int = _BEFORE) -> _Stream:
        """Half of alpha goes to customers and half to versions; the i-th stream of a kind gets
        the share 6 / (pi i)^2, and these add up to 1. A reopened stream takes a new share."""
        self._opened[kind] += 1
        share = 6 / (math.pi * self._opened[kind]) ** 2
        s = self._streams[name] = _Stream(self.alpha / 2 * share, after, after)
        return s


def _names(customer: str, version: str) -> tuple[tuple[Kind, str], tuple[Kind, str]]:
    return ("customer", f"customer:{customer}"), ("version", f"version:{version}")


__all__ = ["BLOCK", "Alarm", "Watch", "score"]
