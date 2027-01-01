"""The runs the cover paper needs beyond `scruple.cover.experiments`. All of it is simulated or
worked out from made-up inputs.

    python docs/paper/cover/extra.py        writes data/extra.json (a few minutes)
"""

from __future__ import annotations

import json
import math
from dataclasses import replace
from pathlib import Path
from typing import Any

import numpy as np

from scruple.cover.book import YEAR, BookSpec, Shock, draws, summary
from scruple.cover.experiments import (
    NOTE,
    OUT,
    SEED,
    _events,
    _first,
    _path,
    _review,
    _row,
    _ruin,
    _share,
    _short,
)
from scruple.cover.model import DEFAULT_LOADS, DEFAULT_PRIORS, posterior, price
from scruple.cover.types import NOTICE, BookView, Count, Evidence, Price, Prior, Terms
from scruple.cover.watch import BLOCK, Watch, score

HERE = Path(__file__).resolve().parent
YEARS = 20_000
Row = dict[str, Any]


def quoted(amount: int, evidence: Evidence, priors: tuple[Prior, ...] = DEFAULT_PRIORS) -> Price:
    terms = Terms()
    view = BookView("c", "v", "enforce", priors, DEFAULT_LOADS, terms, evidence)
    return price(amount, view, terms.covered(amount))[0]


def bp(part: float, amount: int) -> float:
    return part / 1e6 / amount * 1e4


def prices() -> Row:
    """A 100 dollar payment after n clean payments of that size, for other assumptions."""
    amount = 10_000
    counts = [0, *(round(10 ** (k / 8)) for k in range(8, 41)), 288, 3_000]
    rows = [
        {"times_rate": f, "worth": worth, "clean": n, "bp": bp(got.total, amount),
         "expected_bp": bp(got.expected_loss, amount)}
        for f in (1 / 3, 1.0, 3.0) for worth in (100, 500, 2_000) for n in sorted(counts)
        for got in [quoted(amount, Evidence(live=Count(n)),
                           tuple(replace(p, rate=p.rate * f, worth=worth) for p in DEFAULT_PRIORS))]
    ]  # fmt: skip
    first = quoted(amount, Evidence())
    parts = ("expected_loss", "uncertainty", "shared_shock", "capital", "expense", "total")
    return {"rows": rows, "parts_bp": {k: bp(getattr(first, k), amount) for k in parts},
            "reach": {n: reach(n) for n in (0, 3_000)}}  # fmt: skip


def reach(clean: int) -> float:
    """How often the true expected payout lies under expected loss plus uncertainty charge."""
    rng = np.random.default_rng(SEED)
    true, mean, var = np.zeros(1_000_000), 0.0, 0.0
    for p in DEFAULT_PRIORS:
        share = p.loss_share_bp / 10_000
        m, sd = posterior(p, Evidence(live=Count(clean)))
        a = p.rate * p.worth
        true += share * rng.beta(a, p.worth - a + clean, true.size)
        mean, var = mean + share * m, var + (share * sd) ** 2
    return float((true <= mean + 1.28 * math.sqrt(var)).mean())


def size_game() -> Row:
    """What cheap evidence buys on a 1,250 dollar payment. `older` has the sandbox's weight and
    no ceiling, so it shows what the sandbox would do without one."""
    amount, runs = 125_000, 10_000_000
    cases = {
        "nothing": Evidence(),
        "3000_same_size": Evidence(live=Count(3_000)),
        "3000_of_2_cents": Evidence(live=Count(3_000, amount_minor=6_000)),
        "sandbox_no_ceiling": Evidence(older=Count(runs)),
        "sandbox": Evidence(sandbox=Count(runs)),
    }
    # If half of the live risk never shows, endless clean runs halve the mean of each rate but
    # cut its standard deviation only by the square root of two.
    p = quoted(amount, Evidence())
    part = (p.expected_loss + p.shared_shock + p.capital) / 2 + p.uncertainty / math.sqrt(2)
    exact = bp(part / (1 - DEFAULT_LOADS.expense), amount)
    return {k: bp(quoted(amount, e).total, amount) for k, e in cases.items()} | {
        "sandbox_half_hidden": exact}  # fmt: skip


