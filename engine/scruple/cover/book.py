"""What a whole book of cover could lose in a year, by simulation.

One customer's price needs two numbers that one customer cannot show: how much worse a shared
fault makes the average, and how bad a 1 in 200 year is. Both come from here (`loads`).

Each simulated year draws a loss rate for every customer, then losses, then their sizes, and
applies the limits in `Terms`. A shared fault hits every customer on one agent version at once.
Losses belong to the year of the payment, however late they are reported; one reported after
the claim window pays nothing. Figures are dollars as floats: statistics, not ledger money."""

from __future__ import annotations

import math
from dataclasses import dataclass, field, replace

import numpy as np
import numpy.typing as npt

from .types import DAY_MS, Loads, Simulated, Terms

Floats = npt.NDArray[np.float64]
YEAR = 365.0
MIN_YEARS = 1_000  # below this a 1 in 200 year is a guess from under five points
_BATCH = 2_000_000  # losses held in memory at once


@dataclass(frozen=True, slots=True)
class Shock:
    """A fault shared by everyone on one agent version."""

    chance: float = 0.2  # per version and year
    multiple: float = 20.0  # what it does to the loss rate
    days: float = 14.0
    stop_after_days: float | None = None  # new cover stops this long after the fault starts

    def __post_init__(self) -> None:
        if not (0 <= self.chance <= 1 and self.multiple >= 1 and 0 <= self.days <= YEAR):
            raise ValueError("a shock needs a chance from 0 to 1, a multiple of 1 or more and "
                             "at most 365 days")  # fmt: skip
        if self.stop_after_days is not None and self.stop_after_days < 0:
            raise ValueError("stop_after_days cannot be negative")

    @property
    def covered_days(self) -> float:
        return self.days if self.stop_after_days is None else min(self.days, self.stop_after_days)


@dataclass(frozen=True, slots=True)
class BookSpec:
    """A made-up book. Payment sizes are lognormal: `exp(mu)` dollars is the middle one.

    Customers' loss rates follow a gamma with mean `rate`; a smaller `rate_shape` means they
    differ more (1 is a judgement, no data supports it). If only some customers buy (`joins`
    below 1), those who think they are worst buy first, and `noise` is the error in their
    opinion: the standard deviation of its logarithm."""

    terms: Terms = field(default_factory=Terms)
    customers: int = 50
    payments: int = 20_000  # per customer and year
    mu: float = 4.0
    sigma: float = 1.2
    rate: float = 5e-4
    rate_shape: float = 1.0
    shock: Shock = field(default_factory=Shock)
    versions: int = 1  # customers are spread evenly over this many agent versions
    joins: float = 1.0
    noise: float = 0.0

    def __post_init__(self) -> None:
        if min(self.customers, self.payments, self.versions) < 1:
            raise ValueError("customers, payments and versions must be at least 1")
        if not (0 < self.rate < 1 and self.rate_shape > 0 and self.sigma >= 0):
            raise ValueError("rate must lie between 0 and 1, with a positive shape")
        if not (0 < self.joins <= 1 and self.noise >= 0):
            raise ValueError("joins must lie in (0, 1] and noise cannot be negative")

    @property
    def covered_customers(self) -> int:
        return max(1, round(self.joins * self.customers))


@dataclass(frozen=True, slots=True)
class BookResult(Simulated):
    """Covered loss in one year, in dollars. Each `_se` is the standard error that comes from
    simulating a limited number of years. It says nothing about wrong assumptions."""

    years: int
    mean: float
    mean_se: float
    var995: float  # 1 year in 200 is worse than this
    var995_se: float
    tvar99: float  # average of the worst 1 year in 100
    tvar99_se: float
    unreported: float  # mean loss, before caps, still not reported when the year ends


def draws(spec: BookSpec, years: int, seed: int = 0) -> tuple[Floats, Floats]:
    """Covered loss of each year, and the part of it (before caps) unreported at year end.

    The ordinary losses use their own random streams, so two specs that differ only in the
    shock share them, and the difference between the two is not blurred by luck."""
    streams = [np.random.default_rng(s) for s in np.random.SeedSequence(seed).spawn(4)]
    expected = spec.customers * spec.payments * spec.rate
    expected *= 1 + (spec.shock.multiple - 1) * spec.shock.covered_days / YEAR
    size = max(1, int(_BATCH / max(expected, spec.customers)))
    parts = [_batch(spec, min(size, years - at), streams) for at in range(0, years, size)]
    return np.concatenate([p for p, _ in parts]), np.concatenate([u for _, u in parts])


