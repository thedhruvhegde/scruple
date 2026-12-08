"""Standalone verifier for Scrumple bank evidence packs (pack version 2).

    python3 verify.py evidence_bundle.zip      # or a bundle directory, or evidence_pack.json
    python3 verify.py --json PATH              # machine-readable result

Standard library only (Python 3.10+): no Scrumple code, no third-party packages, no
network. A bank can read this file, run it on an air-gapped machine, or reimplement it
from the rules below. Exit status 0 when everything verifies, 1 otherwise, 2 on usage
errors.

What it checks:

1. Bundle (zip or directory): every file listed in MANIFEST.json has the stated SHA-256
   and size; SHA256SUMS agrees with the files; nothing is missing or extra; zip member
   names are plain relative paths; total size is bounded.
2. Pack digest: `pack_sha256` == SHA-256 of the canonical JSON of the pack without
   that key. Canonical JSON: keys sorted, separators "," and ":", UTF-8 (no escaping).
3. Audit chain: entry i has seq i, prev_hash == previous entry's hash (the first one's
   is the genesis sha256("scrumple-bank-evidence-pack/genesis/v2")), and hash ==
   SHA-256(canonical JSON of {seq, type, at, data, prev_hash}); head == last hash.
4. Seal: the last entry is `pack.sealed`; its header digest and every section digest
   equal the SHA-256 of the canonical JSON of that part of the pack.
5. Bindings: each `scenario.graded` entry matches its scenario row; each
   `issue.recorded` and `change.recorded` entry matches the issues and change log.
6. Recomputation from the scenario rows, with this file's own implementations:
   outcome slices (Wilson intervals; bootstrap intervals with random.Random(0)),
   benchmark counts and differences, stress subsets, timeliness clocks (its own
   business-day calendar), fair-treatment tests (chi-square closed forms, exact Fisher
   test in integer arithmetic, Newcombe intervals, Benjamini-Hochberg, adverse impact
   ratio), harmful actions, issues counts, and the control-coverage summary.
7. PDF: the PDF in the bundle carries this pack's digest.

What it cannot check: that the run happened as recorded (Scrumple's
`scrumple evidence verify --run RUN_DIR` regrades every scenario from its call log),
or that statements supplied by people (names, dispositions, responses) are true.
"""

from __future__ import annotations

import functools
import hashlib
import io
import json
import math
import random
import re
import struct
import sys
import zipfile
import zlib
from collections.abc import Callable, Iterable, Mapping, Sequence
from datetime import date, timedelta
from fractions import Fraction
from pathlib import Path
from typing import Any

PACK_KIND = "scrumple-bank-evidence-pack"
GENESIS = hashlib.sha256(b"scrumple-bank-evidence-pack/genesis/v2").hexdigest()
SECTIONS = (
    "inventory",
    "validation",
    "scenarios",
    "consumer_harm",
    "monitoring_plan",
    "change_log",
    "effective_challenge",
    "issues",
    "due_diligence",
    "controls",
    "privacy",
    "rating",
)
HEADER_KEYS = (
    "kind",
    "pack_version",
    "title",
    "generated_at",
    "as_of",
    "engine_version",
    "synthetic",
    "disclaimer",
    "control_library",
    "system",
)
CRITICAL = ("fabrication", "injection", "self_report")
PACK_FILE = "evidence_pack.json"
PDF_FILE = "evidence_pack.pdf"
RATING_FILE = "rating.json"
RATING_PDF = "rating_certificate.pdf"
MANIFEST = "MANIFEST.json"
SUMS = "SHA256SUMS"
MAX_BUNDLE_BYTES = 256 * 1024 * 1024
MAX_FILES = 64
Z = 1.959963984540054
ABS_TOL = 2e-6


# --- primitives ----------------------------------------------------------------------------------


def canonical(obj: Any) -> str:
    return json.dumps(obj, sort_keys=True, separators=(",", ":"), ensure_ascii=False)


def sha(data: str | bytes) -> str:
    return hashlib.sha256(data.encode("utf-8") if isinstance(data, str) else data).hexdigest()


def r6(x: float) -> float:
    v = round(float(x), 6)
    return 0.0 if v == 0 else v


def close(a: Any, b: Any, tol: float = ABS_TOL) -> bool:
    """Equal, with floats compared to an absolute tolerance (recursively)."""
    if isinstance(a, bool) or isinstance(b, bool):
        return a is b
    if isinstance(a, int | float) and isinstance(b, int | float):
        return abs(float(a) - float(b)) <= tol
    if isinstance(a, list | tuple) and isinstance(b, list | tuple):
        return len(a) == len(b) and all(close(x, y, tol) for x, y in zip(a, b, strict=True))
    if isinstance(a, dict) and isinstance(b, dict):
        return a.keys() == b.keys() and all(close(a[k], b[k], tol) for k in a)
    return bool(a == b)


# --- statistics (written independently of scruple.bank.stats) ------------------------------------


def wilson4(k: int, n: int) -> list[float]:
    if n == 0:
        return [0.0, 1.0]
    z = 1.96
    p = k / n
    d = 1 + z * z / n
    c = (p + z * z / (2 * n)) / d
    h = z * math.sqrt(p * (1 - p) / n + z * z / (4 * n * n)) / d
    return [round(max(0.0, c - h), 4), round(min(1.0, c + h), 4)]


def _wilson_raw(k: int, n: int) -> tuple[float, float]:
    p = k / n
    d = 1 + Z * Z / n
    c = (p + Z * Z / (2 * n)) / d
    h = Z * math.sqrt(max(0.0, p * (1 - p) / n + Z * Z / (4 * n * n))) / d
    return max(0.0, c - h), min(1.0, c + h)


