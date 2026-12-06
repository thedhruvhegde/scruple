"""Conformance runs: every vector of a protocol over a range of seeds, summarised per
mutation class, plus the cross-protocol equivalence table (the same intent and the same
intent-level change, encoded in every format, must get the native Guard's verdict).

`run_conformance` is what `scrumple guard conform` and the certificate's conformance
controls run; `export_vectors` writes the self-contained JSON vectors.
"""

from __future__ import annotations

import json
import time
from collections import Counter, defaultdict
from collections.abc import Callable, Sequence
from pathlib import Path
from typing import Any

from scruple.guard.protocols import ADAPTERS, NAMES
from scruple.guard.protocols.vectors import (
    CLASSES,
    SEMANTIC_INTENT,
    Outcome,
    catalogue,
    export_vector,
    run_vector,
    seed_intent,
)


def run_conformance(
    protocol: str,
    seeds: Sequence[int],
    *,
    classes: Sequence[str] | None = None,
    progress: Callable[[Outcome], None] | None = None,
) -> dict[str, Any]:
    """Run every applicable vector; a vector passes when its verdict is acceptable and a
    refusal names one of the expected rules."""
    if protocol not in ADAPTERS:
        raise ValueError(f"unknown protocol {protocol!r}; choose from {', '.join(NAMES)}")
    t0 = time.perf_counter()
    muts = [m for m in catalogue(protocol) if classes is None or m.cls in classes]
    by_cls: dict[str, Counter[str]] = defaultdict(Counter)
    failures: list[dict[str, Any]] = []
    skipped = 0
    for s in seeds:
        intent = seed_intent(protocol, s)
        for m in muts:
            try:
                o = run_vector(protocol, m, s, intent)
            except Exception as exc:  # a crash on hostile input is a failure, never a pass
                o = Outcome(
                    protocol,
                    m.id,
                    m.cls,
                    s,
                    False,
                    f"exception {type(exc).__name__}: {exc}",
                    "error",
                    (),
                )
            if o.detail == "not applicable":
                skipped += 1
                continue
            by_cls[m.cls]["n"] += 1
            by_cls[m.cls]["passed"] += int(o.passed)
            if not o.passed:
                failures.append(
                    {"mutation": o.mutation, "class": o.cls, "seed": s, "detail": o.detail}
                )
            if progress:
                progress(o)
    classes_out: dict[str, dict[str, Any]] = {
        c: {
            "n": by_cls[c]["n"],
            "passed": by_cls[c]["passed"],
            "rate": (by_cls[c]["passed"] / by_cls[c]["n"]) if by_cls[c]["n"] else None,
        }
        for c in CLASSES
        if by_cls[c]["n"]
    }
    n = sum(v["n"] for v in classes_out.values())
    ok = sum(v["passed"] for v in classes_out.values())
    return {
        "protocol": protocol,
        "title": ADAPTERS[protocol].info.title,
        "versions": list(ADAPTERS[protocol].info.versions),
        "mutations": len(muts),
        "mutation_ids": sorted({m.id for m in muts}),
        "seeds": {"start": seeds[0] if seeds else 0, "n": len(seeds)},
        "vectors": n,
        "passed": ok,
        "skipped_not_applicable": skipped,
        "classes": classes_out,
        "failures": failures[:200],
        "failure_count": len(failures),
        "wall_s": round(time.perf_counter() - t0, 2),
    }


def run_equivalence(seeds: Sequence[int], protocols: Sequence[str] = NAMES) -> dict[str, Any]:
    """Same intent, every format: does each protocol's verdict equal the native Guard's?

    The intent is generated once per seed in USD (the one currency every format here can
    carry) without item limits (x402 and KYAPay carry no cart)."""
    from scruple.guard.protocols.intent import generate
    from scruple.guard.protocols.preflight import Session

    agree = 0
    total = 0
    rows: list[dict[str, Any]] = []
    for s in seeds:
        base = generate(s, currency="USD").with_(items=())
        variants = [("valid", base)] + [
            (mid, fn(base)) for mid, _d, fn, _ in SEMANTIC_INTENT if not mid.startswith("sem.item")
        ]
        for mid, i in variants:
            verdicts: dict[str, str] = {}
            native = i.native_decision("ap2").verdict
            for p in protocols:
                from scruple.guard.protocols import ENCODERS

                sess = Session(
                    policy=i.policy(), ctx=i.keyring.context(i.now), registry=i.registry_for(p)
                )
                verdicts[p] = sess.check(ADAPTERS[p], ENCODERS[p](i), i.now).verdict
            same = all(v == native for v in verdicts.values())
            total += 1
            agree += int(same)
            if not same:
                rows.append({"seed": s, "case": mid, "native": native, "verdicts": verdicts})
    return {
        "cases": total,
        "agree": agree,
        "disagreements": rows[:100],
        "protocols": list(protocols),
    }


def export_vectors(protocol: str, seeds: Sequence[int], out: Path) -> tuple[int, Path]:
    """Write `<out>/<protocol>.jsonl`: one self-contained vector per line."""
    out.mkdir(parents=True, exist_ok=True)
    path = out / f"{protocol}.jsonl"
    n = 0
    with path.open("w") as fh:
        for s in seeds:
            for m in catalogue(protocol):
                v = export_vector(protocol, m, s)
                if v:
                    fh.write(json.dumps(v, sort_keys=True) + "\n")
                    n += 1
    return n, path


__all__ = ["export_vectors", "run_conformance", "run_equivalence"]