def _batch(spec: BookSpec, years: int, streams: list[np.random.Generator]) -> tuple[Floats, Floats]:
    customers, ordinary, faults, extra = streams
    terms, shock = spec.terms, spec.shock
    shape = (years, spec.customers)
    rate = np.minimum(customers.gamma(spec.rate_shape, spec.rate / spec.rate_shape, shape), 1.0)
    opinion = rate * np.exp(spec.noise * customers.standard_normal(shape))
    worst_first = np.argsort(np.argsort(-opinion, axis=1), axis=1)
    payments = np.where(worst_first < spec.covered_customers, spec.payments, 0)

    version = np.arange(spec.customers) % spec.versions
    hit = (faults.random((years, spec.versions)) < shock.chance)[:, version]
    start = (faults.random((years, spec.versions)) * (YEAR - shock.days))[:, version]
    # Rare events, so Poisson counts stand in for binomial ones. A rate never passes 1.
    faulty = np.where(hit, np.minimum(rate * shock.multiple, 1.0) - rate, 0.0)
    faulty *= shock.covered_days / YEAR

    zero = np.zeros(shape)
    paid, late = zero, zero
    for rng, chance, begin, length in (
        (ordinary, rate, zero, YEAR),
        (extra, faulty, start, shock.covered_days),
    ):
        where = np.repeat(np.arange(years * spec.customers), rng.poisson(payments * chance).ravel())
        loss = _covered(terms, rng.lognormal(spec.mu, spec.sigma, where.size))
        if terms.report_lag_ms:
            delay = rng.exponential(terms.report_lag_ms / DAY_MS, where.size)
            loss[delay > terms.claim_window_ms / DAY_MS] = 0.0
            seen = begin.ravel()[where] + length * rng.random(where.size) + delay
            late = late + _add(where, np.where(seen > YEAR, loss, 0.0), shape)
        paid = paid + _add(where, loss, shape)

    paid = np.minimum(paid, terms.customer_cap_minor / 100)
    by_version = paid @ np.eye(spec.versions)[version]
    by_version = np.minimum(by_version, terms.version_cap_minor / 100)
    return np.minimum(by_version.sum(axis=1), terms.book_cap_minor / 100), late.sum(axis=1)


def _covered(terms: Terms, loss: Floats) -> Floats:
    """`Terms.covered` for an array of dollars, without its rounding to whole cents."""
    over = np.clip(loss - terms.deductible_minor / 100, 0.0, terms.payment_limit_minor / 100)
    return np.asarray(over * (1 - terms.coinsurance_bp / 10_000), dtype=np.float64)


def _add(where: npt.NDArray[np.intp], loss: Floats, shape: tuple[int, int]) -> Floats:
    return np.bincount(where, loss, shape[0] * shape[1]).astype(np.float64).reshape(shape)


def summary(loss: Floats, unreported: float = 0.0) -> BookResult:
    """Mean and tail of simulated years, each with its standard error.

    The quantile's error comes from the order statistics one binomial standard deviation
    either side of it, so it assumes nothing about the shape of the tail."""
    n = loss.size
    if n < MIN_YEARS:
        raise ValueError(f"simulate at least {MIN_YEARS} years: a 1 in 200 year needs them")
    ordered = np.sort(loss)

    def at(rank: float) -> float:
        return float(ordered[min(n - 1, max(0, math.ceil(rank) - 1))])

    wide = math.sqrt(n * 0.995 * 0.005)
    tail = ordered[math.ceil(0.99 * n) - 1 :]
    tvar, edge = float(tail.mean()), float(tail[0])
    return BookResult(
        years=n,
        mean=float(loss.mean()),
        mean_se=float(loss.std(ddof=1)) / math.sqrt(n),
        var995=at(0.995 * n),
        var995_se=(at(0.995 * n + wide) - at(0.995 * n - wide)) / 2,
        tvar99=tvar,
        tvar99_se=math.sqrt((float(tail.var()) + 0.99 * (tvar - edge) ** 2) / tail.size),
        unreported=unreported,
    )


def simulate(spec: BookSpec, years: int = 10_000, seed: int = 0) -> BookResult:
    loss, late = draws(spec, years, seed)
    return summary(loss, float(late.mean()))


def loads(spec: BookSpec, years: int = 10_000, seed: int = 0) -> Loads:
    """The two loads a price takes from the book: run it with and without the shared fault.

    Caps that are often reached make both look small, because cover has run out by then. Use
    terms whose version and book caps are rarely reached (see `ran_out` in the `caps` results)."""
    alone = simulate(replace(spec, shock=replace(spec.shock, chance=0.0)), years, seed)
    book = simulate(spec, years, seed)
    if alone.mean == 0:
        raise ValueError("these terms never pay a loss, so there is nothing to load")
    return Loads(
        shock=max(0.0, book.mean / alone.mean - 1),
        capital_ratio=max(0.0, (book.var995 - book.mean) / book.mean),
    )


__all__ = ["BookResult", "BookSpec", "Shock", "draws", "loads", "simulate", "summary"]