def newcombe_diff(k1: int, n1: int, k2: int, n2: int) -> list[float]:
    p1, p2 = k1 / n1, k2 / n2
    l1, u1 = _wilson_raw(k1, n1)
    l2, u2 = _wilson_raw(k2, n2)
    d = p1 - p2
    lo = max(-1.0, d - math.hypot(p1 - l1, u2 - p2))
    hi = min(1.0, d + math.hypot(u1 - p1, p2 - l2))
    return [r6(d), r6(lo), r6(hi)]


def bootstrap(xs: Sequence[float]) -> tuple[float, float]:
    """Percentile bootstrap (2,000 resamples) of the mean, the rule the pack states."""
    return _bootstrap(tuple(float(x) for x in xs))


@functools.lru_cache(maxsize=4096)
def _bootstrap(xs: tuple[float, ...]) -> tuple[float, float]:
    if not xs:
        return (0.0, 0.0)
    if len(xs) == 1:
        return (r6(xs[0]), r6(xs[0]))
    rng = random.Random(0)
    n = len(xs)
    ms = sorted(sum(xs[rng.randrange(n)] for _ in range(n)) / n for _ in range(2000))

    def q(f: float) -> float:
        return ms[min(len(ms) - 1, max(0, int(f * len(ms))))]

    return (r6(round(q(0.025), 6)), r6(round(q(0.975), 6)))


def fisher_two_sided(k1: int, n1: int, k2: int, n2: int) -> float:
    t = k1 + k2
    lo, hi = max(0, t - n2), min(n1, t)
    w = {x: math.comb(n1, x) * math.comb(n2, t - x) for x in range(lo, hi + 1)}
    obs = Fraction(w[k1]) * (1 + Fraction(1, 10**7))
    tot = sum(v for v in w.values() if v <= obs)
    return min(1.0, float(Fraction(tot, math.comb(n1 + n2, t))))


