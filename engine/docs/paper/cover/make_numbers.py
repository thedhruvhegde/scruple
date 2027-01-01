"""Every measured number, table row and curve in cover.tex, made from the files in results/cover
and data/extra.json.

    python docs/paper/cover/make_numbers.py          write generated/
    python docs/paper/cover/make_numbers.py --check  fail if generated/ is out of date

`\\val{key}` in the paper prints one value from generated/numbers.tex. An unknown key stops LaTeX.
"""

from __future__ import annotations

import json
import math
import sys
from collections.abc import Sequence
from pathlib import Path
from typing import Any

HERE = Path(__file__).resolve().parent
DATA = HERE.parents[2] / "results" / "cover"
OUT = HERE / "generated"

V: dict[str, str] = {}
FILES: dict[str, str] = {}


def load(name: str) -> Any:
    return json.loads((DATA / f"{name}.json").read_text())


EXTRA = json.loads((HERE / "data" / "extra.json").read_text())


def num(x: float, digits: int = 0) -> str:
    return f"{x:,.{digits}f}".replace(",", "{,}")


def put(key: str, x: float | str, digits: int = 0) -> None:
    if key in V:
        raise ValueError(f"{key} set twice")
    V[key] = x if isinstance(x, str) else num(x, digits)


def usd(x: float, near: int = 1) -> str:
    return "\\$" + num(round(x / near) * near)


def with_se(x: float, se: float, digits: int = 0) -> str:
    return f"{num(x, digits)} ({num(se, digits)})"


def pct(x: float, digits: int = 1) -> str:
    return f"{100 * x:.{digits}f}\\%"


def share(x: float, se: float) -> str:
    """A zero count is "none", never 0%: the text gives its upper bound."""
    return f"{pct(x, 2)} ({100 * se:.2f})" if x else "none"


def rows(name: str, body: list[list[str]]) -> None:
    FILES[f"{name}.tex"] = "".join(" & ".join(r) + " \\\\\n" for r in body)


def curve(style: str, points: Sequence[tuple[float, float]], label: str = "") -> str:
    at = " ".join(f"({x:.6g},{y:.6g})" for x, y in points)
    return f"\\addplot[{style}] coordinates {{{at}}}{label};\n"


# --- the price ---------------------------------------------------------------------------------


def prices() -> None:
    d = EXTRA["prices"]
    for k, x in d["parts_bp"].items():
        put(f"part.{k}", x, 1)
    at = {(round(r["times_rate"], 2), r["worth"], r["clean"]): r for r in d["rows"]}
    for (f, worth, n), r in at.items():
        if n in (0, 288, 1_000, 3_000, 100_000):
            put(f"bp.{f:g}.{worth}.{n}", r["bp"], 1 if r["bp"] >= 1 else 2)
            put(f"el.{f:g}.{worth}.{n}", r["expected_bp"], 2)
    counts = sorted({n for _, _, n in at if n >= 10 and n not in (288, 3_000)})
    for name, lines in {
        "fig_rate": [(0.33, 500, "low"), (1.0, 500, "mid"), (3.0, 500, "high")],
        "fig_worth": [(1.0, 100, "low"), (1.0, 500, "mid"), (1.0, 2_000, "high")],
    }.items():
        FILES[f"{name}.tex"] = "".join(
            curve(style, [(n, at[f, w, n]["bp"]) for n in counts]) for f, w, style in lines
        )
    for n, x in d["reach"].items():
        put(f"reach.{n}", pct(x, 0))
    for k, x in EXTRA["size_game"].items():
        put(f"game.{k.replace('_', '.')}", x, 1 if x >= 1 else 2)
    put("none.years", 100 * (1 - 0.05 ** (1 / EXTRA["years"])), 3)
    for n in (288, 3_000, 30_000):
        put(f"zero.{n}", 1e4 * (1 - 0.05 ** (1 / n)), 1 if n < 10_000 else 2)


def transfer() -> None:
    d = EXTRA["transfer"]
    put("t.tenth", d["t_for_a_tenth"], 2)
    put("t.tenth.factor", math.exp(d["t_for_a_tenth"]), 1)
    put("sd.short", d["sd_short_at_a_tenth"], 1)
    body: dict[float, list[str]] = {}
    for r in d["scaled"]:
        body.setdefault(r["t"], [f"{r['t']:g}", f"{math.exp(r['t']):.1f}"]).append(
            f"{r['credit_per_run']:.2f}")  # fmt: skip
    limits = {r["t"]: f"{r['limit']:.2f}" for r in d["scaled"]}
    rows("transfer", [[*r, limits[t]] for t, r in body.items()])


# --- the book ----------------------------------------------------------------------------------


