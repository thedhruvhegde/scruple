"""The bank evidence pack with a rating: a sealed `rating` section bound to the pack's run,
the rating and its certificate in the bundle, and the standalone verifier checking both."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest

from scruple.bank.bundle import bundle_files
from scruple.bank.pack import RATING_FILE, RATING_PDF, SECTIONS, build_pack, section_digests
from scruple.bank.verify import verify_files, verify_pack
from scruple.rating.models import Rating

Baselines = dict[str, tuple[Rating, Path]]


def _pack(baselines: Baselines, name: str = "guarded") -> tuple[dict[str, Any], dict[str, bytes]]:
    d = baselines[name][1]
    doc = json.loads((d / "rating.json").read_text())
    extra = {
        RATING_FILE: (d / "rating.json").read_bytes(),
        RATING_PDF: (d / "rating_certificate.pdf").read_bytes(),
    }
    return build_pack(d / "release", as_of="2026-12-02", rating=doc), extra


def test_pack_carries_a_sealed_rating_section(baselines: Baselines) -> None:
    pack, extra = _pack(baselines)
    r = baselines["guarded"][0]
    rt = pack["rating"]
    assert "rating" in SECTIONS and "rating" in section_digests(pack)
    assert rt["rating_id"] == r.rating_id and rt["display_grade"] == r.display_grade
    assert rt["binds_run"] and rt["valid_at_as_of"] and rt["signature_status"].startswith("valid")
    assert r.signature is not None and rt["rating_sha256"] == r.signature.rating_sha256
    assert verify_pack(pack)["ok"]
    res = verify_files(bundle_files(pack, extra))
    assert res["ok"], res["problems"]
    assert res["checks"].get("rating", 0) >= 2
    assert {RATING_FILE, RATING_PDF} <= set(res["files"])


def test_without_a_rating_the_pack_is_unchanged(baselines: Baselines) -> None:
    d = baselines["guarded"][1] / "release"
    plain = build_pack(d, as_of="2026-12-02")
    rated, _ = _pack(baselines)
    assert "rating" not in plain
    assert {k: v for k, v in section_digests(rated).items() if k != "rating"} == section_digests(
        plain
    )


def test_a_rating_for_another_run_does_not_bind(baselines: Baselines) -> None:
    d = baselines["guarded"][1] / "release"
    other = json.loads((baselines["credulous"][1] / "rating.json").read_text())
    pack = build_pack(d, as_of="2026-12-02", rating=other)
    assert not pack["rating"]["binds_run"]


def test_tampered_rating_files_fail_the_bundle(baselines: Baselines) -> None:
    pack, extra = _pack(baselines)
    doc = json.loads(extra[RATING_FILE])
    doc["grade"] = "AAA"
    files = bundle_files(pack, extra | {RATING_FILE: json.dumps(doc).encode()})
    res = verify_files(files)
    assert not res["ok"] and any("sealed in the pack" in p for p in res["problems"])
    wrong_pdf = (baselines["credulous"][1] / RATING_PDF).read_bytes()
    res = verify_files(bundle_files(pack, extra | {RATING_PDF: wrong_pdf}))
    assert not res["ok"] and any("certificate" in p for p in res["problems"])
    res = verify_files(bundle_files(pack))  # the rating left out of the bundle
    assert not res["ok"] and any(RATING_FILE in p for p in res["problems"])


def test_an_unsigned_or_forged_rating_is_refused(baselines: Baselines) -> None:
    d = baselines["guarded"][1]
    doc = json.loads((d / "rating.json").read_text())
    doc.pop("signature")
    with pytest.raises(ValueError, match="signature"):
        build_pack(d / "release", as_of="2026-12-02", rating=doc)
