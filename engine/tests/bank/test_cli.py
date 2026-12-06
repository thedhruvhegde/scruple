"""CLI contracts for `scrumple controls | evidence | bank`: every subcommand documents
its options, refuses unknown ones, and the end-to-end flows exit as documented."""

from __future__ import annotations

import argparse
import json
from pathlib import Path
from typing import Any

import pytest

from scruple.bank.privacy import synthetic_export
from scruple.cli.main import build_parser, main
from tests.bank import helpers as hp

COMMANDS = [
    ["controls", "list"],
    ["controls", "map"],
    ["controls", "gaps"],
    ["evidence", "build"],
    ["evidence", "verify"],
    ["evidence", "diff"],
    ["bank", "program", "add"],
    ["bank", "program", "add-agent"],
    ["bank", "program", "file"],
    ["bank", "program", "monitor"],
    ["bank", "program", "status"],
    ["bank", "program", "attest"],
    ["bank", "program", "verify"],
]


def _sub(path: list[str]) -> argparse.ArgumentParser:
    p: argparse.ArgumentParser = build_parser()
    for name in path:
        (sp,) = [a for a in p._actions if isinstance(a, argparse._SubParsersAction)]
        p = sp.choices[name]
    return p


@pytest.mark.parametrize("cmd", COMMANDS, ids=" ".join)
def test_help_documents_every_option(cmd: list[str], capsys: pytest.CaptureFixture[str]) -> None:
    with pytest.raises(SystemExit) as e:
        main([*cmd, "--help"])
    assert e.value.code == 0
    out = capsys.readouterr().out
    for a in _sub(cmd)._actions:
        for opt in a.option_strings:
            assert opt in out, opt
        if a.option_strings and a.help is None:
            pytest.fail(f"{opt} has no help text")


@pytest.mark.parametrize("cmd", COMMANDS, ids=" ".join)
def test_unknown_option_exits_2(cmd: list[str]) -> None:
    with pytest.raises(SystemExit) as e:
        main([*cmd, "--no-such-option"])
    assert e.value.code == 2


@pytest.mark.parametrize("group", [["controls"], ["evidence"], ["bank"], ["bank", "program"]])
def test_groups_require_a_subcommand(group: list[str], capsys: pytest.CaptureFixture[str]) -> None:
    with pytest.raises(SystemExit) as e:
        main(group)
    assert e.value.code == 2 and "required" in capsys.readouterr().err


@pytest.mark.parametrize("fmt", ["text", "json", "markdown"])
@pytest.mark.parametrize("sub", ["list", "map", "gaps"])
def test_controls_formats(sub: str, fmt: str, capsys: pytest.CaptureFixture[str]) -> None:
    assert main(["controls", sub, "--format", fmt, "--framework", "reg-e"]) == 0
    out = capsys.readouterr().out
    assert out
    if fmt == "json":
        json.loads(out)


def test_controls_unknown_framework(capsys: pytest.CaptureFixture[str]) -> None:
    assert main(["controls", "list", "--framework", "nope"]) == 2
    assert "unknown framework" in capsys.readouterr().err


def test_controls_map_writes_docs(tmp_path: Path) -> None:
    assert main(["controls", "map", "--out", str(tmp_path)]) == 0
    assert (tmp_path / "README.md").exists() and (tmp_path / "reg-e.md").exists()


def _run(argv: list[str], capsys: pytest.CaptureFixture[str]) -> tuple[int, str]:
    code = main(argv)
    return code, capsys.readouterr().out


