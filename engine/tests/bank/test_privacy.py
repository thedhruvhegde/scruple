"""Backtesting on customer data with privacy: redacted import, sim-to-real calibration on
k-suppressed aggregates, retention attestation, and the pack's privacy section."""

from __future__ import annotations

import csv
import io
import json
import re
from pathlib import Path
from typing import Any

import pytest

from scruple.bank.pack import build_pack
from scruple.bank.privacy import (
    PSEUDONYM_FIELDS,
    HistoryConfig,
    key_fingerprint,
    load_history_config,
    privacy_section,
    pseudonym,
    redacted_import,
    retention_attestation,
    synthetic_export,
)
from scruple.bank.verify import verify_pack
from tests.bank import helpers as hp

KEY = b"k" * 32


@pytest.fixture(scope="module")
def export() -> tuple[str, HistoryConfig]:
    return synthetic_export(300, 3)


@pytest.fixture(scope="module")
def section(export: tuple[str, HistoryConfig]) -> dict[str, Any]:
    text, cfg = export
    return privacy_section(
        text.encode(), cfg, key=KEY, persistent_key=True, as_of="2026-12-01", attested_by="Pat Q"
    )


def _raw_values(text: str) -> set[str]:
    rows = list(csv.DictReader(io.StringIO(text)))
    return {r[c] for r in rows for c in ("case_id", "charge", "merchant") if r[c]}


def test_no_raw_identifier_or_pii_leaves_the_import(
    export: tuple[str, HistoryConfig], section: dict[str, Any]
) -> None:
    text, _ = export
    blob = json.dumps(section)
    for v in _raw_values(text):
        assert v not in blob
    assert "@example.com" not in blob and "4242" not in blob


def test_import_summary(section: dict[str, Any]) -> None:
    s = section["import_summary"]
    assert s["rows_read"] == s["cases"] == 300 and s["rows_failed"] == 0
    assert s["redactions"]["merchant_ref:EMAIL"] > 0 and s["redactions"]["merchant_ref:PAN"] > 0
    assert s["key_fingerprint"] == key_fingerprint(KEY)
    assert s["pseudonymised_fields"] == list(PSEUDONYM_FIELDS)


def test_cases_are_pseudonymised(export: tuple[str, HistoryConfig]) -> None:
    text, cfg = export
    imp = redacted_import(text, cfg.import_config, key=KEY)
    for c in imp.cases:
        for f in PSEUDONYM_FIELDS:
            v = getattr(c, f)
            if v is not None:
                assert re.fullmatch(r"p_[a-z]{24}", v)


def test_pseudonyms_are_keyed_and_stable() -> None:
    assert pseudonym(KEY, "a") == pseudonym(KEY, "a")
    assert pseudonym(KEY, "a") != pseudonym(b"j" * 32, "a")
    assert pseudonym(KEY, "a") != pseudonym(KEY, "b")


def test_short_keys_are_refused(export: tuple[str, HistoryConfig]) -> None:
    text, cfg = export
    with pytest.raises(ValueError):
        redacted_import(text, cfg.import_config, key=b"short")


def test_calibration_uses_suppressed_aggregates(section: dict[str, Any]) -> None:
    cal = section["calibration"]
    k = cal["k"]
    for table in ("reasons", "networks"):
        assert all(v == 0 or v >= k for v in cal[table].values())
    assert cal["n_cases"] == 300
    assert cal["after_overall"] <= cal["before_overall"] or not cal["improved"]
    assert "SYNTHETIC" in cal["comparison_label"]


def test_retention(section: dict[str, Any]) -> None:
    r = section["retention"]
    assert r["delete_by"] == "2026-12-31" and r["attested_by"] == "Pat Q"
    assert "raw rows" in r["not_retained"]


@pytest.mark.parametrize("days", [0, 1, 30, 365, 3650])
def test_retention_deadline(days: int) -> None:
    r = retention_attestation(
        {"input_sha256": "x", "rows_read": 1},
        as_of="2026-02-28",
        retention_days=days,
        purpose="p",
        attested_by=None,
        k=10,
    )
    from datetime import date, timedelta

    assert r["delete_by"] == (date(2026, 2, 28) + timedelta(days=days)).isoformat()


def test_ephemeral_key_has_no_fingerprint(export: tuple[str, HistoryConfig]) -> None:
    text, cfg = export
    imp = redacted_import(text, cfg.import_config, key=KEY, persistent_key=False)
    assert imp.summary["key_fingerprint"] is None
    assert "ephemeral" in imp.summary["key_note"]


def test_history_config_round_trip(tmp_path: Path, export: tuple[str, HistoryConfig]) -> None:
    import yaml

    _, cfg = export
    p = tmp_path / "h.yaml"
    p.write_text(yaml.safe_dump(cfg.model_dump(mode="json")))
    assert load_history_config(p) == cfg


def test_pack_with_privacy_section_verifies(section: dict[str, Any]) -> None:
    p = build_pack(hp.run_dir(12, 6, "mixed"), as_of=hp.AS_OF, privacy=section)
    assert p["privacy"] == section
    assert verify_pack(p)["ok"]
    sealed = p["audit_trail"]["entries"][-1]["data"]["sections"]
    assert "privacy" in sealed
    rows = {r["control_id"]: r for r in p["controls"]["controls"]}
    assert all(not r["evidence_missing"] for r in rows.values() if "A-PRIVACY" in str(r))
    q = json.loads(json.dumps(p))
    q["privacy"]["retention"]["attested_by"] = "Someone Else"
    assert not verify_pack(q)["ok"]
