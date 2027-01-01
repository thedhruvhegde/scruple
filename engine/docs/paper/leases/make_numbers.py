"""Every measured number, table row and curve in leases.tex, made from the files in data/.

    python docs/paper/leases/make_numbers.py          write generated/
    python docs/paper/leases/make_numbers.py --check  fail if generated/ is out of date

`\\val{key}` in the paper prints one value from generated/numbers.tex. An unknown key stops LaTeX.
"""

from __future__ import annotations

import json
import sys
from collections import Counter, defaultdict
from pathlib import Path
from statistics import median
from typing import Any

HERE = Path(__file__).resolve().parent
OUT = HERE / "generated"
V: dict[str, str] = {}
FILES: dict[str, str] = {}


def load(name: str) -> Any:
    return json.loads((HERE / "data" / f"{name}.json").read_text())


def num(x: float, digits: int = 0) -> str:
    return f"{x:,.{digits}f}".replace(",", "{,}")


def us(x: float) -> str:
    """Microseconds, to about two or three figures."""
    return num(x, 1 if x < 100 else 0) if x < 1_000 else num(round(x, -1))


def put(key: str, x: float | str, digits: int = 0) -> None:
    if key in V:
        raise ValueError(f"{key} set twice")
    V[key] = x if isinstance(x, str) else num(x, digits)


def pct(x: float, digits: int = 1) -> str:
    return f"{100 * x:.{digits}f}\\%"


def rows(name: str, body: list[list[str]]) -> None:
    FILES[f"{name}.tex"] = "".join(" & ".join(r) + " \\\\\n" for r in body)


def curve(style: str, points: list[tuple[float, float]]) -> str:
    at = " ".join(f"({x:.6g},{y:.6g})" for x, y in points)
    return f"\\addplot[{style}] coordinates {{{at}}};\n"


METHODS = {
    "nothing": "No check", "stale": "Stale total",
    "lease": "Lease", "authorize": "Full decision",
    "sqlite": "SQLite row", "postgres": "PostgreSQL row",
    "http": "Remote check",
}  # fmt: skip
TAILS = ("p50", "p99", "p99.9")


def cases(file: str, prefix: str) -> dict[str, list[Any]]:
    """The three runs of each case, and the load of the machine while they ran."""
    by: dict[str, list[Any]] = defaultdict(list)
    for r in load(file)["runs"]:
        assert r["approved"] == r["n"] or r["case"] in ("lease@100000", "lease_max"), r
        by[r["case"]].append(r)
    assert {len(v) for v in by.values()} == {3}, {k: len(v) for k, v in by.items()}
    loads = [r[k] for v in by.values() for r in v for k in ("load_before", "load_after")]
    put(f"{prefix}.low", min(loads), 1)
    put(f"{prefix}.high", max(loads), 1)
    return by


def cells(runs: list[Any], clock: str) -> list[str]:
    out = []
    for q in TAILS:
        x = [r[clock][q] for r in runs]
        out.append(f"{us(median(x))} {{\\scriptsize({us(min(x))} to {us(max(x))})}}")
    return out


def grouping() -> None:
    by = cases("group", "group")
    lease = by["lease@20000"]
    body = [["Lease", *cells(lease, "from_schedule_us")],
            ["\\quad until on disk", *cells(lease, "until_durable_us")],
            ["Lease, no background thread", *cells(by["alone@20000"], "from_schedule_us")],
            ]  # fmt: skip
    for m, name in (("sqlite", "SQLite"), ("postgres", "PostgreSQL")):
        runs = by[f"{m}_group@20000"]
        body.append([f"{name}, grouped, on disk", *cells(runs, "from_schedule_us")])
        put(f"group.{m}.size", median(r["n"] / r["groups"] for r in runs), 1)
        for rate in (20_000, 100_000):
            x = by[f"{m}_group@{rate}"]
            put(f"group.{m}.{rate}.p50", us(median(r["from_schedule_us"]["p50"] for r in x)))
            put(f"group.{m}.{rate}.p99", us(median(r["from_schedule_us"]["p99"] for r in x)))
            put(f"group.{m}.{rate}.kept", min(r["per_second"] / rate for r in x), 2)
    put("group.lease.p99", us(median(r["from_schedule_us"]["p99"] for r in lease)))
    put("group.alone.p99", us(median(r["from_schedule_us"]["p99"] for r in by["alone@20000"])))
    put("group.disk.p50", us(median(r["until_durable_us"]["p50"] for r in lease)))
    rows("grouped", body)
    bench = load("pgbench")["per_second_by_budgets"]
    for budgets, name in (("1", "one"), ("1000", "many")):
        put(f"bench.{name}", num(round(median(bench[budgets]), -2)))