def book() -> None:
    w = load("worked_case")
    names = {"no_shock": "No shared fault", "base": "20 times the losses for 14 days",
             "100x": "100 times the losses for 14 days",
             "100x_stopped_after_1_day": "100 times, cover stopped after 1 day"}  # fmt: skip
    rows("worked", [[label, *tail(w["cases"][k])] for k, label in names.items()])
    for k in names:
        put(f"{k}.mean", w["cases"][k]["mean"])
        put(f"{k}.tail", w["cases"][k]["var995"])
    put("tail.ratio", w["cases"]["100x"]["var995"] / w["cases"]["100x_stopped_after_1_day"][
        "var995"], 1)  # fmt: skip
    put("price.dollars", w["price"]["dollars"])
    put("price.bp", w["price"]["bp"], 2)
    put("load.shock", pct(w["loads"]["shock"]))
    put("load.capital", w["loads"]["capital_ratio"], 2)
    shapes = {r["rate_shape"]: r for r in w["by_rate_shape"]}
    put("shape.low", shapes[0.5]["var995"])
    put("shape.same", shapes[1e6]["var995"])

    # the mean without caps, in closed form: lognormal sizes, a limit L and a share kept back
    s = w["spec"]
    mu, sd, top = s["mu"], s["sigma"], s["terms"]["payment_limit_minor"] / 100
    each = math.exp(mu + sd * sd / 2)

    def below(x: float) -> float:
        return 0.5 * (1 + math.erf(x / math.sqrt(2)))

    z = (math.log(top) - mu) / sd
    paid = (each * below(z - sd) + top * (1 - below(z))) * (1 - s["terms"]["coinsurance_bp"] / 1e4)
    plain = s["customers"] * s["payments"] * s["rate"] * paid
    put("volume", s["customers"] * s["payments"] * each / 1e6, 1)
    put("mean.payment", each, 2)
    c = load("caps")
    for multiple in (20, 100):
        exact = plain * (1 + 0.2 * (multiple - 1) * 14 / 365)
        got = next(r for r in c["rows"] if r["limit"] == "customer_cap_minor"
                   and r["value"] == 10**12 and r["multiple"] == multiple)  # fmt: skip
        if abs(got["mean"] - exact) > 3 * got["mean_se"]:
            raise ValueError("the simulator disagrees with the closed form")
        put(f"exact.{multiple}", exact)
        put(f"nocap.{multiple}", got["mean"])
        put(f"nocap.{multiple}.se", got["mean_se"])

    labels = {
        ("payment_limit_minor", 10_000): "Payment limit \\$100",
        ("customer_cap_minor", 100_000): "Customer cap \\$1{,}000",
        ("customer_cap_minor", 250_000): "Customer cap \\$2{,}500",
        ("customer_cap_minor", 10**12): "No customer cap",
        ("version_cap_minor", 10_000_000): "Version cap \\$100{,}000",
        ("version_cap_minor", 5_000_000): "Version cap \\$50{,}000",
        ("coinsurance_bp", 5_000): "Customer bears 50\\%",
        ("deductible_minor", 10_000): "Deductible \\$100",
    }
    by = {(r["limit"], r["value"]): r for r in c["rows"] if r["multiple"] == 100}
    body = [["As in Table~\\ref{tab:worked}", *tail(by["payment_limit_minor", 100_000]), "never"]]
    for term, label in labels.items():
        out = by[term]["ran_out"]
        body.append([label, *tail(by[term]), pct(out) if out else "never"])
    rows("caps", body)
    put("default.ranout", pct(c["default_terms"]["ran_out"]))
    put("default.ranout.calm", pct(EXTRA["cap_without_fault"]))

    versions = load("correlation")["rows"]
    out = ""
    for multiple, style in ((20, "mid"), (100, "high")):
        some = [r for r in versions if r["multiple"] == multiple]
        out += curve(style, [(r["versions"], r["var995"] / 1e3) for r in some])
        for r in (some[0], some[-1]):
            put(f"v{r['versions']}.{multiple}.tail", r["var995"])
            put(f"v{r['versions']}.{multiple}.bp", r["price_bp"], 1)
            put(f"v{r['versions']}.{multiple}.mean", r["mean"])
    FILES["fig_versions.tex"] = out


def tail(r: dict[str, Any]) -> list[str]:
    top = with_se(r["var995"], r["var995_se"]) if r["var995_se"] else num(r["var995"]) + " (cap)"
    return [with_se(r["mean"], r["mean_se"]), top]


# --- the alarm ---------------------------------------------------------------------------------

# From alarm_race.json, and from simple_reviews in extra.json for the plain counts.
METHODS = {"restarts_as_shipped": ("Restarted score", "shipped"), "cusum": ("CUSUM", "cusum"),
           "review_1": ("Daily count", "daily"), "review_7": ("Weekly count", ""),
           "review_30": ("30 day count", "review"),
           "one_score": ("One score", "single")}  # fmt: skip


