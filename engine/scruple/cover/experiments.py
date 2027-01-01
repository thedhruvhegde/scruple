"""The experiments behind the cover paper. Every number is simulated from made-up books.

    python -m scruple.cover.experiments worked_case
    python -m scruple.cover.experiments all

Each writes `results/cover/NAME.json`. `--scale 0.1` runs a tenth of the size, for a quick look."""

from __future__ import annotations

import argparse
import json
import math
from collections.abc import Callable
from dataclasses import asdict, replace
from functools import cache
from pathlib import Path
from typing import Any

import numpy as np
import numpy.typing as npt

from .book import YEAR, BookResult, BookSpec, Floats, Shock, draws, loads, simulate, summary
from .model import DEFAULT_LOADS, DEFAULT_PRIORS, price
from .thresholds import Threshold, conformal, learn_then_test
from .types import NOTICE, PERILS, BookView, Count, Evidence, Loads, Terms
from .watch import BLOCK, Watch

SEED = 20270101
OUT = Path(__file__).resolve().parents[2] / "results" / "cover"
NO_CAP = 10**12
# The note's worked case has a payment limit and a customer cap, and nothing above them.
NOTE_TERMS = Terms(version_cap_minor=NO_CAP, book_cap_minor=NO_CAP, report_lag_ms=0)
NOTE = BookSpec(terms=NOTE_TERMS)
Row = dict[str, Any]


def _row(r: BookResult, **more: Any) -> Row:
    return {**more, **{k: v for k, v in asdict(r).items() if k not in ("binding", "notice")}}


def _premium(expected: float, load: Loads) -> float:
    """A year's price for a book with this expected loss before shared faults. No load for
    uncertainty: these books draw the rates themselves."""
    loss = expected * (1 + load.shock)
    return loss * (1 + load.cost_of_capital * load.capital_ratio) / (1 - load.expense)


def _volume(spec: BookSpec) -> float:
    each = math.exp(spec.mu + spec.sigma**2 / 2)
    return spec.covered_customers * spec.payments * each


def _share(hits: npt.NDArray[np.bool_]) -> tuple[float, float]:
    p = float(hits.mean())
    return p, math.sqrt(p * (1 - p) / hits.size)


def worked_case(scale: float) -> Row:
    """The research note's worked case, with its figures beside ours."""
    years = int(40_000 * scale)
    cases = {
        "base": (Shock(), 49_182, 98_009),
        "no_shock": (Shock(chance=0), 42_900, 62_900),
        "100x": (Shock(multiple=100), 71_500, 232_500),
        "100x_stopped_after_1_day": (Shock(multiple=100, stop_after_days=1), 45_300, 73_000),
    }
    rows = {
        name: _row(simulate(replace(NOTE, shock=shock), years, SEED), note_mean=m, note_var995=v)
        for name, (shock, m, v) in cases.items()
    }
    base = rows["base"]
    premium = (base["mean"] + 0.15 * (base["var995"] - base["mean"])) / 0.7
    shapes = [
        _row(simulate(replace(NOTE, rate_shape=s), years, SEED), rate_shape=s)
        for s in (0.5, 1.0, 2.0, 1e6)
    ]
    return {
        "spec": asdict(NOTE),
        "cases": rows,
        "price": {"dollars": premium, "bp": premium / _volume(NOTE) * 1e4,
                  "note_dollars": 80_700, "note_bp": 7.2},
        "loads": asdict(loads(NOTE, years, SEED)),
        "by_rate_shape": shapes,
        "comment": "The note does not say how rates vary by customer. A gamma of shape 1 was "
                   "chosen before looking; the other shapes show how much it matters.",
    }  # fmt: skip


def caps(scale: float) -> Row:
    """What each limit takes off the average year and off the bad one."""
    years = int(20_000 * scale)
    sweeps: dict[str, tuple[int, ...]] = {
        "payment_limit_minor": (10_000, 25_000, 100_000, 500_000, NO_CAP),
        "customer_cap_minor": (100_000, 250_000, 1_000_000, NO_CAP),
        "version_cap_minor": (5_000_000, 7_500_000, 10_000_000, NO_CAP),
        "coinsurance_bp": (0, 1_000, 2_000, 5_000),
        "deductible_minor": (0, 2_500, 10_000),
    }
    rows = []
    for name, values in sweeps.items():
        for value in values:
            for multiple in (20.0, 100.0):
                change: dict[str, Any] = {name: value}
                terms = replace(NOTE_TERMS, **change)
                spec = replace(NOTE, terms=terms, shock=Shock(multiple=multiple))
                rows.append(_capped(spec, years, limit=name, value=value, multiple=multiple))
    return {"spec": asdict(NOTE), "rows": rows, "default_terms": _capped(BookSpec(), years)}