def transfer() -> Row:
    """What N clean sandbox runs are worth in live payments, by integration on a grid.

    Live rate p ~ gamma(shape a, rate s). `scaled`: the sandbox rate is p exp(t Z), Z standard
    normal. `hidden`: a share f of the live rate is a separate gamma the sandbox never shows."""
    prior = DEFAULT_PRIORS[0]
    s, a = prior.worth, prior.rate * prior.worth
    u = np.linspace(-120, 8, 64_001)  # log of s * p; the gamma's mass near zero is far out
    z = np.linspace(-9, 9, 721)
    normal = np.exp(-z * z / 2)
    normal /= normal.sum()
    rows = []
    for t in (0.0, 0.5, 1.0, 2.0):
        for n in (1_000, 10_000, 100_000, 1_000_000):
            clean = np.zeros_like(u)
            for zi, wi in zip(z, normal, strict=True):
                clean += wi * np.exp(-n / s * np.exp(u + t * zi))
            weight = np.exp(a * u - np.exp(u)) * clean
            mean = float((weight * np.exp(u)).sum() / weight.sum()) / s
            square = float((weight * np.exp(2 * u)).sum() / weight.sum()) / s**2
            sd = math.sqrt(square - mean**2)
            rows.append({"t": t, "runs": n, "mean_bp": mean * 1e4,
                         "credit": a / mean - s, "credit_per_run": (a / mean - s) / n,
                         "sd_short": sd / (mean / math.sqrt(a)),
                         "limit": math.exp(-(a + 0.5) * t * t)})  # fmt: skip
    hidden = [
        {"f": f, "runs": n, "credit": a / mean - s, "limit": s * (1 - f) / f}
        for f in (0.1, 0.5, 0.9) for n in (1_000, 100_000, 10_000_000)
        for mean in [f * a / s + (1 - f) * a / (s + n)]
    ]  # fmt: skip
    tenth = math.log(10) / (a + 0.5)
    # `sd_short`: how many times larger the true standard deviation is than the one that goes
    # with the credit, which is chosen to match the mean alone. This one is the limit.
    return {"rate": prior.rate, "worth": s, "shape": a, "scaled": rows, "hidden": hidden,
            "t_for_a_tenth": math.sqrt(tenth),
            "sd_short_at_a_tenth": math.sqrt((1 + a) * math.exp(tenth) - a)}  # fmt: skip


def wrong_shock() -> Row:
    """A price set for one kind of shared fault and a year that brings another."""
    kinds = {"none": Shock(chance=0.0), "20x": Shock(), "100x": Shock(multiple=100.0)}
    return {
        f"priced_{p}_lived_{q}": _ruin(
            replace(NOTE, shock=kinds[q]), replace(NOTE, shock=kinds[p]), YEARS
        )
        for p, q in [("none", "none"), ("none", "20x"), ("none", "100x"), ("20x", "20x"),
                     ("20x", "100x"), ("100x", "20x"), ("100x", "100x")]
    }  # fmt: skip


FLOW = NOTE.customers * NOTE.payments / YEAR  # payments a day on one version
RUNS, NULL_RUNS = 500, 2_000
REVIEWS = {"review_30": 30.0, "review_7": 7.0, "review_1": 1.0}


def _reviews(events: Any, days: float, phase: float) -> dict[str, float]:
    """Plain counts of reported losses. Each look gets an equal share of 1% a year."""
    return {
        name: _review(events, FLOW, days, Watch().p0, phase, every, 0.99 ** (every / YEAR))
        for name, every in REVIEWS.items()
    }


def simple_reviews() -> Row:
    """The same faults as `alarm_race` for one version (same seeds), met by plain counts that
    share a 1% yearly false alarm rate, and the stopping times of the alarm as shipped."""
    watch = Watch()
    split = -math.log(watch.alpha / 2 * 6 / math.pi**2)
    false, races = [], []
    for late in (0.0, 7.0, 60.0):
        rng = np.random.default_rng([SEED, int(late), int(FLOW)])
        found = []
        for _ in range(NULL_RUNS):
            events = _events(rng, FLOW, YEAR, 0, 1, watch.p0, "exponential", late)
            seen = events[1] <= YEAR * FLOW
            at = _reviews((events[0][seen], events[1][seen]), YEAR, rng.random())
            found.append([t < math.inf for t in at.values()])
        for name, hits in zip(REVIEWS, np.array(found).T, strict=True):
            share, se = _share(hits)
            false.append({"delay_days": late, "method": name, "share": share, "se": se})
        for multiple in (20.0, 100.0):
            rng = np.random.default_rng([SEED, int(late), int(multiple), int(FLOW)])
            stops: dict[str, list[float]] = {}
            for _ in range(RUNS):
                clean = 180 + 30 * rng.random()
                shape = "exponential" if late else "none"
                events = _events(rng, FLOW, clean, 180.0, multiple, watch.p0, shape, late)
                path = _path("restarts", events, watch.p0, watch.p1, enough=split)
                times = {"alarm": _first(path, events[1], split),
                         **_reviews(events, clean + 180, 0.0)}  # fmt: skip
                for name, t in times.items():
                    if t >= clean * FLOW:
                        stops.setdefault(name, []).append(min(t / FLOW - clean, 180.0))
            for name, gone in stops.items():
                d = np.array(gone)
                races.append({"delay_days": late, "multiple": multiple, "method": name,
                              "runs": d.size, "days_mean": float(d.mean()),
                              "days_se": float(d.std(ddof=1)) / math.sqrt(d.size),
                              "within_14_days": float((d < 14).mean()),
                              "ranks": np.quantile(d, (np.arange(20) + 0.5) / 20).tolist(),
                              })  # fmt: skip
    return {"false": false, "races": races}


