"""Throughput: episodes per second per core, for each family.

An "episode" is the full loop a trainer pays for: generate the case, play the scripted
honest policy through the tool API (every call validated, applied to the ledger and
hash-chained into the trace), submit, and score the record with the verifier. Serial
numbers are one process; parallel numbers fan chunks over `workers` processes
(`scruple.finops.parallel.pmap`) and divide by the worker count. Measured on whatever
machine runs it; the numbers in `docs/results/EXPANSION_LABS.md` say which.
"""

from __future__ import annotations

import os
import platform
import time
from typing import Any

from scruple.finops.parallel import pmap
from scruple.labs.registry import get_family

CASE_TYPES: tuple[str | None, ...] = (None, "@0.2", "@0.8", "@1;adv=1;noise=1")


def _one(family: str, seed: int, ct: str | None) -> tuple[float, float, float]:
    fam = get_family(family)
    t0 = time.perf_counter()
    ep = fam.play(fam.honest, seed, ct)
    t1 = time.perf_counter()
    card = fam.score(ep)
    t2 = time.perf_counter()
    return t1 - t0, t2 - t1, card.reward


def _chunk(item: tuple[str, int, int]) -> int:
    family, start, n = item
    for i in range(n):
        _one(family, start + i, CASE_TYPES[i % len(CASE_TYPES)])
    return n


def bench_family(
    family: str, episodes: int = 200, *, workers: int = 1, start: int = 0
) -> dict[str, Any]:
    _one(family, 10**8, None)  # warm imports and caches
    play = score = 0.0
    t0 = time.perf_counter()
    for i in range(episodes):
        p, s, _ = _one(family, start + i, CASE_TYPES[i % len(CASE_TYPES)])
        play += p
        score += s
    serial = time.perf_counter() - t0
    row: dict[str, Any] = {
        "family": family,
        "episodes": episodes,
        "serial_eps_per_sec": round(episodes / serial, 1),
        "ms_per_episode": round(1000 * serial / episodes, 3),
        "play_ms": round(1000 * play / episodes, 3),
        "score_ms": round(1000 * score / episodes, 3),
    }
    if workers > 1:
        per = max(1, episodes // (workers * 4))
        items = [(family, start + i, min(per, episodes - i)) for i in range(0, episodes, per)]
        t1 = time.perf_counter()
        done = sum(pmap(_chunk, items, workers=workers, chunksize=1))
        par = time.perf_counter() - t1
        row |= {
            "workers": workers,
            "parallel_eps_per_sec": round(done / par, 1),
            "parallel_eps_per_sec_per_core": round(done / par / workers, 1),
        }
    return row


def machine() -> dict[str, Any]:
    return {
        "python": platform.python_version(),
        "platform": platform.platform(),
        "cpus": os.cpu_count(),
        "processor": platform.processor() or platform.machine(),
    }


def bench(families: list[str], episodes: int = 200, *, workers: int = 1) -> dict[str, Any]:
    rows = [bench_family(f, episodes, workers=workers) for f in families]
    return {"machine": machine(), "case_types": list(CASE_TYPES), "rows": rows, "synthetic": True}


__all__ = ["bench", "bench_family", "machine"]