def _capped(spec: BookSpec, years: int, **more: Any) -> Row:
    """With how often cover ran out for every customer on the one version."""
    loss, late = draws(spec, years, SEED)
    most = min(spec.terms.version_cap_minor, spec.terms.book_cap_minor) / 100
    ran_out, se = _share(loss >= most)
    return _row(summary(loss, float(late.mean())), **more, ran_out=ran_out, ran_out_se=se)


def shock(scale: float) -> Row:
    years = int(20_000 * scale)
    rows = []
    for chance in (0.1, 0.2, 0.5):
        for multiple in (5.0, 20.0, 100.0):
            for stop in (None, 7.0, 1.0):
                s = Shock(chance, multiple, 14.0, stop)
                rows.append(_row(simulate(replace(NOTE, shock=s), years, SEED), **asdict(s)))
    return {"spec": asdict(NOTE), "rows": rows}


def correlation(scale: float) -> Row:
    """The same customers on one shared agent version, or spread over several."""
    years = int(20_000 * scale)
    rows = []
    for versions in (1, 2, 5, 10, 50):
        for multiple in (20.0, 100.0):
            spec = replace(NOTE, versions=versions, shock=Shock(multiple=multiple))
            result, load = simulate(spec, years, SEED), loads(spec, years, SEED)
            alone = result.mean / (1 + load.shock)
            rows.append(_row(result, versions=versions, multiple=multiple,
                             capital_ratio=load.capital_ratio,
                             price_bp=_premium(alone, load) / _volume(spec) * 1e4))  # fmt: skip
    return {"spec": asdict(NOTE), "rows": rows}


def _ruin(spec: BookSpec, priced: BookSpec, years: int) -> Row:
    """Price `priced`, then live through `spec`. Capital is what `priced` called for."""
    load = loads(priced, years, SEED)
    expected = simulate(priced, years, SEED).mean / (1 + load.shock)
    expected *= _volume(spec) / _volume(priced)
    premium = _premium(expected, load)
    capital = expected * (1 + load.shock) * load.capital_ratio
    loss, _ = draws(spec, years, SEED + 1)  # not the years the price was set on
    ruin, ruin_se = _share(loss > premium * (1 - load.expense) + capital)
    return _row(summary(loss), premium=premium, premium_bp=premium / _volume(spec) * 1e4,
                capital=capital, loss_ratio=float(loss.mean()) / premium,
                ruin=ruin, ruin_se=ruin_se)  # fmt: skip


def wrong_prior(scale: float) -> Row:
    """A prior three times too low or too high: first with a price that never learns, then
    with the real pricing code learning from each customer's own payments."""
    years, people = int(20_000 * scale), max(20, int(300 * scale))
    factors = {"a_third": 1 / 3, "right": 1.0, "three_times": 3.0}
    fixed = {
        name: _ruin(replace(NOTE, rate=NOTE.rate * f), NOTE, years) for name, f in factors.items()
    }
    learning = [
        _learn(name, f, days, people) for name, f in factors.items() for days in (0.0, 30.0)
    ]
    return {
        "spec": asdict(NOTE),
        "fixed_price": fixed,
        "learning": {
            "customers": people,
            "payments_per_year": NOTE.payments,
            "priors": [asdict(p) for p in DEFAULT_PRIORS],
            "rows": learning,
            "comment": "loss_ratio is the expected covered loss at the true rate over the price, "
                       "with no shared faults. At the right prior it sits below 1 - expense "
                       "because of the loads. With a 30 day reporting delay, payments count as "
                       "clean at once and losses only when reported.",
        },
    }  # fmt: skip


