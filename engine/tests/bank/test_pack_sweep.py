"""Heavy sweeps (`--sweep`): many seeds and agents, PDF == JSON == recomputation for each,
regrading from the run, byte-identical rebuilds, and every byte of a bundle flipped."""

from __future__ import annotations

import hashlib
import io
import re
from typing import Any

import pytest

from scruple.bank.bundle import bundle_files, zip_bytes
from scruple.bank.cli import regrade
from scruple.bank.pack import build_pack
from scruple.bank.render import ci4, f4, render_pdf
from scruple.bank.verify import read_zip, verify_files, verify_pack, verify_zip
from tests.bank import helpers as hp

pytestmark = pytest.mark.sweep

SEEDS = range(24)
AGENTS = ("mixed", "mixed-2", "read_then_submit")
CHUNKS = 64


def _pdf_text(p: dict[str, Any]) -> str:
    from pypdf import PdfReader

    pdf = render_pdf(p)
    return re.sub(
        r"\s+", " ", "\n".join(x.extract_text() or "" for x in PdfReader(io.BytesIO(pdf)).pages)
    )


@pytest.mark.parametrize("agent", AGENTS)
@pytest.mark.parametrize("seed", SEEDS)
def test_seed_sweep(seed: int, agent: str) -> None:
    n = 48
    p = hp.pack(n, 100 + seed, agent)
    res = verify_pack(p)
    assert res["ok"], res["problems"]
    # PDF == JSON
    text = _pdf_text(p)
    ov = p["validation"]["outcomes"]["overall"]
    assert f"Gate pass {ov['gate_pass']}/{ov['n']} (rate {f4(ov['gate_rate'])}" in text
    assert p["pack_sha256"] in text
    for s in p["validation"]["outcomes"]["by_env"]:
        assert ci4(s["gate_ci"]) in text
    for c in p["consumer_harm"]["timeliness"]["clocks"]:
        assert ci4(c["met_ci"]) in text
    for i in p["issues"]:
        assert i["issue_id"] in text
    # JSON == the run (regraded with Scrumple)
    rg = regrade(p, hp.run_dir(n, 100 + seed, agent), hp.run_dir(n, 100 + seed, "honest"))
    assert rg["ok"], rg["problems"]
    # rebuild is byte-identical
    again = build_pack(
        hp.run_dir(n, 100 + seed, agent),
        baseline=hp.run_dir(n, 100 + seed, "honest"),
        as_of=hp.AS_OF,
    )
    assert again == p
    assert zip_bytes(bundle_files(again), hp.AS_OF) == zip_bytes(bundle_files(p), hp.AS_OF)


@pytest.mark.parametrize("chunk", range(CHUNKS))
def test_every_byte_of_the_zip(chunk: int) -> None:
    """Every byte of the zip is a header field rebuilt from fixed rules or a byte of a
    member: a flip either breaks the layout check or changes a member (whose SHA-256 the
    verifier checks against MANIFEST.json and SHA256SUMS). One in 16 also runs the full
    verifier end to end."""
    raw = hp.zipped()
    orig = read_zip(raw)
    for pos in range(chunk, len(raw), CHUNKS):
        b = bytearray(raw)
        b[pos] ^= 0x01
        try:
            got = read_zip(bytes(b))
        except Exception:
            got = None
        assert got != orig, pos
        if (pos // CHUNKS) % 16 == 0:
            assert not verify_zip(bytes(b))["ok"], pos


@pytest.mark.parametrize("name", sorted(hp.bundle()))
@pytest.mark.parametrize("chunk", range(8))
def test_every_byte_of_every_file(name: str, chunk: int) -> None:
    """Every byte of every file, flipped: the file's SHA-256 changes (checked against
    the manifest and SHA256SUMS); one in 32 positions runs the full verifier."""
    files = hp.bundle()
    data = files[name]
    sums = {}
    for line in files["SHA256SUMS"].decode().splitlines():
        h, _, n = line.partition("  ")
        sums[n] = h
    want = sums.get(name)  # every file but SHA256SUMS itself (checked for canonical form)
    for pos in range(chunk, len(data), 8):
        b = bytearray(data)
        b[pos] ^= 0x80
        assert name == "SHA256SUMS" or hashlib.sha256(bytes(b)).hexdigest() != want
        if name == "SHA256SUMS" or (pos // 8) % 32 == 0:
            assert not verify_files({**files, name: bytes(b)})["ok"], (name, pos)


@pytest.mark.parametrize("seed", range(6))
def test_large_pack_fairness_is_exercised(seed: int) -> None:
    p = hp.pack(180, 300 + seed, "mixed-2")
    fair = p["consumer_harm"]["fairness"]
    tested = [d for d in fair["dimensions"] if d["status"] != "insufficient data"]
    assert tested, "a 180-scenario plan tests at least one dimension"
    assert verify_pack(p)["ok"]