def alarm() -> None:
    d = load("alarm_race")
    plain = EXTRA["simple_reviews"]
    false = {(r["delay_days"], m): r[m] for r in d["false_alarms_in_a_year_at_p0"]
             if r["stream"] == "one_version" for m in METHODS if m in r}  # fmt: skip
    false |= {(r["delay_days"], r["method"]): r["share"] for r in plain["false"]}
    rows("false", [[label, *(pct(x, 2) if x else "none" for x in
                             (false[late, m] for late in (0.0, 7.0, 60.0)))]
                   for m, (label, _) in METHODS.items()])  # fmt: skip
    put("false.runs", d["false_alarms_in_a_year_at_p0"][0]["runs"])
    race = {(r["multiple"], r["delay"], r["delay_days"], r["method"]): r
            for r in d["races"] if r["stream"] == "one_version"}  # fmt: skip
    for r in plain["races"]:
        race[r["multiple"], "exponential" if r["delay_days"] else "none", r["delay_days"],
             r["method"]] = r  # fmt: skip
    for multiple in (20.0, 100.0):
        out = ""
        for m, (_, style) in METHODS.items():
            points = []
            for i, days in enumerate((0.0, 7.0, 60.0)):
                r = race[multiple, "exponential" if days else "none", days, m]
                points.append((i, r["days_mean"]))
                key = f"{multiple:g}.{days:g}.{m.removesuffix('_as_shipped')}"
                put(f"days.{key}", r["days_mean"], 2 if r["days_mean"] < 1 else 1)
                if "dollars_mean" in r:
                    put(f"lost.{key}", usd(r["dollars_mean"], 100))
            if style:
                out += curve(style, points)
        FILES[f"fig_race{multiple:g}.tex"] = out
    put("days.fixed60", race[20.0, "fixed", 60.0, "restarts_as_shipped"]["days_mean"], 1)
    shown = [r for k, r in race.items() if k[1] != "fixed" and k[3] in METHODS]
    put("runs.early", pct(1 - min(r["runs"] for r in shown) / 500))
    for r in d["races"]:
        if (r["stream"], r["method"], r["delay"]) == (
            "one_customer",
            "restarts_as_shipped",
            "none",
        ):
            put(f"customer.days.{r['multiple']:g}", r["days_mean"], 1)
    steady = {(r["stream"], r["rate"]): r for r in d["steady_rates_as_shipped"]}
    put("steady.version", pct(steady["one_version", 1e-3]["alarm_in_a_year"]))
    stops = {(r["multiple"], r["delay_days"], r["method"]): r for r in EXTRA["measured_stop"]}
    body = []
    for late, label in ((0.0, "Reported at once"), (7.0, "7 days late on average"),
                        (60.0, "60 days late on average")):  # fmt: skip
        cells = [label]
        for multiple in (20.0, 100.0):
            for m in ("alarm", "review_1"):
                r = stops[multiple, late, m]
                cells.append(with_se(r["var995"], r["var995_se"]))
                put(f"stop.{multiple:g}.{late:g}.{m}", r["var995"])
        body.append(cells)
    for multiple in (20.0, 100.0):
        r = stops[multiple, None, None]
        put(f"stop.{multiple:g}.never", with_se(r["var995"], r["var995_se"]))
    rows("stop", body)


# --- where it fails ------------------------------------------------------------------------------