def _learn(name: str, factor: float, delay_days: float, people: int) -> Row:
    """Price payments in steps of 100 for a year, each time on what is known by then."""
    step, amount = 100, round(100 * math.exp(NOTE.mu + NOTE.sigma**2 / 2))
    terms = Terms()
    rates = np.array([p.rate * factor for p in DEFAULT_PRIORS])
    pays = [terms.covered(amount * p.loss_share_bp // 10_000) for p in DEFAULT_PRIORS]
    truth = float(rates @ np.array(pays))

    @cache
    def charge(seen: int, lost: tuple[int, ...]) -> float:
        known = Evidence(live=Count(seen, dict(zip(PERILS, lost, strict=True))))
        view = BookView("c", "v", "enforce", DEFAULT_PRIORS, DEFAULT_LOADS, terms, known)
        return price(amount, view, terms.covered(amount))[0].total / 1e6

    rng = np.random.default_rng(SEED)
    steps = NOTE.payments // step
    charged = np.zeros((people, steps))
    for i in range(people):
        known = np.zeros((steps + 1, len(PERILS)), dtype=np.int64)
        for j, count in enumerate(rng.poisson(rates * NOTE.payments)):
            paid = rng.random(count) * NOTE.payments
            told = paid + rng.exponential(delay_days * NOTE.payments / YEAR, count)
            at = np.ceil(told / step).astype(np.int64)
            np.add.at(known[:, j], at[at <= steps], 1)
        known = known.cumsum(axis=0)
        charged[i] = [charge(t * step, tuple(known[t].tolist())) for t in range(steps)]
    windows = {"first_500": (0, 5), "500_to_5000": (5, 50), "5000_to_20000": (50, steps)}
    row: Row = {"prior_is_off_by": name, "true_over_prior": factor, "delay_days": delay_days}
    for label, (a, b) in windows.items():
        each = charged[:, a:b].mean(axis=1)
        ratio = truth / float(each.mean())
        row[label] = {"price_bp": float(each.mean()) / amount * 1e4, "loss_ratio": ratio,
                      "loss_ratio_se": ratio * float(each.std(ddof=1) / each.mean())
                      / math.sqrt(people)}  # fmt: skip
    return row


def selection(scale: float) -> Row:
    """One price for all, and only customers who think they are risky buy."""
    years = int(20_000 * scale)
    rows = [
        {"joins": joins, "noise": noise, **_ruin(replace(NOTE, joins=joins, noise=noise), NOTE,
                                                 years)}
        for joins, noise in [(1.0, 0.0), *((j, s) for j in (0.5, 0.2) for s in (0, 0.5, 1, 2, 100))]
    ]  # fmt: skip
    return {"spec": asdict(NOTE), "rows": rows,
            "comment": "noise is the error in a customer's own estimate; at 100 they know "
                       "nothing. Capital is scaled by volume, so a smaller book is also less "
                       "spread out: compare with the noise 100 row, not with joins 1."}  # fmt: skip


# --- the alarm race -------------------------------------------------------------------------

Events = tuple[Floats, Floats]  # for each lost payment: number in the stream, number at report


def _events(rng: np.random.Generator, per_day: float, clean_days: float, bad_days: float,
            multiple: float, p0: float, delay: str, days: float) -> Events:  # fmt: skip
    """Lost payments in order of report. Each report is placed by how many payments had been
    made by then."""
    before = rng.random(rng.poisson(per_day * clean_days * p0)) * clean_days
    after = clean_days + rng.random(rng.poisson(per_day * bad_days * p0 * multiple)) * bad_days
    paid = np.concatenate([before, after])
    wait = rng.exponential(days, paid.size) if delay == "exponential" else np.full(paid.size, days)
    told = paid + wait
    order = np.argsort(told)
    return np.floor(paid[order] * per_day), np.floor(told[order] * per_day) + 1


def _path(method: str, events: Events, p0: float, p1: float,
          block: int = BLOCK, enough: float = math.inf) -> Floats:  # fmt: skip
    """The log of the score just after each report. `restarts` is what `Watch` computes, and
    stops soon after passing `enough`, since nothing later matters."""
    paid, seen = events
    loss = math.log(p1 / p0) - math.log1p(-p1) + math.log1p(-p0)
    clean = math.log1p(-p1) - math.log1p(-p0)
    line = np.arange(1, seen.size + 1) * loss + seen * clean
    if method == "one_score":
        return line
    if method == "cusum":  # measured from its lowest point, which is always just before a loss
        return line - np.minimum(np.minimum.accumulate(line - loss), 0.0)
    out = []
    begun = np.floor((seen - 1) / block) + 1
    old: Floats = np.zeros(1)
    for a in range(0, seen.size, 200):
        b = min(a + 200, seen.size)
        k = np.arange(int(begun[b - 1]))[:, None]
        hits = np.cumsum(paid[None, a:b] >= k * block, axis=1).astype(np.float64)
        hits += np.append(old, np.zeros(k.size - old.size) if k.size > old.size else [])[:, None]
        old = hits[:, -1]
        logs = np.minimum(hits * loss + (seen[None, a:b] - k * block) * clean, 600.0)
        weight = np.where(k < begun[None, a:b], 1 / ((k + 1) * (k + 2)), 0.0)
        out.append(np.log((np.exp(logs) * weight).sum(axis=0) + 1 / (begun[a:b] + 1)))
        if out[-1].max() >= enough:
            break
    return np.concatenate(out) if out else line


def _review(events: Events, per_day: float, days: float, p0: float, phase: float) -> float:
    """The payment count at the first 30 day review that finds too many losses reported since
    the last one: more than 99% of months would show at p0."""
    month = 30 * per_day
    level, chance, limit = month * p0, 0.0, 0
    term = math.exp(-level)
    while (chance := chance + term) < 0.99:
        limit += 1
        term *= level / limit
    edges = np.arange(phase * month, days * per_day + 1, month)
    counts = np.histogram(events[1], edges)[0]
    found = np.nonzero(counts > limit)[0]
    return float(edges[found[0] + 1]) if found.size else math.inf


def _first(path: Floats, seen: Floats, level: float) -> float:
    found = np.nonzero(path >= level)[0]
    return float(seen[found[0]]) if found.size else math.inf


def alarm_race(scale: float) -> Row:
    """A fault starts after about 195 clean days. How long until cover stops, and what did it
    cost? Against: one score never restarted, CUSUM and a review every 30 days."""
    runs, null_runs = int(500 * scale), int(2_000 * scale)
    watch = Watch()
    p0, p1, alpha = watch.p0, watch.p1, watch.alpha
    sizes = np.random.default_rng(SEED).lognormal(NOTE.mu, NOTE.sigma, 1_000_000)
    each = float(np.minimum(sizes, 1_000).mean()) * 0.8  # dollars covered per lost payment
    flow = {"one_version": NOTE.customers * NOTE.payments / YEAR,
            "one_customer": NOTE.payments / YEAR}  # fmt: skip
    shipped = {"one_version": (1, "the first version seen"),
               "one_customer": (25, "the 25th customer seen")}  # fmt: skip
    bad_days = 180.0
    cusum_level: dict[str, float] = {}
    false_alarms: list[Row] = []
    races: list[Row] = []
    steady: list[Row] = []

    for stream, per_day in flow.items():
        level = -math.log(alpha)
        split = -math.log(alpha / 2 * 6 / (math.pi * shipped[stream][0]) ** 2)
        for days in (0.0, 7.0, 60.0):
            rng = np.random.default_rng([SEED, int(days), int(per_day)])
            top: dict[str, list[float]] = {"one_score": [], "restarts": [], "cusum": []}
            reviews = []
            for _ in range(null_runs):
                events = _events(rng, per_day, YEAR, 0, 1, p0, "exponential", days)
                events = (events[0][events[1] <= YEAR * per_day],
                          events[1][events[1] <= YEAR * per_day])  # fmt: skip
                for method, values in top.items():
                    values.append(float(_path(method, events, p0, p1).max(initial=-math.inf)))
                reviews.append(_review(events, per_day, YEAR, p0, rng.random()) < math.inf)
            if days == 0:
                cusum_level[stream] = float(np.quantile(top["cusum"], 1 - alpha))
            levels = {"one_score": level, "restarts": level, "cusum": cusum_level[stream]}
            row: Row = {"stream": stream, "delay_days": days, "runs": null_runs}
            for method, values in top.items():
                row[method], row[f"{method}_se"] = _share(np.array(values) >= levels[method])
            row["restarts_as_shipped"], _ = _share(np.array(top["restarts"]) >= split)
            row["review_30_days"], row["review_30_days_se"] = _share(np.array(reviews))
            false_alarms.append(row)

        # A steady rate from the first day, with no delay. The default priors add up to 10 bp.
        for rate in (1e-3, 2e-3, 5e-3, 1e-2):
            rng = np.random.default_rng([SEED, round(rate * 1e5), int(per_day)])
            found = []
            for _ in range(runs):
                events = _events(rng, per_day, YEAR, 0, 1, rate, "none", 0)
                path = _path("restarts", events, p0, p1, enough=split)
                found.append(_first(path, events[1], split) / per_day)
            days_to = np.array(found)
            share, se = _share(days_to < math.inf)
            steady.append({"stream": stream, "rate": rate, "runs": runs, "alarm_in_a_year": share,
                           "alarm_in_a_year_se": se, "days_median": float(np.median(days_to))
                           if share > 0.5 else None})  # fmt: skip

        for multiple in (20.0, 100.0):
            for shape, days in (("none", 0.0), ("exponential", 7.0), ("fixed", 7.0),
                                ("exponential", 60.0), ("fixed", 60.0)):  # fmt: skip
                rng = np.random.default_rng([SEED, int(days), int(multiple), int(per_day)])
                early: dict[str, int] = {}
                stops: dict[str, list[float]] = {}
                lost: dict[str, list[float]] = {}
                for _ in range(runs):
                    clean_days = 180 + 30 * rng.random()
                    events = _events(rng, per_day, clean_days, bad_days, multiple, p0, shape, days)
                    fault, seen = clean_days * per_day, events[1]
                    blocks = {f"restarts_every_{b}": _path("restarts", events, p0, p1, b, level)
                              for b in (200, 5_000)}  # fmt: skip
                    path = _path("restarts", events, p0, p1, enough=split)
                    at = {
                        "restarts": _first(path, seen, level),
                        "restarts_as_shipped": _first(path, seen, split),
                        "one_score": _first(_path("one_score", events, p0, p1), seen, level),
                        "cusum": _first(_path("cusum", events, p0, p1), seen, cusum_level[stream]),
                        "review_30_days": _review(events, per_day, clean_days + bad_days, p0, 0.0),
                        **{name: _first(p, seen, level) for name, p in blocks.items()},
                    }
                    for name, when in at.items():
                        early[name] = early.get(name, 0) + (when < fault)
                        if when < fault:  # a false alarm must not count as a quick stop
                            continue
                        end = min(when, fault + bad_days * per_day)
                        stops.setdefault(name, []).append((end - fault) / per_day)
                        hit = (events[0] >= fault) & (events[0] < end)
                        lost.setdefault(name, []).append(float(hit.sum()) * each)
                for name, gone in stops.items():
                    d, money = np.array(gone), np.array(lost[name])
                    races.append({
                        "stream": stream, "multiple": multiple, "delay": shape,
                        "delay_days": days, "method": name, "runs": d.size,
                        "alarmed_before_fault": early[name] / runs,
                        "days_mean": float(d.mean()),
                        "days_mean_se": float(d.std(ddof=1)) / math.sqrt(d.size),
                        "days_median": float(np.median(d)), "days_p90": float(np.quantile(d, 0.9)),
                        "never_stopped": float((d >= bad_days).mean()),
                        "dollars_mean": float(money.mean()),
                        "dollars_se": float(money.std(ddof=1)) / math.sqrt(d.size),
                    })  # fmt: skip
        print(f"  {stream} done", flush=True)

    years = int(20_000 * scale)
    book = []
    for r in races:
        if r["stream"] == "one_version" and r["method"] in ("restarts_as_shipped",
                                                            "review_30_days"):  # fmt: skip
            s = Shock(multiple=r["multiple"], stop_after_days=r["days_mean"])
            book.append(_row(simulate(replace(NOTE, shock=s), years, SEED), **asdict(s),
                             method=r["method"], delay=r["delay"],
                             delay_days=r["delay_days"]))  # fmt: skip
    return {
        "settings": {"p0": p0, "p1": p1, "alpha": alpha, "block": BLOCK,
                     "payments_per_day": flow, "fault_lasts_days_unless_stopped": bad_days,
                     "covered_dollars_per_loss": each, "cusum_log_level": cusum_level,
                     "as_shipped": {k: v[1] for k, v in shipped.items()}},
        "false_alarms_in_a_year_at_p0": false_alarms,
        "steady_rates_as_shipped": steady,
        "races": races,
        "book_if_stopped_after_the_mean_time": book,
        "comment": "one_score, restarts and cusum each get the whole 1% for one stream; cusum's "
                   "level is the simulated 99% point of a clean year with no delay, so it "
                   "carries no bound beyond that. Runs where a method raised an alarm before "
                   "the fault are left out of its averages and counted beside them. "
                   "restarts_as_shipped uses the share of alpha that Watch gives the stream. The "
                   "review uses a 1% test every month.",
    }  # fmt: skip


# --- thresholds ------------------------------------------------------------------------------


def thresholds(scale: float) -> Row:
    """Scores are uniform and a payment at score u is bad with chance 0.05 u^4, so approving
    up to a cut c lets through 0.01 c^5 bad payments per submission: known exactly."""
    sets = int(4_000 * scale)
    alpha = 1e-3
    rng = np.random.default_rng(SEED)
    rules: dict[str, Callable[[Floats, npt.NDArray[np.bool_]], Threshold]] = {
        "plug_in": lambda u, bad: _plug_in(u, bad, alpha),
        "conformal": lambda u, bad: conformal(u, bad, alpha),
        "learn_then_test": lambda u, bad: learn_then_test(u, bad, alpha),
    }
    rows = []
    for n in (500, 2_000, 5_000, 20_000):
        cuts: dict[str, list[float]] = {name: [] for name in rules}
        for _ in range(sets):
            u = rng.random(n)
            bad = rng.random(n) < 0.05 * u**4
            for name, rule in rules.items():
                found = rule(u, bad)
                cuts[name].append(0.0 if found.cut is None else found.cut)
        for name, values in cuts.items():
            c = np.array(values)
            risk = 0.01 * c**5
            over, over_se = _share(risk > alpha)
            # The attacker sees the cut and makes 0.5% of payments score just below it.
            attacked = 0.995 * risk + 0.005 * (c > 0)
            rows.append({
                "rule": name, "n": n, "sets": sets, "refused": float((c == 0).mean()),
                "approved_mean": float(c.mean()), "risk_bp": float(risk.mean()) * 1e4,
                "risk_bp_se": float(risk.std(ddof=1)) / math.sqrt(sets) * 1e4,
                "share_of_cuts_over_alpha": over, "share_of_cuts_over_alpha_se": over_se,
                "risk_bp_under_attack": float(attacked.mean()) * 1e4,
            })  # fmt: skip
    return {"alpha": alpha, "delta": 0.05, "rows": rows}


def _plug_in(u: Floats, bad: npt.NDArray[np.bool_], alpha: float) -> Threshold:
    """What people do without the correction: the highest cut whose observed rate is alpha."""
    worst = np.sort(u[bad])
    allowed = math.floor(alpha * u.size + 1e-9)
    fits = u[u < worst[allowed]] if allowed < worst.size else u
    return Threshold(float(fits.max()) if fits.size else None, u.size, 0, alpha, "ok")


EXPERIMENTS: dict[str, Callable[[float], Row]] = {
    f.__name__: f
    for f in (worked_case, caps, shock, correlation, wrong_prior, selection, alarm_race, thresholds)
}


def run(name: str, scale: float = 1.0, out: Path = OUT) -> Path:
    body = {"experiment": name, "simulated": True, "notice": NOTICE, "seed": SEED,
            "scale": scale, **EXPERIMENTS[name](scale)}  # fmt: skip
    out.mkdir(parents=True, exist_ok=True)
    path = out / f"{name}.json"
    path.write_text(json.dumps(_short(body), indent=1) + "\n")
    return path


def _short(x: Any) -> Any:
    """Five figures are more than any of these simulations can support."""
    if isinstance(x, dict):
        return {k: _short(v) for k, v in x.items()}
    if isinstance(x, list | tuple):
        return [_short(v) for v in x]
    return float(f"{x:.5g}") if isinstance(x, float) else x


def main(argv: list[str] | None = None) -> None:
    parser = argparse.ArgumentParser(description="Simulated experiments for the cover paper.")
    parser.add_argument("name", choices=[*EXPERIMENTS, "all"])
    parser.add_argument("--scale", type=float, default=1.0, help="0.1 is a tenth of the size")
    parser.add_argument("--out", type=Path, default=OUT)
    args = parser.parse_args(argv)
    if not 0.05 <= args.scale <= 10:
        parser.error("--scale must lie between 0.05 and 10")
    for name in EXPERIMENTS if args.name == "all" else [args.name]:
        print(f"{name} ...", flush=True)
        print(f"  wrote {run(name, args.scale, args.out)}", flush=True)


if __name__ == "__main__":
    main()
