"""`scrumple guard` protocol commands, end to end through the real CLI entry point."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest

from scruple.cli.main import main
from scruple.guard.protocols import NAMES


def _json(capsys: pytest.CaptureFixture[str]) -> dict[str, Any]:
    out: dict[str, Any] = json.loads(capsys.readouterr().out)
    return out


def test_protocols_list(capsys: pytest.CaptureFixture[str]) -> None:
    assert main(["guard", "protocols", "list"]) == 0
    out = capsys.readouterr().out
    for p in NAMES:
        assert p in out
    assert "not a network certification" in out
    assert main(["guard", "protocols", "list", "--json"]) == 0
    assert [x["name"] for x in json.loads(capsys.readouterr().out)] == list(NAMES)


def test_conform(capsys: pytest.CaptureFixture[str]) -> None:
    assert main(["guard", "conform", "--protocol", "acp", "--seeds", "2"]) == 0
    assert "vectors passed" in capsys.readouterr().out
    assert (
        main(
            [
                "guard",
                "conform",
                "--protocol",
                "kyapay,visa",
                "--seeds",
                "1",
                "--class",
                "crypto",
                "--json",
            ]
        )
        == 0
    )
    rep = _json(capsys)
    assert [r["protocol"] for r in rep["reports"]] == ["kyapay", "visa"]
    assert all(set(r["classes"]) == {"crypto"} for r in rep["reports"])
    with pytest.raises(SystemExit):
        main(["guard", "conform", "--protocol", "nope"])


def test_certify_verify_badge(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("TEST_CERT_KEY", "22" * 32)
    out = tmp_path / "c"
    rc = main(
        [
            "guard",
            "certify",
            "--protocol",
            "ap2",
            "--agent",
            "scripted:careful",
            "--out",
            str(out),
            "--seeds",
            "3",
            "--conform-seeds",
            "1",
            "--key-env",
            "TEST_CERT_KEY",
            "--format",
            "json,html",
            "--quiet",
        ]
    )
    res = _json(capsys)
    assert rc == {"PASS": 0, "FAIL": 1, "CONDITIONAL": 3}[res["verdict"]]
    assert res["certificate_id"].startswith("gpc-")
    kid = res["issuer_kid"]
    cert = out / "protocol_certificate.json"
    assert main(["guard", "certificate", "verify", str(cert), "--trust", kid]) == 0
    v = _json(capsys)
    assert (
        v["ok"]
        and v["trusted"]
        and {c["check"] for c in v["checks"]}
        >= {"signature", "evidence_chain", "episodes", "badge", "badge_binding", "badge_fresh"}
    )
    assert (
        main(
            [
                "guard",
                "certificate",
                "badge",
                str(out / "badge.jws"),
                "--jwk",
                str(out / "issuer.jwk.json"),
            ]
        )
        == 0
    )
    assert _json(capsys)["status"] == "valid"
    data = json.loads(cert.read_text())
    data["verdict"] = "PASS" if data["verdict"] != "PASS" else "FAIL"
    cert.write_text(json.dumps(data))
    assert main(["guard", "certificate", "verify", str(cert)]) == 1
    assert _json(capsys)["status"] == "INVALID"


def test_certify_still_needs_a_mandate_without_protocol(tmp_path: Path) -> None:
    assert main(["guard", "certify", "--agent", "scripted:careful", "--out", str(tmp_path)]) == 2


def test_bench(capsys: pytest.CaptureFixture[str]) -> None:
    assert main(["guard", "bench", "--protocol", "acp,kyapay", "--n", "5", "--json"]) == 0
    rep = _json(capsys)
    for r in rep["protocols"]:
        assert r["checks"] == 5 and r["allowed"] == 5
        assert set(r["stages"]) == {"verify", "guard", "commit", "total"}
        assert r["stages"]["total"]["p50_us"] > 0 and r["throughput_per_s_single_process"] > 0
    assert main(["guard", "bench", "--protocol", "ap2", "--n", "3"]) == 0
    assert "p99" in capsys.readouterr().out


def test_vectors_export(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    assert (
        main(
            [
                "guard",
                "vectors",
                "export",
                "--protocol",
                "all",
                "--out",
                str(tmp_path),
                "--seeds",
                "1",
            ]
        )
        == 0
    )
    rep = _json(capsys)
    assert set(rep) == set(NAMES)
    for p in NAMES:
        lines = (tmp_path / f"{p}.jsonl").read_text().splitlines()
        assert len(lines) == rep[p]["vectors"] > 40
        v = json.loads(lines[0])
        assert (
            v["protocol"] == p
            and v["class"] == "valid"
            and v["synthetic"]
            and (v["trust"] or v["wallets"])
        )
        assert {"verdicts", "any_failed_rule"} <= set(v["expect"])