def wrong() -> None:
    d = load("wrong_prior")
    body = []
    for k, label in (("a_third", "A third of the rate assumed"), ("right", "As assumed"),
                     ("three_times", "Three times the rate assumed")):  # fmt: skip
        r = d["fixed_price"][k]
        put(f"fixed.{k}.ratio", r["loss_ratio"], 2)
        put(f"fixed.{k}.ruin", pct(r["ruin"]))
        cells = [label, f"{r['loss_ratio']:.2f}", share(r["ruin"], r["ruin_se"])]
        for days in (0.0, 30.0):
            learn = next(x for x in d["learning"]["rows"]
                         if x["prior_is_off_by"] == k and x["delay_days"] == days)  # fmt: skip
            for window in ("first_500", "500_to_5000", "5000_to_20000"):
                cells.append(f"{learn[window]['loss_ratio']:.2f}")
                put(f"learn.{k}.{days:g}.{window.split('_')[0]}", learn[window]["loss_ratio"], 2)
                put(f"learnbp.{k}.{days:g}.{window.split('_')[0]}", learn[window]["price_bp"], 1)
        body.append(cells)
    rows("wrong", body)
    put("learn.people", d["learning"]["customers"])
    for k, x in EXTRA["never_learns"].items():
        put(f"never.{k}", x, 2)
    names = {"none": "no fault", "20x": "20 times", "100x": "100 times"}
    body = []
    for k, r in EXTRA["wrong_shock"].items():
        _, priced, _, lived = k.split("_")
        body.append([names[priced].capitalize(), names[lived].capitalize(),
                     f"{r['premium_bp']:.2f}", num(r["capital"]), f"{r['loss_ratio']:.2f}",
                     share(r["ruin"], r["ruin_se"])])  # fmt: skip
        put(f"shock.{priced}.{lived}", pct(r["ruin"]))
        put(f"shock.{priced}.{lived}.ratio", r["loss_ratio"], 2)
        put(f"shock.{priced}.{lived}.bp", r["premium_bp"], 1)
    rows("wrongshock", body)
    body = []
    for r in load("selection")["rows"]:
        noise = {0: "exactly", 100: "nothing"}.get(r["noise"], f"error {r['noise']:g}")
        if r["joins"] == 1:
            noise = "everyone buys"
        body.append([pct(r["joins"], 0), noise, f"{r['loss_ratio']:.2f}",
                     share(r["ruin"], r["ruin_se"])])  # fmt: skip
        put(f"sel.{r['joins']:g}.{r['noise']:g}.ratio", r["loss_ratio"], 2)
        put(f"sel.{r['joins']:g}.{r['noise']:g}.ruin", pct(r["ruin"]))
    rows("selection", [r for r in body if r[1] not in ("error 0.5", "error 2")])


def attack() -> None:
    d = EXTRA["attacker"]
    by: dict[int, list[dict[str, Any]]] = {}
    for r in d["rows"]:
        by.setdefault(r["order"], []).append(r)
        put(f"attack.{r['order']}.{r['payments']}", r["losses"])
    FILES["fig_attack.tex"] = "".join(
        curve(style, [(r["payments"], r["losses"]) for r in by[order]])
        for order, style in ((1, "low"), (25, "mid"), (1_000, "high"))
    )
    for order, n in d["capped_at"].items():
        put(f"attack.capped.{order}", n)
    for k in ("first", "last", "all"):
        x = d[f"learned_price_{k}"]
        put(f"attack.fee.{k}", x, 0 if x > 10 else 2)
    put("attack.each", d["dollars_per_loss"])
    put("attack.cap", d["customer_cap"])
    put("attack.cap.losses", math.ceil(d["customer_cap"] / d["dollars_per_loss"]))
    put("attack.premium", d["premium_per_customer"])
    put("attack.accounts", math.ceil(d["version_cap"] / d["customer_cap"]))
    t = load("thresholds")
    names = {"plug_in": "No correction", "conformal": "Conformal",
             "learn_then_test": "Learn then Test"}  # fmt: skip
    body = []
    for r in t["rows"]:
        cells = [num(r["n"]), names[r["rule"]]]
        if r["refused"] == 1:
            cells += ["refuses", "--", "--", "--"]
        elif r["refused"]:
            raise ValueError("a rule refused some sets and not others")
        else:
            cells += [
                pct(r["approved_mean"], 0),
                f"{r['risk_bp']:.1f} ({r['risk_bp_se']:.2f})",
                pct(r["share_of_cuts_over_alpha"], 0),
                f"{r['risk_bp_under_attack']:.0f}",
            ]
        # with 500 payments both rules refuse; the text says how many each needs
        put(f"cut.{r['rule'].split('_')[0]}.{r['n']}", r["risk_bp"], 1)
        put(f"over.{r['rule'].split('_')[0]}.{r['n']}", pct(r["share_of_cuts_over_alpha"], 0))
        put(f"bad.{r['rule'].split('_')[0]}.{r['n']}", r["risk_bp_under_attack"])
        body.append(cells)
    rows("thresholds", [r for r in body if r[0] in ("2{,}000", "20{,}000")])
    put("cut.sets", t["rows"][0]["sets"])
    put("ltt.need", math.ceil(math.log(t["delta"]) / math.log1p(-t["alpha"])))


def main() -> int:
    for f in (prices, transfer, book, alarm, wrong, attack):
        f()
    FILES["numbers.tex"] = "".join(
        f"\\expandafter\\def\\csname val@{k}\\endcsname{{{v}}}\n" for k, v in V.items()
    )
    if "--check" in sys.argv[1:]:
        stale = [n for n, text in FILES.items()
                 if not (OUT / n).exists() or (OUT / n).read_text() != text]  # fmt: skip
        print(f"out of date: {', '.join(stale)}" if stale else "generated/ is up to date")
        return bool(stale)
    OUT.mkdir(exist_ok=True)
    for name, text in FILES.items():
        (OUT / name).write_text(text)
    print(f"wrote {len(FILES)} files, {len(V)} values")
    return 0


if __name__ == "__main__":
    sys.exit(main())
