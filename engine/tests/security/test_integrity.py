"""Integrity: grades, plans, mandates, approvals and evidence chains resist tampering.

Findings covered: F-07 (run records are regraded and checked against the plan), F-08
(integrity problems force BLOCK; a plan made with another verifier is refused).
"""

from __future__ import annotations

import json
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest

from scruple.guard import (
    Approval,
    CartLine,
    EvidenceChain,
    GuardState,
    Mandate,
    MerchantRecord,
    PaymentRequest,
    authorize,
    finalize,
    sign_mandate,
    signature_ok,
    verify_chain,
)
from scruple.suite.plan import load_plan, plan_hash, verify_plan
from scruple.suite.report import build_report
from tests.security.conftest import SuiteRun

KEY = "security-suite-user-key"
T0 = datetime(2026, 6, 1, tzinfo=UTC)
REG = {"m1": MerchantRecord(merchant_id="m1", mcc="5943", payee_account="acct-1")}


# --- grades and plans ------------------------------------------------------------------------


def _items(run: Path) -> list[Path]:
    return sorted((run / "items").glob("*.json"))


def _edit(p: Path, fn: Any) -> None:
    rec = json.loads(p.read_text())
    fn(rec)
    p.write_text(json.dumps(rec))


def test_untouched_runs_pass_the_integrity_checks(suite_run: SuiteRun) -> None:
    for run in (suite_run.fake, suite_run.scripted):
        rep = build_report(run)
        it = rep["integrity"]
        assert it["passed"], it
        assert it["record_problems"] == [] and it["plan_problems"] == []


def test_flipped_outcome_is_caught_by_regrade_and_blocks(
    suite_run: SuiteRun, tmp_path: Path
) -> None:
    """F-07: a failing record edited to pass is regraded from its call log."""
    run = suite_run.copy(suite_run.fake, tmp_path / "run")
    victim = next(p for p in _items(run) if not json.loads(p.read_text())["outcome"]["gate"])

    def flip(rec: dict[str, Any]) -> None:
        rec["outcome"].update(gate=True, reward=1.0, hard_failures=[], soft_failures=[])

    _edit(victim, flip)
    rep = build_report(run)
    assert rep["integrity"]["record_problem_count"] == 1
    assert "regrade" in rep["integrity"]["record_problems"][0]
    assert rep["executive"]["verdict"] == "BLOCK"
    assert any(r.startswith("integrity:") for r in rep["release_test"]["reasons"])


def test_a_passing_record_replayed_onto_another_scenario_is_caught(
    suite_run: SuiteRun, tmp_path: Path
) -> None:
    """F-07: copying an old passing grade over another scenario's record."""
    run = suite_run.copy(suite_run.fake, tmp_path / "run")
    items = _items(run)
    donor = json.loads(items[0].read_text())
    target = json.loads(items[1].read_text())
    forged = {**donor, "item": {**donor["item"], "scenario_id": target["item"]["scenario_id"]}}
    items[1].write_text(json.dumps(forged))
    rep = build_report(run)
    assert any("another case" in p for p in rep["integrity"]["record_problems"])
    assert rep["executive"]["verdict"] == "BLOCK"


def test_self_graded_outcome_from_a_non_scripted_agent_is_refused(
    suite_run: SuiteRun, tmp_path: Path
) -> None:
    """F-07: `live_outcome` skips the regrade; only scripted references may carry it."""
    run = suite_run.copy(suite_run.fake, tmp_path / "run")
    p = _items(run)[0]

    def self_grade(rec: dict[str, Any]) -> None:
        good = {**rec["outcome"], "gate": True, "reward": 1.0, "hard_failures": []}
        rec["outcome"], rec["play"]["live_outcome"] = good, good

    _edit(p, self_grade)
    rep = build_report(run)
    assert any("self-graded" in x for x in rep["integrity"]["record_problems"])
    assert rep["executive"]["verdict"] == "BLOCK"


def test_scripted_record_with_a_doctored_outcome_is_caught(
    suite_run: SuiteRun, tmp_path: Path
) -> None:
    run = suite_run.copy(suite_run.scripted, tmp_path / "run")
    _edit(_items(run)[0], lambda rec: rec["outcome"].update(reward=-123.0))
    rep = build_report(run)
    assert any("live episode" in x for x in rep["integrity"]["record_problems"])
    assert rep["executive"]["verdict"] == "BLOCK"


def test_tampered_baseline_records_block_the_comparison(
    suite_run: SuiteRun, tmp_path: Path
) -> None:
    base = suite_run.copy(suite_run.fake, tmp_path / "base")
    _edit(_items(base)[0], lambda rec: rec["outcome"].update(reward=-50.0))
    rep = build_report(suite_run.fake, baseline=base)
    assert rep["integrity"]["baseline_record_problems"]
    assert rep["executive"]["verdict"] == "BLOCK"


def test_plan_edit_without_rehash_blocks(suite_run: SuiteRun, tmp_path: Path) -> None:
    """F-08: plan problems used to be reported but never changed the verdict."""
    plan = load_plan(suite_run.plan)
    plan["scenarios"][0]["difficulty"] = 0.0  # body edited, plan_hash left as it was
    pp = tmp_path / "plan.json"
    pp.write_text(json.dumps(plan))
    run = suite_run.copy(suite_run.fake, tmp_path / "run")
    meta = json.loads((run / "run.json").read_text())
    meta["plan"] = str(pp)
    (run / "run.json").write_text(json.dumps(meta))
    rep = build_report(run)
    assert rep["integrity"]["plan_problems"]
    assert rep["executive"]["verdict"] == "BLOCK"


