"""Tamper detection.

1. Byte flips: flipping any byte of any file in a bundle, or of the bundle zip, makes
   verification fail. The default run flips a deterministic spread of positions in every
   file (plus the first and last bytes); the `sweep` run flips every byte of every file.
2. Forged packs: a value in a recomputable section is changed and every digest is
   recomputed (what a forger who rewrites the hashes would do); the recomputation from
   the scenario rows still catches it.
"""

from __future__ import annotations

import copy
from collections.abc import Iterator
from typing import Any

import pytest

from scruple.bank.verify import verify_files, verify_pack, verify_zip
from tests.bank import helpers as hp

PER_FILE = 150
ZIP_POSITIONS = 300


def _positions(size: int, k: int) -> list[int]:
    if size <= k:
        return list(range(size))
    step = size / k
    pos = {int(i * step) for i in range(k)} | {0, 1, size - 2, size - 1}
    return sorted(p for p in pos if 0 <= p < size)


def _file_cases(k: int) -> list[tuple[str, int]]:
    return [
        (name, p) for name, data in sorted(hp.bundle().items()) for p in _positions(len(data), k)
    ]


def _flip(data: bytes, pos: int, mask: int = 0x01) -> bytes:
    b = bytearray(data)
    b[pos] ^= mask
    return bytes(b)


def test_untampered_bundle_verifies() -> None:
    assert verify_files(hp.bundle())["ok"]
    assert verify_zip(hp.zipped())["ok"]


@pytest.mark.parametrize(("name", "pos"), _file_cases(PER_FILE), ids=lambda x: str(x))
def test_byte_flip_in_a_bundle_file_is_detected(name: str, pos: int) -> None:
    files = hp.bundle()
    files[name] = _flip(files[name], pos)
    res = verify_files(files)
    assert not res["ok"]
    assert res["problems"]


@pytest.mark.parametrize("pos", _positions(len(hp.zipped()), ZIP_POSITIONS))
def test_byte_flip_in_the_zip_is_detected(pos: int) -> None:
    assert not verify_zip(_flip(hp.zipped(), pos))["ok"]


@pytest.mark.parametrize("mask", [0x01, 0x02, 0x04, 0x08, 0x10, 0x20, 0x40, 0x80])
@pytest.mark.parametrize("name", sorted(hp.bundle()))
def test_every_bit_of_a_file_head_is_covered(name: str, mask: int) -> None:
    files = hp.bundle()
    for pos in range(min(16, len(files[name]))):
        f2 = dict(files)
        f2[name] = _flip(files[name], pos, mask)
        assert not verify_files(f2)["ok"], (name, pos, mask)


@pytest.mark.parametrize("name", sorted(hp.bundle()))
def test_removed_or_extra_file_is_detected(name: str) -> None:
    files = hp.bundle()
    del files[name]
    assert not verify_files(files)["ok"]
    files = hp.bundle()
    files[name + ".extra"] = files[name]
    assert not verify_files(files)["ok"]


@pytest.mark.parametrize("name", sorted(hp.bundle()))
def test_truncated_or_extended_file_is_detected(name: str) -> None:
    files = hp.bundle()
    files[name] = files[name][:-1]
    assert not verify_files(files)["ok"]
    files = hp.bundle()
    files[name] = files[name] + b"\n"
    assert not verify_files(files)["ok"]


# --- forged packs (digests recomputed) ------------------------------------------------------


def _leaves(obj: Any, path: tuple[Any, ...] = ()) -> Iterator[tuple[tuple[Any, ...], Any]]:
    if isinstance(obj, dict):
        for k, v in obj.items():
            yield from _leaves(v, (*path, k))
    elif isinstance(obj, list):
        for i, v in enumerate(obj):
            yield from _leaves(v, (*path, i))
    else:
        yield path, obj


def _mutated(v: Any) -> Any:
    if isinstance(v, bool):
        return not v
    if isinstance(v, int):
        return v + 1
    if isinstance(v, float):
        return v + 0.01
    if isinstance(v, str):
        return v + "x"
    return 1


# Values the standalone verifier recomputes from the scenario rows. Everything else in the
# pack is bound by the digests and the chain (a forger who recomputes them must also
# rewrite the rows consistently, which `scrumple evidence verify --run` catches by
# regrading the raw call logs).
RECOMPUTED = (
    ("validation", "outcomes"),
    ("validation", "benchmark"),
    ("validation", "stress"),
    ("validation", "failures"),
    ("consumer_harm", "timeliness", "clocks"),
    ("consumer_harm", "fairness", "dimensions"),
    ("consumer_harm", "harmful_actions"),
    ("scenarios",),
)
SKIP_KEYS = {
    "title",
    "statistics",
    "honest_reference",
    "gate_rate_diff_note",
    "checks",
    "examples",
    "replay",
    "source",
    "critical_definition",
    "env",
    "dimension",
    "rest_rate",
    "rate",
    "vs",
    "reading",
}


def _forgeable() -> list[tuple[Any, ...]]:
    p = hp.pack()
    out = []
    for prefix in RECOMPUTED:
        node: Any = p
        for k in prefix:
            node = node[k]
        for path, _ in _leaves(node, prefix):
            if any(isinstance(k, str) and k in SKIP_KEYS for k in path):
                continue
            if prefix == ("scenarios",) and path[2] in (
                "index",
                "seed",
                "case_type",
                "scenario_id",
                "calls_sha256",
                "outcome_sha256",
            ):
                continue
            out.append(path)
    return out


FORGEABLE = _forgeable()


def test_forged_cases_cover_every_recomputed_section() -> None:
    tops = {p[:2] if p[0] != "scenarios" else p[:1] for p in FORGEABLE}
    assert len(FORGEABLE) > 500
    assert ("validation", "outcomes") in tops and ("scenarios",) in tops


@pytest.mark.parametrize("path", FORGEABLE, ids=lambda p: ".".join(map(str, p)))
def test_forged_value_is_caught_by_recomputation(path: tuple[Any, ...]) -> None:
    p = hp.pack()
    node: Any = p
    for k in path[:-1]:
        node = node[k]
    node[path[-1]] = _mutated(node[path[-1]])
    forged = hp.reseal(p)
    res = verify_pack(forged)
    assert not res["ok"], path
    # without resealing, the digest check alone catches it
    assert not verify_pack(_unsealed(p))["ok"]


def _unsealed(p: dict[str, Any]) -> dict[str, Any]:
    return copy.deepcopy(p)


def test_reseal_of_an_untouched_pack_verifies() -> None:
    assert verify_pack(hp.reseal(hp.pack()))["ok"]


@pytest.mark.parametrize("i", range(12))
def test_dropping_or_reordering_scenarios_is_caught(i: int) -> None:
    p = hp.pack()
    p["scenarios"].pop(i)
    assert not verify_pack(hp.reseal(p))["ok"]
    p = hp.pack()
    p["scenarios"].insert(0, p["scenarios"].pop(i))
    if i:
        assert not verify_pack(hp.reseal(p))["ok"]


@pytest.mark.parametrize("i", range(40))
def test_chain_entry_edits_are_caught(i: int) -> None:
    p = hp.pack()
    entries = p["audit_trail"]["entries"]
    e = entries[i % len(entries)]
    e["at"] = "1999-01-01T00:00:00Z"
    assert not verify_pack(p)["ok"]
