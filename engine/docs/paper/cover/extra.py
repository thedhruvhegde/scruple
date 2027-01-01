"""The runs the cover paper needs beyond `scruple.cover.experiments`. All of it is simulated or
worked out from made-up inputs.

    python docs/paper/cover/extra.py        writes data/extra.json (about a minute)
"""

from __future__ import annotations

import json
import math
from dataclasses import replace
from pathlib import Path
from typing import Any

import numpy as np

from scruple.cover.book import Shock, simulate
from scruple.cover.experiments import NOTE, OUT, SEED, _row, _ruin, _short
from scruple.cover.model import DEFAULT_LOADS, DEFAULT_PRIORS, price
from scruple.cover.types import NOTICE, BookView, Count, Evidence, Price, Prior, Terms
from scruple.cover.watch import BLOCK, Watch, score

HERE = Path(__file__).resolve().parent
YEARS = 20_000
Row = dict[str, Any]


def quoted(amount: int, evidence: Evidence, priors: tuple[Prior, ...] = DEFAULT_PRIORS) -> Price:
    terms = Terms()
    view = BookView("c", "v", "enforce", priors, DEFAULT_LOADS, terms, evidence)
    return price(amount, view, terms.covered(amount))[0]


def bp(part: int, amount: int) -> float:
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
    return {"rows": rows, "parts_bp": {k: bp(getattr(first, k), amount) for k in parts}}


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
    return {k: bp(quoted(amount, e).total, amount) for k, e in cases.items()}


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
            rows.append({"t": t, "runs": n, "mean_bp": mean * 1e4,
                         "credit": a / mean - s, "credit_per_run": (a / mean - s) / n,
                         "limit": math.exp(-(a + 0.5) * t * t)})  # fmt: skip
    hidden = [
        {"f": f, "runs": n, "credit": a / mean - s, "limit": s * (1 - f) / f}
        for f in (0.1, 0.5, 0.9) for n in (1_000, 100_000, 10_000_000)
        for mean in [f * a / s + (1 - f) * a / (s + n)]
    ]  # fmt: skip
    return {"rate": prior.rate, "worth": s, "shape": a, "scaled": rows, "hidden": hidden,
            "t_for_a_tenth": math.sqrt(math.log(10) / (a + 0.5))}  # fmt: skip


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


def measured_stop() -> list[Row]:
    """The book when cover stops after the mean time that the alarm took in `alarm_race`."""
    races = json.loads((OUT / "alarm_race.json").read_text())["races"]
    rows = []
    for multiple in (20.0, 100.0):
        found = {
            r["delay_days"]: r["days_mean"] for r in races
            if (r["stream"], r["method"], r["multiple"])
            == ("one_version", "restarts_as_shipped", multiple) and r["delay"] != "fixed"
        }  # fmt: skip
        for delay, days in [*found.items(), (None, None)]:
            fault = Shock(multiple=multiple, stop_after_days=days)
            result = simulate(replace(NOTE, shock=fault), YEARS, SEED)
            rows.append(_row(result, multiple=multiple, delay_days=delay, stop_after_days=days))
    return rows


def attacker() -> Row:
    """A customer who knows the alarm and takes a loss whenever that would not set it off.
    Losses are reported at once. Each pays out the most one payment can."""
    watch, terms = Watch(), Terms()
    marks = [100, 200, 500, 1_000, 2_000, 5_000, 10_000, 20_000]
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
            if n in marks:
                rows.append({"order": order, "payments": n, "losses": lost,
                             "expected_at_p0": n * watch.p0})  # fmt: skip
    each = terms.covered(10 * terms.payment_limit_minor) / 100
    base = json.loads((OUT / "wrong_prior.json").read_text())["fixed_price"]["right"]
    return {"rows": rows, "dollars_per_loss": each,
            "customer_cap": terms.customer_cap_minor / 100,
            "version_cap": terms.version_cap_minor / 100,
            "premium_per_customer": base["premium"] / NOTE.customers}  # fmt: skip


def main() -> None:
    body: Row = {"simulated": True, "notice": NOTICE, "seed": SEED, "years": YEARS}
    for f in (prices, size_game, transfer, wrong_shock, measured_stop, attacker):
        body[f.__name__] = f()
        print(f"{f.__name__} done", flush=True)
    (HERE / "data").mkdir(exist_ok=True)
    (HERE / "data" / "extra.json").write_text(json.dumps(_short(body), indent=1) + "\n")


if __name__ == "__main__":
    main()