def test_evidence_build_verify_diff(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    run, base = hp.run_dir(12, 6, "mixed"), hp.run_dir(12, 6, "honest")
    text, cfg = synthetic_export(120, 1)
    (tmp_path / "h.csv").write_text(text)
    import yaml

    (tmp_path / "h.yaml").write_text(yaml.safe_dump(cfg.model_dump(mode="json")))
    (tmp_path / "chg.yaml").write_text(
        "- change_id: c1\n  at: '2026-11-20'\n  kind: prompt\n  description: tighten wording\n"
        "  approvers: [Dana MRM]\n  gate_verdict: RELEASE\n"
    )
    monkeypatch.setenv("SCRUPLE_PSEUDONYM_KEY", "k" * 32)
    code, out = _run(
        [
            "evidence",
            "build",
            "--run",
            str(run),
            "--baseline",
            str(base),
            "--out",
            str(tmp_path / "out"),
            "--as-of",
            hp.AS_OF,
            "--history",
            str(tmp_path / "h.csv"),
            "--history-config",
            str(tmp_path / "h.yaml"),
            "--attested-by",
            "Pat Q",
            "--changes",
            str(tmp_path / "chg.yaml"),
            "--approver",
            "Lee Ops",
        ],
        capsys,
    )
    assert code == 0, out
    summary = json.loads(out)
    z = tmp_path / "out" / "evidence_bundle.zip"
    assert z.exists() and summary["scenarios"] == 12
    code, out = _run(
        ["evidence", "verify", str(z), "--run", str(run), "--baseline", str(base)], capsys
    )
    assert code == 0 and "VERIFIED" in out and "release test recomputed" in out
    code, out = _run(["evidence", "verify", str(z), "--json"], capsys)
    assert code == 0 and json.loads(out)["ok"]
    bad = tmp_path / "bad.zip"
    raw = bytearray(z.read_bytes())
    raw[100] ^= 1
    bad.write_bytes(bytes(raw))
    code, out = _run(["evidence", "verify", str(bad)], capsys)
    assert code == 1 and "NOT VERIFIED" in out
    code, out = _run(["evidence", "verify", str(z), "--run", str(base)], capsys)
    assert code == 1
    code, out = _run(
        ["evidence", "diff", str(tmp_path / "out" / "evidence_pack.json"), str(z)], capsys
    )
    assert code == 0 and json.loads(out)["same_run"]
    pack = json.loads((tmp_path / "out" / "evidence_pack.json").read_text())
    assert pack["privacy"]["import_summary"]["cases"] == 120
    assert "c1" in [e["change_id"] for e in pack["change_log"]["entries"]]
    code, out = _run(["controls", "gaps", "--pack", str(z), "--format", "json"], capsys)
    assert code == 0 and json.loads(out)["against_pack"]


def test_evidence_build_needs_history_config(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    (tmp_path / "h.csv").write_text("x\n")
    code = main(
        [
            "evidence",
            "build",
            "--run",
            str(hp.run_dir(12, 6, "mixed")),
            "--out",
            str(tmp_path / "o"),
            "--history",
            str(tmp_path / "h.csv"),
        ]
    )
    assert code == 2 and "--history-config" in capsys.readouterr().err


def test_evidence_build_bad_run(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    assert main(["evidence", "build", "--run", str(tmp_path), "--out", str(tmp_path / "o")]) == 2


def test_bank_program_flow(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    d = ["--dir", str(tmp_path), "--tenant", "bank-a"]
    pack = tmp_path / "pack.json"
    pack.write_text(json.dumps(hp.pack(12, 6, "honest", None)))
    steps: list[tuple[list[str], int]] = [
        (
            [
                "add",
                "p1",
                "--fintech",
                "Fin",
                "--owner",
                "O",
                "--bank-owner",
                "B",
                "--product",
                "cards",
                "--volume",
                "high",
                "--at",
                "2026-11-01",
            ],
            0,
        ),
        (["add", "p1", "--fintech", "Fin", "--owner", "O", "--bank-owner", "B"], 2),
        (["add-agent", "p1", "a1", "--spec", "scripted:honest", "--env", "dispute"], 0),
        (["add-agent", "nope", "a1", "--spec", "x"], 2),
        (
            [
                "attest",
                "p1",
                "--attester",
                "MRM",
                "--period",
                "2026-Q4",
                "--statement",
                "Reviewed the evidence.",
            ],
            2,
        ),
        (["file", "p1", "a1", "--pack", str(pack)], 0),
        (
            [
                "monitor",
                "p1",
                "a1",
                "--episodes",
                "100",
                "--alarms",
                "0",
                "--window-end",
                "2026-11-30",
            ],
            0,
        ),
        (
            [
                "attest",
                "p1",
                "--attester",
                "O",
                "--period",
                "2026-Q4",
                "--statement",
                "Reviewed the evidence.",
            ],
            2,
        ),
        (
            [
                "attest",
                "p1",
                "--attester",
                "MRM",
                "--period",
                "2026-Q4",
                "--statement",
                "Reviewed the evidence.",
            ],
            0,
        ),
        (
            [
                "attest",
                "p1",
                "--attester",
                "MRM",
                "--period",
                "bad",
                "--statement",
                "Reviewed the evidence.",
            ],
            2,
        ),
        (["verify"], 0),
    ]
    for argv, want in steps:
        assert main(["bank", "program", *argv, *d]) == want, argv
        capsys.readouterr()
    code, out = _run(["bank", "program", "status", "--as-of", "2026-12-06", *d], capsys)
    st: dict[str, Any] = json.loads(out)
    assert code == 0 and st["totals"]["programs"] == 1 and st["log"]["ok"]
    code, out = _run(["bank", "program", "status", "p1", "--as-of", "2026-12-06", *d], capsys)
    assert code == 0
    assert main(["bank", "program", "status", "nope", *d]) == 2
    log = tmp_path / "bank-a" / "programs.jsonl"
    log.write_text(log.read_text().replace('"Fin"', '"Fun"'))
    assert main(["bank", "program", "verify", *d]) == 1


def test_bank_needs_a_store(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.delenv("SCRUPLE_BANK_DIR", raising=False)
    assert main(["bank", "program", "verify"]) == 2
    assert "SCRUPLE_BANK_DIR" in capsys.readouterr().err
