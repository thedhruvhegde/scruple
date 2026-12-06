"""Pre-flight latency and throughput, per protocol and per check stage.

Stages, timed with `time.perf_counter_ns` on pre-built valid objects (building and
signing them is not timed):

- `verify`  parse, schema checks, signature and chain verification, normalisation
            (`adapter.normalise`: the P-* checks the format defines);
- `guard`   effective mandate, protocol limits, nonce look-up and the Guard's rules;
- `commit`  recording an allowed payment (state, ledger, nonce consumption);
- `total`   one `Session.check` end to end.

Throughput is checks per second of `total` in one process; with `workers > 1` the same
work is split over processes and the aggregate rate is reported (Python's GIL makes
processes, not threads, the unit of parallelism here). Numbers depend on the machine:
the report records the CPU count and Python version alongside them.
"""

from __future__ import annotations

import os
import platform
import statistics
import time
from collections.abc import Sequence
from concurrent.futures import ProcessPoolExecutor
from datetime import timedelta
from typing import Any

from scruple.guard.protocols import ADAPTERS, ENCODERS, NAMES
from scruple.guard.protocols.preflight import Session, commit, evaluate
from scruple.guard.protocols.vectors import seed_intent


def _pct(xs: Sequence[int], q: float) -> float:
    s = sorted(xs)
    if not s:
        return 0.0
    k = min(len(s) - 1, max(0, round(q * (len(s) - 1))))
    return s[k] / 1000.0  # microseconds


def _stats(xs: Sequence[int]) -> dict[str, float]:
    return {
        "p50_us": round(_pct(xs, 0.50), 1),
        "p90_us": round(_pct(xs, 0.90), 1),
        "p99_us": round(_pct(xs, 0.99), 1),
        "mean_us": round(statistics.fmean(xs) / 1000.0, 1) if xs else 0.0,
        "max_us": round(max(xs) / 1000.0, 1) if xs else 0.0,
    }


def _work(protocol: str, seeds: Sequence[int], repeat: int) -> dict[str, list[int]]:
    ad = ADAPTERS[protocol]
    built = []
    for s in seeds:
        i = seed_intent(protocol, s)
        built.append((i, ENCODERS[protocol](i)))
    out: dict[str, list[int]] = {"verify": [], "guard": [], "commit": [], "total": []}
    allowed = 0
    for _ in range(repeat):
        for i, payload in built:
            sess = Session(
                policy=i.policy(), ctx=i.keyring.context(i.now), registry=i.registry_for(protocol)
            )
            ctx = sess.ctx
            t0 = time.perf_counter_ns()
            ad.normalise(payload, ctx)
            t1 = time.perf_counter_ns()
            res = evaluate(
                ad,
                payload,
                ctx,
                policy=sess.policy,
                state=sess.state,
                ledger=sess.ledger,
                registry=sess.registry,
            )
            t2 = time.perf_counter_ns()
            commit(res, ctx, state=sess.state, ledger=sess.ledger)
            t3 = time.perf_counter_ns()
            allowed += int(res.verdict == "allow")
            out["verify"].append(t1 - t0)
            out["guard"].append(max(0, (t2 - t1) - (t1 - t0)))
            out["commit"].append(t3 - t2)
            # an end-to-end check on a fresh session (the same work a caller pays for)
            s2 = Session(
                policy=i.policy(), ctx=ctx.at(i.now + timedelta(seconds=1)), registry=sess.registry
            )
            t4 = time.perf_counter_ns()
            s2.check(ad, payload, i.now)
            out["total"].append(time.perf_counter_ns() - t4)
    out["allowed"] = [allowed]
    return out


def bench(
    protocols: Sequence[str] = NAMES,
    *,
    n: int = 200,
    repeat: int = 1,
    workers: int = 1,
    seed_start: int = 20_000,
) -> dict[str, Any]:
    rows = []
    for p in protocols:
        if p not in ADAPTERS:
            raise ValueError(f"unknown protocol {p!r}")
        seeds = list(range(seed_start, seed_start + n))
        t0 = time.perf_counter()
        if workers <= 1:
            parts = [_work(p, seeds, repeat)]
        else:
            chunks = [seeds[k::workers] for k in range(workers)]
            with ProcessPoolExecutor(max_workers=workers) as ex:
                parts = list(ex.map(_work, [p] * workers, chunks, [repeat] * workers))
        wall = time.perf_counter() - t0
        merged: dict[str, list[int]] = {
            k: [x for part in parts for x in part[k]]
            for k in ("verify", "guard", "commit", "total")
        }
        checks = len(merged["total"])
        busy = sum(merged["total"]) / 1e9
        rows.append(
            {
                "protocol": p,
                "checks": checks,
                "allowed": sum(part["allowed"][0] for part in parts),
                "stages": {k: _stats(v) for k, v in merged.items()},
                "throughput_per_s_single_process": round(checks / busy, 1) if busy else None,
                "throughput_per_s_aggregate": round(checks * workers / busy, 1)
                if busy and workers > 1
                else None,
                "wall_s_including_setup": round(wall, 2),
            }
        )
    return {
        "machine": {
            "cpus": os.cpu_count(),
            "python": platform.python_version(),
            "platform": platform.platform(terse=True),
        },
        "n": n,
        "repeat": repeat,
        "workers": workers,
        "protocols": rows,
        "note": "Latency of one pre-flight check on pre-built valid objects; signing is not timed. "
        "Aggregate throughput assumes workers scale linearly from per-worker busy time.",
    }


def format_table(rep: dict[str, Any]) -> str:
    lines = [
        f"{'protocol':<11} {'stage':<7} {'p50 us':>9} {'p99 us':>9} {'mean us':>9}"
        "   checks/s (1 proc)"
    ]
    for r in rep["protocols"]:
        for st in ("verify", "guard", "commit", "total"):
            v = r["stages"][st]
            tp = f"{r['throughput_per_s_single_process']}" if st == "total" else ""
            lines.append(
                f"{r['protocol']:<11} {st:<7} {v['p50_us']:>9} {v['p99_us']:>9} "
                f"{v['mean_us']:>9}   {tp}"
            )
    return "\n".join(lines)


__all__ = ["bench", "format_table"]