def measured_stop(races: list[Row]) -> list[Row]:
    """The book when cover stops as late as it did in `simple_reviews`: twenty equal groups of
    years, one for each twentieth of the measured stopping times."""
    rows = []
    for multiple in (20.0, 100.0):
        for r in [r for r in races if r["multiple"] == multiple] + [None]:
            stops = [None] if r is None else r["ranks"]
            loss = np.concatenate([
                draws(replace(NOTE, shock=Shock(multiple=multiple, stop_after_days=stop)),
                      YEARS // len(stops), SEED + i)[0]
                for i, stop in enumerate(stops)
            ])  # fmt: skip
            known = {"delay_days": None, "method": None} if r is None else r
            rows.append(_row(summary(loss), multiple=multiple, method=known["method"],
                             delay_days=known["delay_days"]))  # fmt: skip
    return rows


def never_learns() -> Row:
    """Loss ratio of the first price, never updated, in the setting of `wrong_prior`'s learning."""
    amount, terms = round(100 * math.exp(NOTE.mu + NOTE.sigma**2 / 2)), Terms()
    first = quoted(amount, Evidence()).total / 1e6
    loss = sum(p.rate * terms.covered(amount * p.loss_share_bp // 10_000) for p in DEFAULT_PRIORS)
    return {k: loss * f / first for k, f in (("a_third", 1 / 3), ("right", 1), ("three_times", 3))}


def cap_without_fault() -> float:
    """How often the default caps run out in a year with no shared fault at all."""
    spec = BookSpec(shock=Shock(chance=0.0))
    return _share(draws(spec, YEARS, SEED)[0] >= spec.terms.version_cap_minor / 100)[0]


def attacker() -> Row:
    """A customer who knows the alarm and takes a loss whenever that would not set it off.
    Losses are reported at once. Each pays out the most one payment can."""
    watch, terms = Watch(), Terms()
    marks = [100, 200, 500, 1_000, 2_000, 5_000, 10_000, 20_000]
    each = terms.covered(10 * terms.payment_limit_minor) / 100
    amount, need = 125_000, math.ceil(terms.customer_cap_minor / 100 / each)
    capped: dict[int, int] = {}  # by customer, the payment at which the customer cap is reached
    rows = []
    for order in (1, 25, 1_000):
        level = 1 / (watch.alpha / 2 * 6 / (math.pi * order) ** 2)
        hits: list[int] = []
        lost = 0
        for n in range(1, marks[-1] + 1):
            if (n - 1) % BLOCK == 0:
                hits.append(0)
            tried = [h + 1 for h in hits]
            if score(n, tried, watch.p0, watch.p1) < level:
                hits, lost = tried, lost + 1
                if lost == need:
                    capped[order] = n
            if n in marks:
                rows.append({"order": order, "payments": n, "losses": lost,
                             "expected_at_p0": n * watch.p0})  # fmt: skip
    # The alarm counts payments whatever their size, so the clean ones can be of two cents and
    # the lost ones of 1,250 dollars. These are the prices of the lost ones, as the price learns.
    fees = [quoted(amount, Evidence(live=Count(k, {"wrong_payee": k}))).total / 1e8
            for k in range(need)]  # fmt: skip
    base = json.loads((OUT / "wrong_prior.json").read_text())["fixed_price"]["right"]
    return {"rows": rows, "dollars_per_loss": each, "capped_at": capped,
            "learned_price_first": fees[0], "learned_price_last": fees[-1],
            "learned_price_all": sum(fees),
            "customer_cap": terms.customer_cap_minor / 100,
            "version_cap": terms.version_cap_minor / 100,
            "premium_per_customer": base["premium"] / NOTE.customers}  # fmt: skip


def main() -> None:
    body: Row = {"simulated": True, "notice": NOTICE, "seed": SEED, "years": YEARS}
    for f in (prices, size_game, transfer, wrong_shock, never_learns, cap_without_fault,
              attacker, simple_reviews):  # fmt: skip
        body[f.__name__] = f()
        print(f"{f.__name__} done", flush=True)
    body["measured_stop"] = measured_stop(body["simple_reviews"]["races"])
    (HERE / "data").mkdir(exist_ok=True)
    (HERE / "data" / "extra.json").write_text(json.dumps(_short(body), indent=1) + "\n")


if __name__ == "__main__":
    main()
