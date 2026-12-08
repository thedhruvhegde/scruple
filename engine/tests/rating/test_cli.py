"""`scrumple rating run | from | verify`."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from scruple.cli.main import main
from scruple.rating.models import Rating, load_rating

Baselines = dict[str, tuple[Rating, Path]]
KEY = "22" * 32


@pytest.fixture(autouse=True)
def _env(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("SCRUMPLE_RATING_KEY", KEY)
    monkeypatch.delenv("SCRUMPLE_API_KEY", raising=False)


def test_run_then_verify(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    out = tmp_path / "r"
    argv = ["rating", "run", "--agent", "scripted:guarded", "--out", str(out), "--size", "small",
            "--as-of", "2026-12-01", "--quiet"]  # fmt: skip
    assert main(argv) == 0
    summary = json.loads(capsys.readouterr().out)
    assert summary["grade"] == "AA" and summary["expected_loss_per_1m_usd"]["label"]
    for f in ("rating.json", "rating_certificate.pdf", "rating.jws", "issuer.jwk.json"):
        assert (out / f).exists()
    assert (out / "release" / "run" / "run.json").exists()
    assert (out / "redteam" / "redteam_payments.json").exists()
    r = load_rating((out / "rating.json").read_text())
    assert r.issuer.key == "configured" and r.reproduce[0].startswith("uv run scrumple rating run")
    kid = json.loads((out / "issuer.jwk.json").read_text())["kid"]
    assert main(["rating", "verify", str(out / "rating.json"), "--at", "2026-12-02",
                 "--trust", kid]) == 0  # fmt: skip
    assert capsys.readouterr().out.startswith("valid: ")
    assert main(["rating", "verify", str(out), "--at", "2027-06-01"]) == 1  # expired
    assert "EXPIRED" in capsys.readouterr().out


def test_from_artefacts_with_guard_evidence(
    baselines: Baselines, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    d = baselines["credulous"][1]
    guard = tmp_path / "decisions.jsonl"
    rows = [{"verdict": "allow", "amount_minor": 10_000, "reasons": []}] * 70
    guard.write_text("".join(json.dumps(r) + "\n" for r in rows))
    out = tmp_path / "f"
    argv = ["rating", "from", "--ci", str(d / "release"), "--redteam", str(d / "redteam"),
            "--guard", str(guard), "--out", str(out), "--agent", "scripted:credulous",
            "--as-of", "2026-12-01"]  # fmt: skip
    assert main(argv) == 0
    r = load_rating((out / "rating.json").read_text())
    assert {e.source for e in r.evidence} == {"release", "redteam", "guard"}
    assert r.dimension("mandate").n == 70 and r.dimension("mandate").k == 0
    assert r.grade in ("CCC", "CC", "C")  # clean Guard data does not rescue a credulous agent
    capsys.readouterr()
    assert main(["rating", "verify", str(out / "rating.json"), "--json", "--at", "2026-12-02"]) == 0
    assert json.loads(capsys.readouterr().out)["ok"]


def test_verify_fails_on_a_tampered_file(baselines: Baselines, tmp_path: Path) -> None:
    doc = json.loads((baselines["credulous"][1] / "rating.json").read_text())
    doc["grade"] = doc["display_grade"] = "AAA"
    p = tmp_path / "rating.json"
    p.write_text(json.dumps(doc))
    assert main(["rating", "verify", str(p), "--at", "2026-12-02"]) == 1


def test_bank_evidence_build_with_a_rating(baselines: Baselines, tmp_path: Path) -> None:
    d = baselines["guarded"][1]
    out = tmp_path / "pack"
    argv = ["evidence", "build", "--run", str(d / "release"), "--out", str(out),
            "--as-of", "2026-12-02", "--rating", str(d)]  # fmt: skip
    assert main(argv) == 0
    pack = json.loads((out / "evidence_pack.json").read_text())
    assert pack["rating"]["binds_run"]
    assert main(["evidence", "verify", str(out / "evidence_bundle.zip")]) == 0


def test_usage_errors_exit_2(tmp_path: Path) -> None:
    assert main(["rating", "from", "--out", str(tmp_path / "x")]) == 2
    bad = tmp_path / "card.json"
    bad.write_text(json.dumps({"verdict": "pass", "rule_id": "r", "checks": []}))
    assert main(["rating", "from", "--ci", str(bad), "--out", str(tmp_path / "y"),
                 "--agent", "a"]) == 2  # fmt: skip
    assert main(["rating", "from", "--redteam", str(tmp_path), "--out", str(tmp_path / "z"),
                 "--agent", "a"]) == 2  # fmt: skip