def timing() -> None:
    by = cases("load", "load")

    for rate, names in ((20_000, ("nothing", "stale", "lease")),
                        (200, ("lease", "authorize", "sqlite", "postgres", "http"))):  # fmt: skip
        body = []
        for m in names:
            case = f"{m}@{rate}"
            body.append([METHODS[m], *cells(by[case], "from_schedule_us"),
                         us(median([r["service_us"]["p99"] for r in by[case]]))])  # fmt: skip
            if m == "lease":
                body.append(["\\quad until on disk", *cells(by[case], "until_durable_us"), ""])
            for clock, short in (("from_schedule_us", "due"), ("service_us", "call"),
                                 ("until_durable_us", "disk")):  # fmt: skip
                for q in (*TAILS, "max"):
                    if clock in by[case][0]:
                        x = [r[clock][q] for r in by[case]]
                        put(f"{m}.{rate}.{short}.{q}", us(median(x)))
                        put(f"{m}.{rate}.{short}.{q}.worst", us(max(x)))
        rows(f"latency{rate}", body)
        put(f"n.{rate}", by[f"lease@{rate}"][0]["n"])
    put("batches", round(median(r["n"] / r["batches"] for r in by["lease@20000"])))

    body = []
    for case, name in (("stale_max", METHODS["stale"]), ("lease_max", METHODS["lease"]),
                       ("sqlite_max", METHODS["sqlite"]),
                       ("postgres_many_max", "PostgreSQL, 8 callers, 1{,}000 budgets"),
                       ("postgres_one_max", "PostgreSQL, 8 callers, one budget"),
                       ("authorize_max", METHODS["authorize"]),
                       ("http_max", "Remote check, 4 callers")):  # fmt: skip
        x = [r["per_second"] * r["approved"] / r["n"] for r in by[case]]
        body.append([name, *(num(round(v, -1)) for v in (median(x), min(x), max(x)))])
        put(f"max.{case[:-4]}", num(round(median(x), -2)))
    rows("fastest", body)
    for key, case in (("refused", "lease@100000"), ("refused.max", "lease_max")):
        put(key, pct(max(1 - r["approved"] / r["n"] for r in by[case])))
    put("disk.100000", num(median(r["until_durable_us"]["p50"] for r in by["lease@100000"]) / 1000))
    for rate in (40_000, 60_000):
        x = by[f"lease@{rate}"]
        put(f"long.{rate}.n", x[0]["n"])
        for q in TAILS:
            put(f"long.{rate}.{q}", num(median(r["until_durable_us"][q] for r in x) / 1000))

    for q in ("p50", "p99"):
        text = ""
        for m in METHODS:
            if m == "stale":
                continue
            points = []
            for case, runs in by.items():
                if case.startswith(f"{m}@"):
                    rate = runs[0]["rate"]
                    kept = all(
                        r["approved"] == r["n"] and r["per_second"] >= 0.97 * rate for r in runs
                    )
                    if kept:
                        points.append((rate, median(r["from_schedule_us"][q] for r in runs)))
            text += curve(m, sorted(points))
            if q == "p50":
                put(f"keeps.{m}", max(p[0] for p in points))
        FILES[f"fig_{q.replace('.', '')}.tex"] = text


def crash() -> None:
    d = load("kill")
    r = d["rows"]
    lost = sorted(x["approved"] - x["on_disk"] for x in r)
    assert min(lost) >= 0
    assert all(x["booked"] >= x["approved"] for x in r)
    put("kill.n", len(r))
    put("kill.lost.median", median(lost))
    put("kill.lost.max", lost[-1])
    put("kill.lost.ms", median(lost) / d["rate"] * 1_000, 1)
    put("kill.lost.maxms", lost[-1] / d["rate"] * 1_000, 1)
    put("kill.limit", r[0]["limit"])
    for given, key in ((False, "blind"), (True, "told")):
        x = [v["booked"] - v["approved"] for v in r if v["rail_total_given"] is given]
        put(f"kill.{key}.n", len(x))
        put(f"kill.{key}.mean", pct(sum(x) / len(x) / r[0]["limit"], 0))
        put(f"kill.{key}.max", pct(max(x) / r[0]["limit"], 0))


NAMES = {
    "nothing removed": "Nothing (the real code)",
    "rail delay": "Settled spending dated without the rail's delay",
    "reclaim waits": "No wait before a lease is reclaimed",
    "whole lease": "Lost lease booked as nothing spent",
    "rounding": "Books one minor unit too little",
    "revocation": "Holders are not told of a revocation",
}


def simulation() -> None:
    runs = [load(n) for n in ("million", "million_4242", "million_777")]
    tally: Counter[str] = sum((Counter(r["tally"]) for r in runs), Counter())
    assert all(r["done"] and not r["broken"] for r in runs)
    put("sim.runs", len(runs))
    put("sim.worlds", sum(r["worlds"] for r in runs))
    for key, name in (("approved", "approved"), ("attempted", "attempted"), ("crash", "crash"),
                      ("clone", "clone"), ("revoke", "revoke"), ("restart", "restart"),
                      ("repeat", "repeated ids"), ("grants", "grants"), ("refills", "refills"),
                      ("after", "approved after a revocation"),
                      ("idem", "second charge stopped by the rail's idempotency key")):  # fmt: skip
        put(f"sim.{key}", tally[name])
    put("sim.lost", sum(n for k, n in tally.items() if k.startswith("lost:")))
    put("sim.clonesuse", pct(max(r["worst_use"]["clones"] for r in runs), 0))
    found = load("planted")["found"]
    rows("planted", [[NAMES[k], f"{v['broken']} of {v['worlds']}"] for k, v in found.items()])
    assert found["nothing removed"]["broken"] == 0
    put("planted.worlds", found["nothing removed"]["worlds"])
    put("planted.delay", found["rail delay"]["broken"])
    put("planted.delaypct", pct(found["rail delay"]["broken"] / found["rail delay"]["worlds"]))