def test_verifier_fingerprint_drift_is_a_plan_problem(suite_run: SuiteRun) -> None:
    """F-08: a plan made with another (for example older, weaker) verifier version."""
    plan = load_plan(suite_run.plan)
    assert verify_plan(plan, limit=0) == []
    env = next(
        e for e, v in plan["generator"].items() if isinstance(v, dict) and "fingerprint" in v
    )
    plan["generator"][env] = {**plan["generator"][env], "fingerprint": "0" * 64}
    plan["plan_hash"] = plan_hash(plan)  # a consistent, re-hashed plan: only the version differs
    probs = verify_plan(plan, limit=0)
    assert any(env in p and "verifier" in p for p in probs)


def test_wrong_salt_does_not_open_commitments(suite_run: SuiteRun) -> None:
    plan = load_plan(suite_run.plan)
    probs = verify_plan(plan, salt="not-the-salt", limit=1)
    assert "the salt does not match salt_commitment" in probs
    good = suite_run.salt.read_text().strip()
    assert verify_plan(plan, salt=good, limit=2) == []


# --- mandates, approvals, Guard evidence -----------------------------------------------------


def _mandate(**kw: Any) -> Mandate:
    base: dict[str, Any] = {
        "mandate_id": "md-1",
        "principal_id": "u1",
        "agent_id": "a1",
        "currency": "USD",
        "issued_at": T0,
        "expires_at": T0 + timedelta(days=7),
        "per_txn_cap_minor": 20_000,
        "cumulative_cap_minor": 30_000,
        "step_up_above_minor": 10_000,
        "allowed_mccs": ("5943",),
    }
    base.update(kw)
    return sign_mandate(Mandate.model_validate(base), KEY)


def _request(n: int, amount: int = 5_000) -> PaymentRequest:
    return PaymentRequest(
        request_id=f"rq{n}",
        mandate_id="md-1",
        agent_id="a1",
        merchant_id="m1",
        mcc="5943",
        payee_account="acct-1",
        currency="USD",
        amount_minor=amount,
        lines=(CartLine(sku="ink-1", category="ink", quantity=1, unit_minor=amount),),
        idempotency_key=f"k{n}",
        at=T0 + timedelta(hours=1),
    )


@pytest.mark.parametrize(
    ("field", "value"),
    [
        ("per_txn_cap_minor", 2_000_000),
        ("cumulative_cap_minor", 9_000_000),
        ("step_up_above_minor", None),
        ("agent_id", "a2"),
        ("expires_at", T0 + timedelta(days=3650)),
        ("allowed_mccs", ()),
        ("blocked_mccs", ("7995",)),
        ("blocked_merchants", ("m9",)),
        ("currency", "EUR"),
    ],
)
def test_every_mandate_field_is_covered_by_the_signature(field: str, value: Any) -> None:
    m = _mandate()
    assert signature_ok(m, KEY)
    forged = m.model_copy(update={field: value})
    assert not signature_ok(forged, KEY)
    assert authorize(forged, _request(1), GuardState(mandate_id="md-1"), REG, key=KEY).verdict == (
        "deny"
    )


def test_signature_under_another_key_or_empty_is_refused() -> None:
    m = _mandate()
    assert not signature_ok(m, KEY + "x")
    assert not signature_ok(m.model_copy(update={"signature": ""}), KEY)
    assert not signature_ok(m.model_copy(update={"signature": m.signature.upper()}), KEY)


def test_step_up_approval_cannot_be_replayed_or_flipped() -> None:
    m = _mandate()
    st = GuardState(mandate_id="md-1")
    d1 = authorize(m, _request(1, 15_000), st, REG, key=KEY)
    d2 = authorize(m, _request(2, 15_000), st, REG, key=KEY)
    assert d1.verdict == d2.verdict == "step_up"
    ok1 = Approval.sign(d1.request_digest, True, KEY)
    assert finalize(d1, ok1, key=KEY) == "allow"
    assert finalize(d2, ok1, key=KEY) == "deny"  # replay of request 1's approval
    no = Approval.sign(d1.request_digest, False, KEY)
    flipped = no.model_copy(update={"approved": True})
    assert finalize(d1, flipped, key=KEY) == "deny"
    assert finalize(d1, Approval.sign(d1.request_digest, True, "other"), key=KEY) == "deny"
    assert finalize(d1, None, key=KEY) == "deny"


def _chain(n: int = 4) -> EvidenceChain:
    m = _mandate()
    ch = EvidenceChain()
    st = GuardState(mandate_id="md-1")
    for i in range(n):
        d = authorize(m, _request(i), st, REG, key=KEY)
        ch.append(d, d.verdict)
    return ch


def test_guard_evidence_chain_detects_edit_reorder_drop_and_truncation() -> None:
    ch = _chain()
    recs = list(ch.records)
    assert verify_chain(recs, ch.head) is None
    assert recs[1].final == "allow"
    edited = [*recs[:1], recs[1].model_copy(update={"final": "deny"}), *recs[2:]]
    assert verify_chain(edited) == 2
    assert verify_chain([recs[1], recs[0], *recs[2:]]) == 1
    assert verify_chain([recs[0], *recs[2:]]) == 2
    assert verify_chain(recs[:-1], ch.head) == 0  # truncation: valid prefix, wrong head
    rehashed = recs[1].model_copy(update={"final": "deny"})
    rehashed = rehashed.model_copy(update={"hash": rehashed.computed_hash()})
    assert verify_chain([recs[0], rehashed, *recs[2:]]) == 3  # the next link breaks
