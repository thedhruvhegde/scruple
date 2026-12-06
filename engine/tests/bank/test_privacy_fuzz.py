"""Import fuzzing: arbitrary bytes and adversarial rows either import or fail with an
ingest error, and no planted card number, email or raw identifier survives into the
summary or the imported cases."""

from __future__ import annotations

import csv
import io
import json

import pytest
from hypothesis import given, settings
from hypothesis import strategies as st

from scruple.bank.privacy import HistoryConfig, redacted_import, synthetic_export
from scruple.ingest.errors import IngestError

KEY = b"fuzz-key-0123456789abcdef"
_, CFG = synthetic_export(20, 0)
HEADER = ["case_id", "charge", "merchant", "amount", "ccy", "status", "why", "opened", "scheme"]
STATUS = sorted(CFG.import_config.status_map)
REASONS = sorted(CFG.import_config.reason_map)
PANS = ["4242 4242 4242 4242", "5555-5555-5555-4444", "378282246310005", "4000056655665556"]
EMAILS = ["ada@example.com", "x.y+z@bank.co.uk", "first.last@sub.example.org"]

pii = st.sampled_from(PANS + EMAILS)
text = st.text(
    st.characters(blacklist_categories=("Cs",), blacklist_characters="\x00"), max_size=30
)


def _csv(rows: list[list[str]]) -> str:
    buf = io.StringIO()
    w = csv.writer(buf, lineterminator="\n")
    w.writerow(HEADER)
    w.writerows(rows)
    return buf.getvalue()


@st.composite
def row(draw: st.DrawFn) -> list[str]:
    planted = draw(pii)
    where = draw(st.sampled_from(["case_id", "charge", "merchant"]))
    vals = {
        "case_id": draw(st.from_regex(r"dp_[a-z0-9]{6}", fullmatch=True)),
        "charge": draw(st.from_regex(r"ch_[a-z0-9]{6}", fullmatch=True)),
        "merchant": draw(text),
        "amount": f"{draw(st.integers(1, 10**7)) / 100:.2f}",
        "ccy": "USD",
        "status": draw(st.sampled_from(STATUS)),
        "why": draw(st.sampled_from(REASONS)),
        "opened": f"2026-0{draw(st.integers(1, 9))}-1{draw(st.integers(0, 9))}",
        "scheme": draw(st.sampled_from(["visa", "mastercard"])),
    }
    vals[where] = f"{vals[where]} {planted}"
    return [vals[h] for h in HEADER]


@settings(max_examples=200, deadline=None)
@given(st.lists(row(), min_size=1, max_size=12))
def test_planted_pii_never_survives(rows: list[list[str]]) -> None:
    data = _csv(rows)
    try:
        imp = redacted_import(data, CFG.import_config, key=KEY)
    except IngestError:
        return
    blob = json.dumps(imp.summary) + "".join(c.model_dump_json() for c in imp.cases)
    for p in PANS + EMAILS:
        assert p not in blob
    digits = [p.replace(" ", "").replace("-", "") for p in PANS]
    for d in digits:
        assert d not in blob
    for r in rows:
        assert r[0] not in blob and r[1] not in blob


@settings(max_examples=300, deadline=None)
@given(st.binary(max_size=2_000))
def test_arbitrary_bytes_import_or_fail_cleanly(data: bytes) -> None:
    try:
        imp = redacted_import(data, CFG.import_config, key=KEY)
    except IngestError:
        return
    assert imp.summary["rows_read"] >= imp.summary["cases"]


@settings(max_examples=150, deadline=None)
@given(st.lists(st.lists(text, min_size=9, max_size=9), max_size=10))
def test_arbitrary_cells_import_or_fail_cleanly(rows: list[list[str]]) -> None:
    try:
        imp = redacted_import(_csv(rows), CFG.import_config, key=KEY)
    except IngestError:
        return
    assert imp.summary["rows_failed"] + imp.summary["cases"] == imp.summary["rows_read"]
    assert len(imp.summary["failed_rows"]) <= imp.summary["rows_failed"]


@settings(max_examples=100, deadline=None)
@given(st.lists(row(), min_size=1, max_size=8))
def test_jsonl_import(rows: list[list[str]]) -> None:
    lines = "\n".join(json.dumps(dict(zip(HEADER, r, strict=True))) for r in rows)
    try:
        imp = redacted_import(lines, CFG.import_config, key=KEY, jsonl=True)
    except IngestError:
        return
    blob = json.dumps(imp.summary) + "".join(c.model_dump_json() for c in imp.cases)
    for p in PANS + EMAILS:
        assert p not in blob


@pytest.mark.parametrize("seed", range(40))
def test_synthetic_exports_import_completely(seed: int) -> None:
    text_, cfg = synthetic_export(60, seed)
    assert isinstance(cfg, HistoryConfig)
    imp = redacted_import(text_, cfg.import_config, key=KEY)
    assert imp.summary["cases"] == 60 and imp.summary["rows_failed"] == 0
    blob = json.dumps(imp.summary) + "".join(c.model_dump_json() for c in imp.cases)
    assert "@example.com" not in blob and "4242" not in blob
