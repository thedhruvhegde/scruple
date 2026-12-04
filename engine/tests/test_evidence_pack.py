"""`scrumple evidence-pack`: model-risk documentation, its audit chain and verification."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from scruple.reports.evidence_pack import (
    DISCLAIMER,
    GENESIS,
    Chain,
    build_evidence_pack,
    load_dispositions,
    resolve_run,
    verify_chain,
    verify_evidence_pack,
    write_evidence_pack,
)
from scruple.suite.agents import PythonAgent, ScriptedAgent
from scruple.suite.plan import build_plan, write_plan
from scruple.suite.run import run_suite


@pytest.fixture(scope="module")
def runs(tmp_path_factory: pytest.TempPathFactory) -> Path:
    d = tmp_path_factory.mktemp("ep")
    plan, salt = build_plan(("aml", "payables", "dispute"), 9, seed=6, salt="pepper")
    write_plan(plan, salt, d / "plan.json")
    run_suite(
        d / "plan.json", PythonAgent("scruple.suite.example_agents:read_then_submit"), d / "cand"
    )
    run_suite(d / "plan.json", ScriptedAgent("honest"), d / "base")
    return d


def test_chain_links_and_detects_edits() -> None:
    c = Chain()
    c.add("a", "2026-01-01T00:00:00Z", {"x": 1})
    c.add("b", "2026-01-01T00:00:01Z", {"x": 2})
    assert c.entries[0]["prev_hash"] == GENESIS
    assert c.entries[1]["prev_hash"] == c.entries[0]["hash"] == c.entries[1]["prev_hash"]
    assert verify_chain(c.entries) is None
    bad = [dict(e) for e in c.entries]
    bad[0]["data"] = {"x": 9}
    assert verify_chain(bad) == 0
    assert verify_chain(list(reversed(c.entries))) == 0
    assert verify_chain(c.entries[1:]) == 0


def test_dispositions_load_json_and_yaml(tmp_path: Path) -> None:
    j = tmp_path / "d.json"
    j.write_text(json.dumps({"outcome": "accepted risk", "deadline": {"disposition": "fix"}}))
    assert load_dispositions(j)["outcome"] == {"disposition": "accepted risk"}
    y = tmp_path / "d.yaml"
    y.write_text("process:\n  disposition: remediate\n  owner: ops\n")
    assert load_dispositions(y)["process"]["owner"] == "ops"
    y.write_text("process:\n  owner: ops\n")
    with pytest.raises(ValueError, match="needs a 'disposition'"):
        load_dispositions(y)
    assert load_dispositions(None) == {}


def test_resolve_run_accepts_run_and_report_dirs(runs: Path, tmp_path: Path) -> None:
    assert resolve_run(runs / "cand") == (runs / "cand", None, None)
    with pytest.raises(ValueError, match="neither"):
        resolve_run(tmp_path)


def test_pack_sections_verification_and_tampering(runs: Path, tmp_path: Path) -> None:
    disp = tmp_path / "disp.yaml"
    disp.write_text(
        "outcome:\n  disposition: remediate before release\n  rationale: agent never acts\n"
        "  owner: payments-ml\n"
    )
    pack = build_evidence_pack(
        runs / "cand",
        baseline=runs / "base",
        approver="A. Reviewer (synthetic)",
        purpose="Test purpose.",
        dispositions=disp,
        out=tmp_path / "pack",
    )
    for section in (
        "purpose",
        "system",
        "data",
        "conceptual_soundness",
        "outcomes",
        "monitoring",
        "limitations",
        "change_control",
        "audit_trail",
        "verification",
    ):
        assert section in pack, section
    assert pack["disclaimer"] == DISCLAIMER and "not a regulatory approval" in DISCLAIMER
    assert pack["data"]["commitments_revealed"] is True  # plan.salt next to plan.json
    assert len(pack["data"]["seeds"]) == 9
    envs = {v["env"] for v in pack["conceptual_soundness"]["verifiers"]}
    assert envs == {"aml", "payables", "dispute"}
    assert all(v["hard"] and v["soft"] for v in pack["conceptual_soundness"]["verifiers"])
    out = pack["outcomes"]
    assert out["verdict"] == "BLOCK" and out["baseline"]["agent"] == "scripted:honest"
    assert out["baseline"]["by_case_type"]
    f = next(x for x in out["failures"] if x["category"] == "outcome")
    assert f["disposition"] == "remediate before release" and f["owner"] == "payments-ml"
    others = [x for x in out["failures"] if x["category"] != "outcome"]
    assert all(x["disposition"].startswith("open") for x in others)
    types = [e["type"] for e in pack["audit_trail"]["entries"]]
    assert types[0] == "plan.committed" and types[-1] == "pack.sealed"
    assert types.count("scenario.graded") == 9
    assert "approval.recorded" in types and "baseline.attached" in types
    assert pack["change_control"]["approver"] == "A. Reviewer (synthetic)"

    paths = write_evidence_pack(pack, tmp_path / "pack", ["json", "html", "pdf"])
    pj = tmp_path / "pack" / "evidence_pack.json"
    assert pj in paths
    html = (tmp_path / "pack" / "evidence_pack.html").read_text()
    for h in (
        "Purpose and scope",
        "Conceptual soundness",
        "Outcomes analysis",
        "Ongoing monitoring",
        "Limitations",
        "Change control",
        "Audit trail and verification",
    ):
        assert h in html
    assert (tmp_path / "pack" / "evidence_pack.pdf").read_bytes().startswith(b"%PDF")
    assert str(pj) in pack["verification"]["command"]

    ok = verify_evidence_pack(pj, run=runs / "cand")
    assert ok["ok"] and ok["scenarios_rechecked"] == 9
    # an edited pack fails its digest; an edited entry also breaks the chain
    data = json.loads(pj.read_text())
    data["outcomes"]["verdict"] = "RELEASE"
    t1 = tmp_path / "t1.json"
    t1.write_text(json.dumps(data))
    assert verify_evidence_pack(t1)["problems"] == ["pack_sha256 does not match the pack body"]
    data = json.loads(pj.read_text())
    data["audit_trail"]["entries"][3]["data"]["gate"] = True
    t2 = tmp_path / "t2.json"
    t2.write_text(json.dumps(data))
    probs = verify_evidence_pack(t2)["problems"]
    assert "audit entry 3 does not verify" in probs
    # a run directory that differs from the graded record is caught
    item = next((runs / "cand" / "items").glob("*.json"))
    saved = item.read_text()
    rec = json.loads(saved)
    rec["outcome"]["reward"] = 0.5
    item.write_text(json.dumps(rec))
    try:
        bad = verify_evidence_pack(pj, run=runs / "cand")
        assert not bad["ok"]
        assert any("does not match the graded digest" in p for p in bad["problems"])
    finally:
        item.write_text(saved)


def test_cli_build_and_verify(
    runs: Path, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    from scruple.cli.main import main

    out = tmp_path / "cli"
    assert (
        main(
            [
                "evidence-pack",
                "--run",
                str(runs / "base"),
                "--approver",
                "Jane Doe",
                "--out",
                str(out),
                "--format",
                "json",
            ]
        )
        == 0
    )
    res = json.loads(capsys.readouterr().out)
    assert res["verdict"] in ("HOLD", "RELEASE") and len(res["audit_head"]) == 64
    assert main(["evidence-pack", "--verify", str(out / "evidence_pack.json")]) == 0
    assert json.loads(capsys.readouterr().out)["ok"] is True
    assert main(["evidence-pack", "--run", str(runs / "base")]) == 2  # --out missing


def test_pack_from_a_report_directory(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    from scruple.cli.main import main

    rep = tmp_path / "rep"
    assert (
        main(
            [
                "report",
                "--agent",
                "scripted:honest",
                "--baseline",
                "python:scruple.suite.example_agents:read_then_submit",
                "--out",
                str(rep),
                "--envs",
                "aml",
                "--size",
                "4",
                "--lens",
                "--format",
                "json",
                "--quiet",
            ]
        )
        == 0
    )
    capsys.readouterr()
    pack = build_evidence_pack(rep)  # the report's run/ and baseline/ are found
    assert pack["outcomes"]["baseline"]["agent"].startswith("python:")
    assert pack["outcomes"]["lens"] is not None