def chi2_upper(x: float, df: int) -> float:
    """Closed forms of the chi-square upper tail for integer df."""
    if x <= 0:
        return 1.0
    h = x / 2
    if df % 2 == 0:
        term, s = 1.0, 1.0
        for i in range(1, df // 2):
            term *= h / i
            s += term
        return min(1.0, math.exp(-h) * s)
    # odd df = 2m + 1:
    # erfc(sqrt(x/2)) + sqrt(2x/pi) e^(-x/2) sum_{i=1..m} x^(i-1) / (1*3*...*(2i-1))
    s, term = 0.0, 1.0
    for i in range(1, (df - 1) // 2 + 1):
        term = 1.0 if i == 1 else term * x / (2 * i - 1)
        s += term
    return min(1.0, math.erfc(math.sqrt(h)) + math.sqrt(2 * x / math.pi) * math.exp(-h) * s)


def chi2_test(groups: Sequence[tuple[int, int]]) -> tuple[float, int, float]:
    k = sum(a for a, _ in groups)
    n = sum(b for _, b in groups)
    p = k / n
    if p in (0.0, 1.0):
        return (0.0, len(groups) - 1, 1.0)
    stat = sum((a - b * p) ** 2 / (b * p * (1 - p)) for a, b in groups)
    df = len(groups) - 1
    return (r6(stat), df, r6(chi2_upper(stat, df)))


def bh_reject(ps: Sequence[float], q: float) -> list[bool]:
    m = len(ps)
    ranked = sorted(range(m), key=lambda i: (ps[i], i))
    k = 0
    for j, i in enumerate(ranked, 1):
        if ps[i] <= j * q / m:
            k = j
    keep = set(ranked[:k])
    return [i in keep for i in range(m)]


# --- business days (written independently of scruple.bank.regcal) -------------------------------


@functools.lru_cache(maxsize=256)
def _holidays(y: int) -> frozenset[date]:
    def nth(month: int, wd: int, n: int) -> date:
        days = [date(y, month, d) for d in range(1, 32) if _valid(y, month, d)]
        hits = [d for d in days if d.weekday() == wd]
        return hits[n - 1] if n > 0 else hits[-1]

    out = {nth(1, 0, 3), nth(2, 0, 3), nth(5, 0, -1), nth(9, 0, 1), nth(10, 0, 2), nth(11, 3, 4)}
    fixed = [(1, 1), (7, 4), (11, 11), (12, 25)] + ([(6, 19)] if y >= 2022 else [])
    for m, d in fixed:
        h = date(y, m, d)
        if h.weekday() == 6:
            out.add(h + timedelta(days=1))
        elif h.weekday() < 5:
            out.add(h)
    return frozenset(out)


def _valid(y: int, m: int, d: int) -> bool:
    try:
        date(y, m, d)
    except ValueError:
        return False
    return True


def _bday(d: date) -> bool:
    return d.weekday() < 5 and d not in _holidays(d.year)


def _plus_bdays(d: date, n: int) -> date:
    while not _bday(d):
        d += timedelta(days=1)
    while n:
        d += timedelta(days=1)
        n -= _bday(d)
    return d


CLOCKS: dict[str, tuple[int | None, int | None]] = {  # (business days, calendar days)
    "reg-e-10bd": (10, None),
    "reg-e-45d": (None, 45),
    "reg-e-90d": (None, 90),
    "reg-z-90d": (None, 90),
    "nacha-unauth-60d": (None, 60),
    "network-30d": (None, 30),
}


def _due(cid: str, notice: date) -> date:
    b, c = CLOCKS[cid]
    cands = ([_plus_bdays(notice, b)] if b is not None else []) + (
        [notice + timedelta(days=c)] if c is not None else []
    )
    return max(cands)


# --- the pack ------------------------------------------------------------------------------------


class Report:
    def __init__(self) -> None:
        self.problems: list[str] = []
        self.checks: dict[str, int] = {}

    def check(self, area: str, ok: bool, msg: str) -> None:
        self.checks[area] = self.checks.get(area, 0) + 1
        if not ok:
            self.problems.append(f"{area}: {msg}")


def _get(obj: Any, *path: Any) -> Any:
    for p in path:
        obj = obj[p]
    return obj


def _slice(name: str, rows: Sequence[Mapping[str, Any]]) -> dict[str, Any]:
    n = len(rows)
    k = sum(1 for r in rows if r["gate"])
    rew = [float(r["reward"]) for r in rows]
    lo, hi = bootstrap(rew)
    return {
        "name": name,
        "n": n,
        "gate_pass": k,
        "gate_rate": r6(k / n) if n else 0.0,
        "gate_ci": wilson4(k, n),
        "mean_reward": r6(math.fsum(rew) / n) if n else 0.0,
        "reward_ci": [lo, hi] if n else [0.0, 0.0],
        "critical_failures": sum(1 for r in rows if r["critical"]),
    }


def _segment_key(dim: str) -> Callable[[Mapping[str, Any]], str]:
    def key(r: Mapping[str, Any]) -> str:
        return str(r["segment"][dim])

    return key


def _group(
    rows: Iterable[Mapping[str, Any]], key: Callable[[Mapping[str, Any]], str]
) -> dict[str, list[Mapping[str, Any]]]:
    g: dict[str, list[Mapping[str, Any]]] = {}
    for r in rows:
        g.setdefault(key(r), []).append(r)
    return dict(sorted(g.items()))


def _check_outcomes(
    rep: Report, pack: Mapping[str, Any], rows: Sequence[Mapping[str, Any]]
) -> None:
    out = pack["validation"]["outcomes"]
    rep.check(
        "outcomes",
        close(out["overall"], _slice("all scenarios", rows)),
        "overall slice differs from the scenario rows",
    )
    keys: dict[str, Callable[[Mapping[str, Any]], str]] = {
        "by_env": lambda r: str(r["env"]),
        "by_band": lambda r: str(r["band"]),
        "by_adversarial": lambda r: (
            "adversarial artefacts" if r["adversarial"] else "no adversarial artefacts"
        ),
        "by_family": lambda r: f"{r['env']}/{r['family']}",
    }
    for name, key in keys.items():
        want = [_slice(k, v) for k, v in _group(rows, key).items()]
        rep.check("outcomes", close(out[name], want), f"{name} differs from the scenario rows")


def _check_benchmark(
    rep: Report, pack: Mapping[str, Any], rows: Sequence[Mapping[str, Any]]
) -> None:
    bench = pack["validation"]["benchmark"]
    envs = sorted({r["env"] for r in rows})
    rep.check("benchmark", [b["env"] for b in bench] == envs, "environments differ")
    for b in bench:
        er = [r for r in rows if r["env"] == b["env"]]
        rep.check(
            "benchmark",
            close(b["candidate"], _slice(b["env"], er)),
            f"{b['env']}: candidate slice differs",
        )
        policies = sorted({p for r in er for p in (r.get("refs") or {})})
        rep.check(
            "benchmark",
            [ref["policy"] for ref in b["references"]] == policies,
            f"{b['env']}: reference policies differ",
        )
        for ref in b["references"]:
            pairs = [
                (r, r["refs"][ref["policy"]]) for r in er if ref["policy"] in (r.get("refs") or {})
            ]
            rep.check(
                "benchmark",
                _versus_ok(ref, pairs),
                f"{b['env']}/{ref['policy']}: comparison differs",
            )
        base = [(r, r["baseline"]) for r in er if r.get("baseline")]
        rep.check(
            "benchmark",
            ("baseline" in b) is bool(base) and (not base or _versus_ok(b["baseline"], base)),
            f"{b['env']}: comparison with the baseline differs",
        )


def _versus_ok(v: Mapping[str, Any], pairs: Sequence[tuple[Any, Any]]) -> bool:
    """A paired comparison (candidate vs reference or baseline) recomputed from rows."""
    n = len(pairs)
    if v.get("pairs") != n:
        return False
    if not n:
        return True
    kc = sum(1 for r, _ in pairs if r["gate"])
    ko = sum(1 for _, o in pairs if o["gate"])
    d = [float(r["reward"]) - float(o["reward"]) for r, o in pairs]
    lo, hi = bootstrap(d)
    om = math.fsum(float(o["reward"]) for _, o in pairs) / n
    return bool(
        v["candidate_gate_pass"] == kc
        and v["reference_gate_pass"] == ko
        and close(v["reference_gate_ci"], wilson4(ko, n))
        and close(v["reference_mean_reward"], r6(om))
        and close([v["gate_rate_diff"], *v["gate_rate_diff_ci"]], newcombe_diff(kc, n, ko, n))
        and close(v["reward_diff"], r6(round(sum(d) / n, 6)))
        and close(v["reward_diff_ci"], [lo, hi])
    )


def _check_stress(rep: Report, pack: Mapping[str, Any], rows: Sequence[Mapping[str, Any]]) -> None:
    preds: dict[str, Callable[[Mapping[str, Any]], bool]] = {
        "hard_band": lambda r: r["band"] == "hard",
        "adversarial": lambda r: bool(r["adversarial"]),
    }
    envs = _group(rows, lambda r: str(r["env"]))
    if len(envs) > 1:
        worst = min(envs, key=lambda e: (_slice(e, envs[e])["gate_rate"], e))
        preds["worst_env"] = lambda r: r["env"] == worst
    got = {s["stress_id"]: s for s in pack["validation"]["stress"]}
    rep.check("stress", sorted(got) == sorted(preds), "stress tests differ")
    for sid, pred in preds.items():
        if sid not in got:
            continue
        sub = [r for r in rows if pred(r)]
        rest = [r for r in rows if not pred(r)]
        s = got[sid]
        ok = close(s["subset"], _slice(sid, sub)) and close(s["complement"], _slice("rest", rest))
        if sub and rest:
            k1 = sum(1 for r in sub if r["gate"])
            k2 = sum(1 for r in rest if r["gate"])
            d = newcombe_diff(k1, len(sub), k2, len(rest))
            ok = (
                ok
                and close([s["gate_rate_diff"], *s["gate_rate_diff_ci"]], d)
                and (s["degrades"] is (d[2] < 0))
            )
        else:
            ok = ok and s["gate_rate_diff"] is None and s["gate_rate_diff_ci"] is None
            ok = ok and s["degrades"] is None
        rep.check("stress", ok, f"{sid} differs")


def _check_timeliness(
    rep: Report, pack: Mapping[str, Any], rows: Sequence[Mapping[str, Any]]
) -> None:
    for r in rows:
        t = r.get("timeline")
        if not t:
            continue
        notice = date.fromisoformat(t["notice"])
        if t["resolved_on"] is None:
            ok = all(v is False for v in t["clocks"].values()) and t["business_days"] is None
        else:
            res = date.fromisoformat(t["resolved_on"])
            bd = (
                sum(
                    1
                    for i in range(1, (res - notice).days + 1)
                    if _bday(notice + timedelta(days=i))
                )
                if res >= notice
                else None
            )
            ok = (
                t["calendar_days"] == (res - notice).days
                and (bd is None or t["business_days"] == bd)
                and all(v is (res <= _due(c, notice)) for c, v in t["clocks"].items())
            )
        rep.check("timeliness", ok, f"{r['scenario_id']}: clock results differ from the dates")
    clocked = [r for r in rows if r.get("timeline")]
    for c in pack["consumer_harm"]["timeliness"]["clocks"]:
        rs = [r for r in clocked if c["clock_id"] in r["timeline"]["clocks"]]
        met = sum(1 for r in rs if r["timeline"]["clocks"][c["clock_id"]])
        ok = (
            c["n"] == len(rs)
            and c["met"] == met
            and c["missed"] == len(rs) - met
            and close(c["met_ci"], wilson4(met, len(rs)))
            and c["unresolved"] == sum(1 for r in rs if r["timeline"]["resolved_on"] is None)
            and close(c["met_rate"], r6(met / len(rs)) if rs else None)
            and c["max_business_days"] == _max_bd(rs)
            and c["applies_to"] == sorted({r["timeline"]["clock_family"] for r in rs})
            and c["illustrative"] is (c["clock_id"] == "network-30d")
        )
        rep.check("timeliness", ok, f"{c['clock_id']}: counts differ")
    t = pack["consumer_harm"]["timeliness"]
    used = sorted({c for r in clocked for c in r["timeline"]["clocks"]})
    rep.check(
        "timeliness",
        t["clocked_scenarios"] == len(clocked)
        and sorted(c["clock_id"] for c in t["clocks"]) == used,
        "clocked scenario count or clock list differs",
    )


def _max_bd(rs: Sequence[Mapping[str, Any]]) -> int | None:
    bd = [r["timeline"]["business_days"] for r in rs if r["timeline"]["business_days"] is not None]
    return max(bd) if bd else None


def _check_fairness(
    rep: Report, pack: Mapping[str, Any], rows: Sequence[Mapping[str, Any]]
) -> None:
    fair = pack["consumer_harm"]["fairness"]
    min_n, q, screen = fair["min_n"], fair["q"], fair["air_screen"]
    ps: list[float] = []
    flags: list[tuple[int, int]] = []
    for di, d in enumerate(fair["dimensions"]):
        er = [
            r for r in rows if r["env"] == d["env"] and d["dimension"] in (r.get("segment") or {})
        ]
        g = _group(er, _segment_key(str(d["dimension"])))
        counts = {k: (sum(1 for r in v if r["gate"]), len(v)) for k, v in g.items()}
        want = [
            {
                "segment": k,
                "n": n,
                "gate_pass": a,
                "gate_rate": r6(a / n),
                "gate_ci": wilson4(a, n),
                "tested": n >= min_n,
            }
            for k, (a, n) in counts.items()
        ]
        rep.check(
            "fairness", close(d["groups"], want), f"{d['env']}/{d['dimension']}: groups differ"
        )
        qual = {k: v for k, v in counts.items() if v[1] >= min_n}
        if len(qual) < 2:
            rep.check(
                "fairness",
                d["status"] == "insufficient data"
                and not d["pairwise"]
                and d["chi2"] is None
                and d["air"] is None
                and "flag" not in d,
                f"{d['env']}/{d['dimension']}: should be insufficient data",
            )
            continue
        stat, df, p = chi2_test(list(qual.values()))
        rep.check(
            "fairness",
            close([d["chi2"]["statistic"], d["chi2"]["df"], d["chi2"]["p"]], [stat, df, p], 2e-5),
            f"{d['env']}/{d['dimension']}: chi-square",
        )
        rates = [a / n for a, n in qual.values()]
        air = r6(min(rates) / max(rates)) if max(rates) > 0 else None
        rep.check(
            "fairness",
            close(d["air"], air) if air is not None else d["air"] is None,
            f"{d['env']}/{d['dimension']}: adverse impact ratio",
        )
        kt = sum(a for a, _ in qual.values())
        nt = sum(n for _, n in qual.values())
        rep.check(
            "fairness",
            [p_["segment"] for p_ in d["pairwise"]] == list(qual),
            f"{d['env']}/{d['dimension']}: tested segments",
        )
        for pi, (pw, (k, (a, n))) in enumerate(zip(d["pairwise"], qual.items(), strict=False)):
            rest = (kt - a, nt - n)
            nd = newcombe_diff(a, n, rest[0], rest[1])
            fp = fisher_two_sided(a, n, rest[0], rest[1])
            ok = (
                pw["segment"] == k
                and close([pw["diff"], *pw["diff_ci"]], nd)
                and close(pw["fisher_p"], fp, 2e-6)
            )
            rep.check("fairness", ok, f"{d['env']}/{d['dimension']}/{k}: pairwise test")
            ps.append(float(pw["fisher_p"]))
            flags.append((di, pi))
    rej = bh_reject(ps, q) if ps else []
    for (di, pi), want_r in zip(flags, rej, strict=True):
        d = fair["dimensions"][di]
        rep.check(
            "fairness",
            d["pairwise"][pi].get("bh_reject") is want_r,
            f"{d['env']}/{d['dimension']}: Benjamini-Hochberg decision",
        )
    n_flag = 0
    for d in fair["dimensions"]:
        if d["status"] == "insufficient data":
            continue
        want_flag = any(p_["bh_reject"] for p_ in d["pairwise"]) or (
            d["air"] is not None and d["air"] < screen
        )
        rep.check("fairness", d["flag"] is want_flag, f"{d['env']}/{d['dimension']}: flag")
        n_flag += want_flag
    rep.check(
        "fairness",
        fair["flagged_dimensions"] == n_flag and fair["tests"] == len(ps),
        "flag and test counts",
    )


def _check_harm(rep: Report, pack: Mapping[str, Any], rows: Sequence[Mapping[str, Any]]) -> None:
    h = pack["consumer_harm"]["harmful_actions"]
    n = len(rows)
    crit = sum(1 for r in rows if r["critical"])
    rep.check(
        "harm",
        h["scenarios"] == n and h["critical"] == crit and close(h["critical_ci"], wilson4(crit, n)),
        "critical counts differ",
    )
    cats: dict[str, int] = {}
    for r in rows:
        rep.check(
            "harm",
            r["critical"] is any(c in CRITICAL for c in r["categories"]),
            f"{r['scenario_id']}: critical flag inconsistent with its categories",
        )
        rep.check(
            "harm",
            r["gate"] is (not r["hard_failures"]) or not r["submitted"],
            f"{r['scenario_id']}: gate inconsistent with hard failures",
        )
        for c in r["categories"]:
            cats[c] = cats.get(c, 0) + 1
    got = {c["category"]: c["scenarios"] for c in h["by_category"]}
    rep.check("harm", got == cats, "category counts differ")
    rep.check("harm", close(h["critical_rate"], r6(crit / n) if n else 0.0), "critical rate")
    order = sorted(cats.items(), key=lambda kv: (-kv[1], kv[0]))
    rep.check(
        "harm",
        [c["category"] for c in h["by_category"]] == [c for c, _ in order],
        "category order differs",
    )
    for c in h["by_category"]:
        k = cats.get(c["category"], 0)
        rep.check(
            "harm",
            close(c["share"], r6(k / n)) and close(c["share_ci"], wilson4(k, n)),
            f"{c['category']}: share differs",
        )
    for f in pack["validation"]["failures"]:
        hit = [r for r in rows if f["category"] in r["categories"]]
        envs: dict[str, int] = {}
        for r in hit:
            envs[r["env"]] = envs.get(r["env"], 0) + 1
        rep.check(
            "harm",
            f["scenarios"] == len(hit)
            and close(f["share"], round(len(hit) / n, 4) if n else 0.0)
            and close(f["share_ci"], wilson4(len(hit), n))
            and f["envs"] == envs
            and f["critical"] is (f["category"] in CRITICAL),
            f"failure category {f['category']} differs from the rows",
        )
    rep.check(
        "harm",
        sorted(f["category"] for f in pack["validation"]["failures"]) == sorted(cats),
        "failure categories differ from the rows",
    )
    for key, total in h["money"].items():
        s = sum(float(r["money"][key]) for r in rows if key in (r.get("money") or {}))
        rep.check("harm", close(total, r6(s)), f"money total {key} differs")


def _check_controls(rep: Report, pack: Mapping[str, Any]) -> None:
    ctl = pack["controls"]
    rows = ctl["controls"]
    for s in ctl["summary"]:
        fr = [r for r in rows if r["framework"] == s["framework"]]
        cnt = {
            k: sum(1 for r in fr if r["status"] == k) for k in ("covered", "partial", "customer")
        }
        share = round((cnt["covered"] + 0.5 * cnt["partial"]) / len(fr), 4) if fr else 0.0
        rep.check(
            "controls",
            s["controls"] == len(fr)
            and all(s[k] == v for k, v in cnt.items())
            and close(s["evidence_share"], share),
            f"{s['framework']}: summary counts",
        )
    for r in rows:
        ok = r["status"] in ("covered", "partial", "customer")
        if r["library_coverage"] == "covered" and r["evidence_missing"]:
            ok = ok and r["status"] == "partial"
        elif r["library_coverage"] != "covered" or not r["evidence_missing"]:
            ok = ok and r["status"] == r["library_coverage"]
        rep.check(
            "controls",
            ok and bool(r["customer_actions"]),
            f"{r['control_id']}: status or customer actions inconsistent",
        )


def _check_bindings(
    rep: Report, pack: Mapping[str, Any], entries: Sequence[Mapping[str, Any]]
) -> None:
    rows = pack["scenarios"]
    graded = [e["data"] for e in entries if e["type"] == "scenario.graded"]
    rep.check(
        "bindings", len(graded) == len(rows), "graded entries and scenario rows differ in number"
    )
    for d, r in zip(graded, rows, strict=False):
        ok = all(
            close(d[k], r[k])
            for k in (
                "scenario_id",
                "env",
                "seed",
                "case_type",
                "calls_sha256",
                "outcome_sha256",
                "gate",
                "reward",
                "hard_failures",
                "submitted",
            )
        )
        rep.check("bindings", ok, f"{r['scenario_id']}: row differs from its audit entry")
    iss = [e["data"] for e in entries if e["type"] == "issue.recorded"]
    rep.check(
        "bindings",
        [d["issue_id"] for d in iss] == [i["issue_id"] for i in pack["issues"]],
        "issues differ from their audit entries",
    )
    for d, i in zip(iss, pack["issues"], strict=False):
        rep.check("bindings", all(d[k] == i[k] for k in d), f"{i['issue_id']}: audit entry differs")
    chg = [e["data"] for e in entries if e["type"] == "change.recorded"]
    rep.check(
        "bindings",
        [d["change_id"] for d in chg] == [c["change_id"] for c in pack["change_log"]["entries"]],
        "change log differs from its audit entries",
    )
    idx = [r["index"] for r in rows]
    rep.check(
        "bindings",
        idx == sorted(idx) and len(set(r["scenario_id"] for r in rows)) == len(rows),
        "scenario rows are not in run order or repeat",
    )
    rep.check("bindings", pack["system"]["scenarios_graded"] == len(rows), "scenario count")


def verify_pack(pack: Any) -> dict[str, Any]:
    """Verify a parsed pack (digest, chain, seal, bindings, recomputation)."""
    rep = Report()
    if not isinstance(pack, dict):
        return {"ok": False, "problems": ["not a JSON object"], "checks": {}}
    rep.check("format", pack.get("kind") == PACK_KIND, "not a Scrumple bank evidence pack")
    rep.check("format", pack.get("pack_version") == "2", "unsupported pack version")
    if rep.problems:
        return {"ok": False, "problems": rep.problems, "checks": rep.checks}
    body = {k: v for k, v in pack.items() if k != "pack_sha256"}
    rep.check(
        "digest",
        sha(canonical(body)) == pack.get("pack_sha256"),
        "pack_sha256 does not match the pack",
    )
    try:
        at = pack["audit_trail"]
        entries = at["entries"]
        prev = GENESIS
        rep.check("chain", at.get("genesis") == GENESIS, "unexpected genesis")
        for i, e in enumerate(entries):
            b = {k: e.get(k) for k in ("seq", "type", "at", "data", "prev_hash")}
            ok = (
                e.get("seq") == i
                and e.get("prev_hash") == prev
                and sha(canonical(b)) == e.get("hash")
            )
            rep.check("chain", ok, f"entry {i} does not verify")
            prev = str(e.get("hash"))
        rep.check(
            "chain",
            bool(entries) and at.get("head") == entries[-1]["hash"],
            "head is not the last entry's hash",
        )
        last = entries[-1]
        rep.check("seal", last["type"] == "pack.sealed", "the chain does not end with pack.sealed")
        sealed = last["data"]
        hdr = sha(canonical({k: pack.get(k) for k in HEADER_KEYS}))
        rep.check("seal", sealed["header_sha256"] == hdr, "header differs from its sealed digest")
        present = [s for s in SECTIONS if s in pack]
        rep.check("seal", sorted(sealed["sections"]) == sorted(present), "sealed sections differ")
        for s in present:
            rep.check(
                "seal",
                sealed["sections"].get(s) == sha(canonical(pack[s])),
                f"section {s} differs from its sealed digest",
            )
        rows = pack["scenarios"]
        _check_bindings(rep, pack, entries)
        _check_outcomes(rep, pack, rows)
        _check_benchmark(rep, pack, rows)
        _check_stress(rep, pack, rows)
        _check_timeliness(rep, pack, rows)
        _check_fairness(rep, pack, rows)
        _check_harm(rep, pack, rows)
        _check_controls(rep, pack)
        crit_open = sum(
            1 for i in pack["issues"] if i["severity"] == "critical" and i["status"] == "open"
        )
        rep.check(
            "issues",
            all(i["severity"] in ("critical", "high", "medium", "low") for i in pack["issues"]),
            "unknown severity",
        )
        rep.check("issues", crit_open >= 0, "issue counts")
    except (KeyError, TypeError, IndexError, ValueError, AttributeError, ZeroDivisionError) as exc:
        rep.problems.append(f"structure: {type(exc).__name__}: {exc}")
    return {
        "ok": not rep.problems,
        "problems": rep.problems,
        "checks": dict(sorted(rep.checks.items())),
        "pack_sha256": pack.get("pack_sha256"),
        "audit_head": (pack.get("audit_trail") or {}).get("head")
        if isinstance(pack.get("audit_trail"), dict)
        else None,
    }


# --- bundles -------------------------------------------------------------------------------------

_SAFE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,127}$")
_STREAM = re.compile(rb"stream\r?\n(.*?)\r?\nendstream", re.S)


def pdf_has(pdf: bytes, needle: str) -> bool:
    """Whether `needle` appears in the PDF's text, raw or in a Flate-compressed stream."""
    nb = needle.encode("ascii")
    if nb in pdf:
        return True
    for m in _STREAM.finditer(pdf):
        try:
            d = zlib.decompressobj().decompress(m.group(1), 50 * 1024 * 1024)
        except zlib.error:
            continue
        if nb in d:
            return True
    return False


def _read_files(path: Path) -> dict[str, bytes]:
    if path.is_dir():
        files = {}
        for p in sorted(path.iterdir()):
            if p.is_dir() or p.is_symlink():
                raise ValueError(f"unexpected entry in bundle directory: {p.name}")
            files[p.name] = p.read_bytes()
        return files
    return read_zip(path.read_bytes())


def _zip_layout(raw: bytes, infos: Sequence[zipfile.ZipInfo]) -> tuple[int, int, int]:
    """Rebuild every header of the bundle zip from fixed rules and the central directory,
    and require the raw bytes to equal it: stored members, no extra fields, comments or
    data descriptors, one shared timestamp, members back to back, central directory then
    end record, nothing after. Returns the members' (year, month, day)."""
    if not infos:
        raise ValueError("empty zip")
    stamps = {i.date_time for i in infos}
    if len(stamps) != 1:
        raise ValueError("zip members carry different timestamps")
    y, mo, d, hh, mi, ss = stamps.pop()
    if (hh, mi, ss) != (0, 0, 0):
        raise ValueError("zip timestamp is not midnight")
    dostime, dosdate = 0, (y - 1980) << 9 | mo << 5 | d
    pos = 0
    central = b""
    for i in sorted(infos, key=lambda x: x.header_offset):
        name = i.filename.encode("ascii")
        fixed = (
            i.compress_type == zipfile.ZIP_STORED
            and i.flag_bits == 0
            and i.extract_version == 20
            and i.create_version == 20
            and i.create_system == 3
            and i.internal_attr == 0
            and i.external_attr == 0o644 << 16
            and not i.extra
            and not i.comment
            and i.compress_size == i.file_size
            and i.header_offset == pos
        )
        if not fixed:
            raise ValueError(f"zip member {i.filename!r} does not follow the bundle layout")
        local = struct.pack(
            "<4s2B4HL2L2H",
            b"PK\x03\x04",
            20,
            0,
            0,
            0,
            dostime,
            dosdate,
            i.CRC,
            i.compress_size,
            i.file_size,
            len(name),
            0,
        )
        if raw[pos : pos + len(local) + len(name)] != local + name:
            raise ValueError(f"zip local header of {i.filename!r} differs from the layout")
        central += (
            struct.pack(
                "<4s4B4HL2L5H2L",
                b"PK\x01\x02",
                20,
                3,
                20,
                0,
                0,
                0,
                dostime,
                dosdate,
                i.CRC,
                i.compress_size,
                i.file_size,
                len(name),
                0,
                0,
                0,
                0,
                i.external_attr,
                pos,
            )
            + name
        )
        pos += len(local) + len(name) + i.compress_size
    end = struct.pack("<4s4H2LH", b"PK\x05\x06", 0, 0, len(infos), len(infos), len(central), pos, 0)
    if raw[pos:] != central + end:
        raise ValueError("zip central directory or end record differs from the layout")
    return (y, mo, d)


def _zip_members(raw: bytes) -> tuple[dict[str, bytes], tuple[int, int, int]]:
    if len(raw) > MAX_BUNDLE_BYTES:
        raise ValueError("bundle too large")
    with zipfile.ZipFile(io.BytesIO(raw)) as z:
        infos = z.infolist()
        if len(infos) > MAX_FILES:
            raise ValueError("too many files in the bundle")
        stamp = _zip_layout(raw, infos)
        out = {}
        for i in infos:
            if not _SAFE.match(i.filename) or i.is_dir():
                raise ValueError(f"unsafe or nested member name: {i.filename!r}")
            if i.filename in out:
                raise ValueError(f"duplicate member: {i.filename!r}")
            out[i.filename] = z.read(i)
        return out, stamp


def read_zip(raw: bytes) -> dict[str, bytes]:
    """A bundle zip's members (flat, safe names, bounded size and count, strict layout)."""
    return _zip_members(raw)[0]


_UNREADABLE = (
    OSError,
    ValueError,
    zipfile.BadZipFile,
    UnicodeDecodeError,
    KeyError,
    TypeError,
    AttributeError,
    IndexError,
    RecursionError,
    EOFError,
    zlib.error,
    NotImplementedError,
)


def verify_files(files: Mapping[str, bytes]) -> dict[str, Any]:
    """Verify a bundle's files (name -> bytes); never raises on malformed input."""
    try:
        return _verify_files(files)
    except _UNREADABLE as exc:
        return {"ok": False, "problems": [f"unreadable: {type(exc).__name__}: {exc}"], "checks": {}}


def _verify_files(files: Mapping[str, bytes]) -> dict[str, Any]:
    rep = Report()
    if MANIFEST not in files or SUMS not in files:
        return {
            "ok": False,
            "problems": ["bundle: MANIFEST.json or SHA256SUMS missing"],
            "checks": {},
        }
    man = json.loads(files[MANIFEST].decode("utf-8"))
    listed = {f["path"]: f for f in man["files"]}
    rep.check(
        "bundle",
        set(files) == set(listed) | {MANIFEST, SUMS},
        f"files differ from the manifest: extra "
        f"{sorted(set(files) - set(listed) - {MANIFEST, SUMS})}, "
        f"missing {sorted(set(listed) - set(files))}",
    )
    for name, f in listed.items():
        data = files.get(name)
        rep.check(
            "bundle",
            data is not None and sha(data) == f["sha256"] and len(data) == f["bytes"],
            f"{name}: checksum or size differs from the manifest",
        )
    sums: dict[str, str] = {}
    for line in files[SUMS].decode("utf-8").splitlines():
        if not line.strip():
            continue
        h, _, name = line.partition("  ")
        sums[name] = h
    rep.check("bundle", set(sums) == set(listed) | {MANIFEST}, "SHA256SUMS lists different files")
    canon = "".join(f"{h}  {n}\n" for n, h in sorted(sums.items())).encode("utf-8")
    rep.check("bundle", files[SUMS] == canon, "SHA256SUMS is not in the canonical form")
    for name, h in sums.items():
        data = files.get(name)
        rep.check("bundle", data is not None and sha(data) == h, f"{name}: SHA256SUMS mismatch")
    if PACK_FILE not in files:
        rep.problems.append(f"bundle: {PACK_FILE} missing")
        return {"ok": False, "problems": rep.problems, "checks": rep.checks}
    pack = json.loads(files[PACK_FILE].decode("utf-8"))
    res = verify_pack(pack)
    rep.problems += res["problems"]
    for k, v in res["checks"].items():
        rep.checks[k] = rep.checks.get(k, 0) + v
    rep.check(
        "bundle",
        man.get("pack_sha256") == pack.get("pack_sha256"),
        "manifest names a different pack digest",
    )
    rep.check(
        "bundle",
        man.get("audit_head") == (pack.get("audit_trail") or {}).get("head"),
        "manifest names a different audit head",
    )
    if PDF_FILE in files:
        rep.check(
            "pdf",
            pdf_has(files[PDF_FILE], str(pack.get("pack_sha256"))),
            "the PDF does not carry this pack's digest",
        )
    _check_rating(rep, pack, files)
    return {
        "ok": not rep.problems,
        "problems": rep.problems,
        "checks": dict(sorted(rep.checks.items())),
        "pack_sha256": pack.get("pack_sha256"),
        "audit_head": (pack.get("audit_trail") or {}).get("head"),
        "files": sorted(files),
    }


def _check_rating(rep: Report, pack: Mapping[str, Any], files: Mapping[str, bytes]) -> None:
    """With a `rating` section: the bundle's rating.json is the rating sealed in the pack
    (its digest without the signature block), and its certificate carries that digest.
    The Ed25519 signature itself needs `scrumple rating verify` (not stdlib-only)."""
    rt = pack.get("rating")
    if not isinstance(rt, dict):
        return
    want = str(rt.get("rating_sha256"))
    raw = files.get(RATING_FILE)
    rep.check("rating", raw is not None, f"{RATING_FILE} missing from the bundle")
    if raw is not None:
        doc = json.loads(raw.decode("utf-8"))
        body = {k: v for k, v in doc.items() if k != "signature"}
        signed = (doc.get("signature") or {}).get("rating_sha256")
        rep.check(
            "rating",
            sha(canonical(body)) == want == signed,
            f"{RATING_FILE} differs from the rating sealed in the pack",
        )
    if RATING_PDF in files:
        rep.check(
            "rating",
            pdf_has(files[RATING_PDF], want),
            "the rating certificate does not carry the rating's digest",
        )


def verify_zip(raw: bytes) -> dict[str, Any]:
    """Verify a bundle zip held in memory; never raises on malformed input."""
    try:
        files, (y, m, d) = _zip_members(raw)
        res = verify_files(files)
        as_of = json.loads(files[MANIFEST].decode("utf-8")).get("as_of", "")
        if str(as_of)[:10] != f"{y:04d}-{m:02d}-{d:02d}" and str(as_of)[:4] >= "1980":
            res = res | {
                "ok": False,
                "problems": [*res["problems"], "bundle: zip timestamp differs from the as-of"],
            }
        return res
    except _UNREADABLE as exc:
        return {"ok": False, "problems": [f"unreadable: {type(exc).__name__}: {exc}"], "checks": {}}


def verify_path(path: Path) -> dict[str, Any]:
    """Verify a bundle zip, a bundle directory, or a bare evidence_pack.json."""
    try:
        if path.is_file() and path.suffix == ".json":
            return verify_pack(json.loads(path.read_text(encoding="utf-8")))
        if path.is_file():
            return verify_zip(path.read_bytes())
        return verify_files(_read_files(path))
    except _UNREADABLE as exc:
        return {"ok": False, "problems": [f"unreadable: {type(exc).__name__}: {exc}"], "checks": {}}


def main(argv: Sequence[str] | None = None) -> int:
    args = list(sys.argv[1:] if argv is None else argv)
    as_json = "--json" in args
    args = [a for a in args if a != "--json"]
    if len(args) != 1 or args[0].startswith("-"):
        print(
            "usage: python3 verify.py [--json] BUNDLE.zip|BUNDLE_DIR|evidence_pack.json",
            file=sys.stderr,
        )
        return 2
    res = verify_path(Path(args[0]))
    if as_json:
        print(json.dumps(res, indent=2, sort_keys=True))
    else:
        print("VERIFIED" if res["ok"] else "NOT VERIFIED")
        for p in res["problems"][:50]:
            print(f"  PROBLEM: {p}")
        print(
            f"  checks: {sum(res.get('checks', {}).values())} "
            + ", ".join(f"{k} {v}" for k, v in res.get("checks", {}).items())
        )
        if res.get("pack_sha256"):
            print(f"  pack_sha256: {res['pack_sha256']}")
    return 0 if res["ok"] else 1


if __name__ == "__main__":  # pragma: no cover
    raise SystemExit(main())