RULES = {
    "one_copy": "A1: one live copy", "rail_exact": "A2: rail takes what was approved",
    "one_charge": "A3: one charge for each approval", "honest_closing": "A4: honest closing",
    "clock_skew": "A5: bounded clock error", "rail_in_time": "A6: bounded rail delay",
    "reclaim_waits": "Reclaim waits for $e+\\sigma+\\rho$",
    "whole_lease": "A lost lease counts in full",
    "window_from_settling": "Dated at settling, not at the grant",
    "window_rail_delay": "Settling date moved on by $\\rho$",
    "close_once": "A closing never lowers the books",
}  # fmt: skip


def model() -> None:
    d = load("model_check")
    body = []
    for name, r in d["holds"].items():
        assert r["complete"]
        assert not r["broken"]
        s = r["setup"]
        body.append([name.split(" at ")[0].capitalize(), str(s["budget"]), str(s["leases"]),
                     str(s["period"] or "none"), num(r["states"])])  # fmt: skip
    rows("holds", body)
    put("model.most", max(r["states"] for r in d["holds"].values()))
    body, needed = [], 0
    for k, r in d["without"].items():
        needed += bool(r["broken"])
        body.append([RULES[k], f"{len(r['run'])} steps" if r["broken"] else "none exists"])
    rows("without", body)
    put("model.needed", needed)
    put("model.rules", len(body))
    for k, r in d["copies"].items():
        put(f"copies.{k}.most", r["most"])
    run = d["without"]["window_rail_delay"]["run"]
    FILES["run.tex"] = "; ".join(f"({n})~{step}" for n, step in enumerate(run, 1)) + ".\n"


def sizes() -> None:
    d = load("sizing")
    worse = [r["worse_than_best_on_grid"] for r in d["rows"]]
    put("size.settings", len(worse))
    free = [r["worse_than_best_on_grid"] for r in d["rows"] if not r["refill_sets_size"]]
    put("size.fixed", len(worse) - len(free))
    put("size.free", len(free))
    put("size.within", sum(w < 0.005 for w in free))
    put("size.second", pct(sorted(free)[-2], 0))
    put("size.worst", pct(max(worse), 0))
    by = {(r["kind"], r["rate_per_s"], r["refill_s"], r["cost_ratio"]): r for r in d["rows"]}
    told = {k: [r["late"] / r["grants"] for r in d["rows"] if r["kind"] == k]
            for k in ("bursts", "uneven")}  # fmt: skip
    untold = [r["late_if_variability_is_ignored"] / r["grants_then"]
              for r in d["rows"] if r["kind"] == "bursts"]  # fmt: skip
    put("size.burstlate", pct(min(untold), 0))
    put("size.burstlatefixed", pct(max(told["bursts"]), 2))
    put("size.unevenlate", pct(max(told["uneven"])))
    text = ""
    for style, kind in (("lease", "even"), ("http", "uneven"), ("sqlite", "bursts")):
        r = by[kind, 1_000, 0.01, 100]
        best = min(v["cost"] for v in r["grid"].values())
        text += curve(style, [(float(k), v["cost"] / best) for k, v in r["grid"].items()])
    FILES["fig_size.tex"] = text
    e = load("empty")["rows"]
    FILES["fig_empty.tex"] = curve(
        "lease", [(r["leases_in_budget"], 100 * r["first_refusal"]["mean"]) for r in e]
    )
    for r in e:
        put(f"empty.{r['leases_in_budget']}", pct(r["first_refusal"]["mean"]))
        assert r["spent"]["least"] == 1
    s = load("stale")
    for ms, r in s["payments_past_total_by_share_ms"].items():
        bound = s["rate"] * int(ms) / 1_000 * (s["holders"] - 1) / s["holders"]
        assert r["worst"] <= bound
        put(f"stale.{ms}.worst", r["worst"])
        put(f"stale.{ms}.bound", bound)


def main() -> int:
    for f in (timing, grouping, crash, simulation, model, sizes):
        f()
    FILES["numbers.tex"] = "".join(
        f"\\expandafter\\def\\csname val@{k}\\endcsname{{{v}}}\n" for k, v in V.items()
    )
    if "--check" in sys.argv[1:]:
        old = [n for n, text in FILES.items()
               if not (OUT / n).exists() or (OUT / n).read_text() != text]  # fmt: skip
        print(f"out of date: {', '.join(old)}" if old else "generated/ is up to date")
        return bool(old)
    OUT.mkdir(exist_ok=True)
    for name, text in FILES.items():
        (OUT / name).write_text(text)
    print(f"wrote {len(FILES)} files, {len(V)} values")
    return 0


if __name__ == "__main__":
    sys.exit(main())
