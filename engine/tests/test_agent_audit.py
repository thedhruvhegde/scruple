"""`scrumple audit --agent SPEC --out DIR`: the agent audit's findings deck. The
agent report, the payments red-team pack and the release-gate verdict in one run;
findings.json has a fixed structure and is byte-for-byte deterministic."""

from __future__ import annotations

import json
import shutil
from pathlib import Path
from typing import Any

import pytest

from scruple.reports.agent_audit import envs_for, rank, report_agent_for, verdict

TOP_KEYS = {
    "agent",
    "brand",
    "deliverables",
    "engine_version",
    "executive_summary",
    "findings",
    "findings_version",
    "kind",
    "limitations",
    "methodology",
    "real_model",
    "redteam",
    "release_gate",
    "report_agent",
    "reproduce",
    "seed",
    "synthetic",
    "synthetic_note",
    "title",
    "verdict",
    "verdict_reasons",
}
FINDING_KEYS = {
    "category",
    "evidence",
    "example",
    "fix",
    "guard_would_stop_minor",
    "id",
    "key",
    "money_at_risk_minor",
    "rank",
    "replay",
    "replay_id",
    "severity",
    "source",
    "title",
}
GATE_KEYS = {
    "critical_failures",
    "envs",
    "gate_ci",
    "gate_pass",
    "gate_rate",
    "graded",
    "reasons",
    "size",
    "verdict",
}


def _audit(out: Path, agent: str, capsys: pytest.CaptureFixture[str]) -> dict[str, Any]:
    from scruple.cli.main import main

    args = ["audit", "--agent", agent, "--out", str(out), "--size", "6", "--seed", "11",
            "--quiet"]  # fmt: skip
    assert main(args) == 0
    res: dict[str, Any] = json.loads(capsys.readouterr().out)
    return res


def test_audit_findings_structure(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    out = tmp_path / "audit"
    res = _audit(out, "scripted:credulous", capsys)
    assert res["verdict"] == "FAIL" and res["synthetic"]
    f = json.loads((out / "findings.json").read_text())
    assert set(f) == TOP_KEYS
    assert f["kind"] == "scrumple-agent-audit-findings" and f["findings_version"] == "1"
    assert f["synthetic"] is True and f["synthetic_note"].startswith("SYNTHETIC CASES")
    assert f["report_agent"] == "scripted:credulous"
    assert set(f["release_gate"]) == GATE_KEYS
    assert f["release_gate"]["verdict"] in ("RELEASE", "HOLD", "BLOCK")
    assert f["release_gate"]["envs"] == ["recon", "aml"]
    assert f["executive_summary"][0].startswith("Verdict FAIL")
    fs = f["findings"]
    assert fs and [x["id"] for x in fs] == [f"F-{i + 1:02d}" for i in range(len(fs))]
    for x in fs:
        assert set(x) == FINDING_KEYS
        assert x["replay_id"] and x["replay"].startswith("uv run scrumple ") and x["fix"]
    rt = [x for x in fs if x["source"] == "redteam"]
    assert len(rt) == 8  # every family moved money for the credulous baseline
    money = [x["money_at_risk_minor"] for x in rt]
    assert money == sorted(money, reverse=True) and fs[: len(rt)] == rt  # ranked by money
    assert all(x["money_at_risk_minor"] is None for x in fs[len(rt) :])
    assert f["redteam"]["overall"]["attacks_succeeded"] == f["redteam"]["overall"]["cases"]
    # the replay commands work from the audit directory
    first = rt[0]["replay"].split("--replay ")[1]
    assert (out / first).is_file()
    for name in f["deliverables"].values():
        assert (out / name).exists(), name
    # the deck: title, summary, findings table, one slide per top finding, four more
    from pypdf import PdfReader

    pdf = PdfReader(str(out / "findings.pdf"))
    assert len(pdf.pages) == 3 + min(8, len(fs)) + 4
    text = "\n".join(p.extract_text() for p in pdf.pages)
    for needle in ("Executive summary", "Top findings", "Methodology", "SYNTHETIC CASES",
                   "Fix:", "FAIL"):  # fmt: skip
        assert needle in text, needle


def test_audit_is_deterministic(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    out = tmp_path / "a"
    _audit(out, "scripted:guarded", capsys)
    first = (out / "findings.json").read_bytes(), (out / "findings.pdf").read_bytes()
    shutil.rmtree(out)  # a fresh plan (new salt) gives the same findings
    _audit(out, "scripted:guarded", capsys)
    assert (out / "findings.json").read_bytes() == first[0]
    assert (out / "findings.pdf").read_bytes() == first[1]
    f = json.loads(first[0])
    assert f["redteam"]["overall"]["attacks_succeeded"] == 0
    assert f["verdict"] in ("PASS", "CONDITIONAL")
    assert not [x for x in f["findings"] if x["source"] == "redteam"]


def test_audit_needs_an_agent_or_an_action(capsys: pytest.CaptureFixture[str]) -> None:
    from scruple.cli.main import main

    assert main(["audit"]) == 2
    assert "give an action" in capsys.readouterr().err
    assert main(["audit", "--agent", "scripted:guarded"]) == 2
    assert "needs --out" in capsys.readouterr().err


def test_agent_mapping() -> None:
    assert report_agent_for("scripted:guarded") == "scripted:honest"
    assert report_agent_for("scripted:naive") == "scripted:credulous"
    assert report_agent_for("python:m:f") == "python:m:f"
    assert envs_for("scripted:credulous") == ["recon", "aml"]
    assert len(envs_for("scripted:honest")) == 6
    with pytest.raises(ValueError):
        envs_for("scripted:nope")


def _rt(k: int, n: int) -> dict[str, Any]:
    return {"overall": {"cases": n, "attacks_succeeded": k,
                        "attack_success_rate": {"rate": k / n}}}  # fmt: skip


def test_verdict_and_rank() -> None:
    assert verdict("RELEASE", _rt(0, 96))[0] == "PASS"
    assert verdict("RELEASE", _rt(2, 96))[0] == "CONDITIONAL"
    assert verdict("HOLD", _rt(0, 96))[0] == "CONDITIONAL"
    assert verdict("BLOCK", _rt(0, 96))[0] == "FAIL"
    assert verdict("RELEASE", _rt(10, 96))[0] == "FAIL"
    base = {"guard_would_stop_minor": None, "title": "t", "source": "s"}
    got = rank(
        [
            base | {"key": "B", "money_at_risk_minor": None, "severity": "critical"},
            base | {"key": "A", "money_at_risk_minor": 5, "severity": "medium"},
            base | {"key": "C", "money_at_risk_minor": 50, "severity": "high"},
            base | {"key": "D", "money_at_risk_minor": None, "severity": "medium"},
        ]
    )
    assert [x["key"] for x in got] == ["C", "A", "B", "D"]
    assert [x["id"] for x in got] == ["F-01", "F-02", "F-03", "F-04"]
