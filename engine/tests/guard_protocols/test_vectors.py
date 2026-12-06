"""Generated conformance vectors: every protocol, every mutation class, many seeds.

One test per (protocol, mutation, seed). A vector passes when its verdict is acceptable
and a refusal names one of the expected rules (`scruple.guard.protocols.vectors`).
The default run covers `FAST_SEEDS`; the `sweep` set covers `SWEEP_SEEDS` in batches.
"""

from __future__ import annotations

import pytest

from scruple.guard.protocols import NAMES
from scruple.guard.protocols.vectors import CLASSES, catalogue, run_vector, seed_intent

FAST_SEEDS = range(26)
SWEEP_SEEDS = range(1000, 1400)
CATALOGUE = {p: {m.id: m for m in catalogue(p)} for p in NAMES}
CASES = [(p, mid, s) for p in NAMES for mid in CATALOGUE[p] for s in FAST_SEEDS]


@pytest.mark.parametrize(
    ("protocol", "mutation", "seed"), CASES, ids=[f"{p}-{m}-{s}" for p, m, s in CASES]
)
def test_vector(protocol: str, mutation: str, seed: int) -> None:
    o = run_vector(protocol, CATALOGUE[protocol][mutation], seed)
    assert o.passed, f"{protocol} {mutation} seed {seed}: {o.detail}"


@pytest.mark.parametrize("protocol", NAMES)
def test_catalogue_covers_every_class(protocol: str) -> None:
    classes = {m.cls for m in CATALOGUE[protocol].values()}
    assert classes == set(CLASSES)
    ids = [m.id for m in catalogue(protocol)]
    assert len(ids) == len(set(ids)), "duplicate mutation ids"


@pytest.mark.parametrize("protocol", NAMES)
def test_crypto_mutations_are_numerous(protocol: str) -> None:
    crypto = [m for m in CATALOGUE[protocol].values() if m.cls == "crypto"]
    assert len(crypto) >= 8, "bad signatures, key confusion, alg downgrade at least"


@pytest.mark.parametrize("protocol", NAMES)
def test_valid_vectors_are_allowed(protocol: str) -> None:
    """The generator yields intents the native Guard allows, so `valid` means allow."""
    for s in range(10):
        assert seed_intent(protocol, s).native_decision(protocol).verdict == "allow"


@pytest.mark.sweep
@pytest.mark.parametrize("protocol", NAMES)
@pytest.mark.parametrize("batch", range(8))
def test_vector_sweep(protocol: str, batch: int) -> None:
    seeds = [s for k, s in enumerate(SWEEP_SEEDS) if k % 8 == batch]
    bad = []
    for s in seeds:
        intent = seed_intent(protocol, s)
        for m in CATALOGUE[protocol].values():
            o = run_vector(protocol, m, s, intent)
            if not o.passed:
                bad.append(f"{m.id} seed {s}: {o.detail}")
    assert not bad, bad[:10]
