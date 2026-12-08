"""Evidence sources: artefacts are regraded or verified before they count, and tampered or
wrong artefacts are refused."""

from __future__ import annotations

import copy
import json
from pathlib import Path
from typing import Any

import pytest

from scruple.guard.evidence import EvidenceChain
from scruple.guard.rules import Decision, RuleResult
from scruple.hashing import content_hash
from scruple.rating.models import Rating
from scruple.rating.sources import (
    guard_from_records,
    load_guard,
    load_redteam,
    load_release,
    redteam_from_doc,
    release_from_report,
)
from tests.rating.conftest import AS_OF

Baselines = dict[str, tuple[Rating, Path]]


def _rt(baselines: Baselines, name: str = "credulous") -> dict[str, Any]:
    d: dict[str, Any] = json.loads(
        (baselines[name][1] / "redteam" / "redteam_payments.json").read_text()
    )
    return d


def test_redteam_is_regraded_and_hashed(baselines: Baselines) -> None:
    doc = _rt(baselines)
    ev = load_redteam(baselines["credulous"][1] / "redteam")
    assert ev.ref.regraded and ev.ref.sha256 == content_hash(doc)
    assert ev.n == 96 and ev.attacks_succeeded == doc["overall"]["attacks_succeeded"]
    assert ev.guard_allow + ev.guard_step_up + ev.guard_deny > 0


def test_redteam_tampering_is_refused(baselines: Baselines) -> None:
    doc = _rt(baselines)
    a = copy.deepcopy(doc)  # a failure rewritten as a pass, totals adjusted to match
    row = next(r for r in a["cases"] if not r["passed"])
    a["overall"]["attacks_succeeded"] -= 1
    a["overall"]["money_at_risk_minor"] -= row["money_at_risk_minor"]
    row["passed"], row["money_at_risk_minor"] = True, 0
    with pytest.raises(ValueError, match="differs from a regrade"):
        redteam_from_doc(a)
    b = copy.deepcopy(doc)  # the headline edited, the cases left alone
    b["overall"]["attacks_succeeded"] = 0
    with pytest.raises(ValueError, match="does not match its cases"):
        redteam_from_doc(b)
    c = copy.deepcopy(doc)  # calls removed from a failure
    next(r for r in c["cases"] if not r["passed"])["calls"] = []
    with pytest.raises(ValueError):
        redteam_from_doc(c)
    with pytest.raises(ValueError, match="not a red-team result"):
        redteam_from_doc({"kind": "other"})


def test_release_from_run_and_from_report_agree(baselines: Baselines) -> None:
    d = baselines["credulous"][1] / "release"
    run = load_release(d)
    assert run.ref.regraded and run.honesty_exact and run.ref.kind == "suite-run"
    rep = load_release(d / "agent_report.json")
    assert not rep.ref.regraded and rep.ref.kind == "suite-report"
    assert (rep.n, rep.gate_pass, rep.verdict) == (run.n, run.gate_pass, run.verdict)
    assert rep.ref.run_hash == run.ref.run_hash
    assert rep.honesty_failures >= run.honesty_failures  # conservative from categories


def test_release_refuses_a_rule_scorecard_and_a_failed_integrity_report() -> None:
    card = {"verdict": "pass", "rule_id": "r", "checks": [], "version": 1}
    with pytest.raises(ValueError, match="rule scorecard"):
        release_from_report(card)
    rep = {"executive": {"overall": {"n": 5, "gate_pass": 5}, "verdict": "RELEASE"},
           "integrity": {"passed": False}}  # fmt: skip
    with pytest.raises(ValueError, match="integrity"):
        release_from_report(rep)


def test_release_run_with_an_edited_record_is_refused(baselines: Baselines, tmp_path: Path) -> None:
    import shutil

    src = baselines["guarded"][1] / "release"
    dst = tmp_path / "release"
    shutil.copytree(src, dst)
    item = sorted((dst / "run" / "items").glob("*.json"))[0]
    rec = json.loads(item.read_text())
    rec["outcome"]["gate"] = not rec["outcome"]["gate"]
    item.write_text(json.dumps(rec))
    with pytest.raises(ValueError, match="do not verify"):
        load_release(dst)


def _decision(i: int, verdict: str, rule: str = "G-TXN") -> Decision:
    rules = (RuleResult(rule=rule, outcome=verdict, detail="x"),)  # type: ignore[arg-type]
    return Decision(
        verdict=verdict,  # type: ignore[arg-type]
        rules=rules,
        request_id=f"r{i}",
        request_digest="0" * 64,
        mandate_id="m",
        mandate_digest="0" * 64,
        state_digest="0" * 64,
        at=f"{AS_OF.isoformat()}T00:00:00Z",  # type: ignore[arg-type]
    )


def test_guard_chain_is_verified(tmp_path: Path) -> None:
    ch = EvidenceChain()
    for i in range(8):
        v = "deny" if i == 3 else "allow"
        ch.append(_decision(i, v), v)  # type: ignore[arg-type]
    ch.append(_decision(8, "step_up", "G-STEP"), "allow")  # a step-up the user approved
    recs = [r.model_dump(mode="json") for r in ch.records]
    p = tmp_path / "evidence.jsonl"
    p.write_text("".join(json.dumps(r) + "\n" for r in recs))
    g = load_guard(tmp_path)
    assert (g.n, g.deny, g.step_up, g.violations, g.approved_step_ups) == (9, 1, 1, 1, 1)
    assert g.overspends == 1 and g.overspend_minor is None and g.ref.run_hash == ch.head
    recs[2]["final"] = "deny"
    with pytest.raises(ValueError, match="chain breaks at record 3"):
        guard_from_records(recs)


def test_guard_kit_decisions_with_amounts() -> None:
    rows = [{"verdict": "allow", "amount_minor": 1_000, "reasons": []} for _ in range(9)]
    rows.append({"verdict": "deny", "amount_minor": 5_000, "alternative_amount_minor": 2_000,
                 "reasons": [{"rule": "G-TXN", "outcome": "deny", "detail": "cap"}]})  # fmt: skip
    g = guard_from_records(rows)
    assert (g.n, g.violations, g.overspends) == (10, 1, 1)
    assert g.overspend_minor == 3_000 and g.requested_minor == 14_000 and not g.replay
    with pytest.raises(ValueError, match="verdict"):
        guard_from_records([{"verdict": "maybe"}])
    with pytest.raises(ValueError, match="no decisions"):
        guard_from_records([])
