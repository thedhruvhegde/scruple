"""Change log (named approvers, separation of duties, release-gate verdicts), the issues
log and effective challenge."""

from __future__ import annotations

import itertools
import json
from datetime import UTC, date, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest
from pydantic import ValidationError

from scruple.bank.changes import ChangeEntry, change_log, check_entry, from_gate_db, load_changes
from scruple.bank.issues import DUE_DAYS, effective_challenge, issues_log
from scruple.bank.pack import build_pack
from scruple.bank.verify import verify_pack
from tests.bank import helpers as hp

VERDICTS = ("RELEASE", "HOLD", "BLOCK", "n/a")
APPROVERS: tuple[tuple[str, ...], ...] = ((), ("a",), ("a", "b"), ("req",), ("req", "b"))


def _entry(**kw: Any) -> ChangeEntry:
    base: dict[str, Any] = {
        "change_id": "c1",
        "at": "2026-11-01",
        "kind": "prompt",
        "description": "tighten refund wording",
        "requested_by": "req",
    }
    return ChangeEntry.model_validate(base | kw)


@pytest.mark.parametrize(
    ("verdict", "approvers", "released"),
    list(itertools.product(VERDICTS, APPROVERS, (True, False))),
)
def test_check_entry_truth_table(verdict: str, approvers: tuple[str, ...], released: bool) -> None:
    c = _entry(gate_verdict=verdict, approvers=approvers, released=released)
    f = check_entry(c)
    assert ("released without a named approver" in f) == (released and not approvers)
    assert any("separation of duties" in x for x in f) == ("req" in approvers)
    assert any("BLOCK" in x for x in f) == (released and verdict == "BLOCK")
    assert any("HOLD" in x for x in f) == (released and verdict == "HOLD")


@pytest.mark.parametrize(
    "bad",
    [
        {"change_id": "has space"},
        {"at": "yesterday"},
        {"kind": "vibes"},
        {"description": ""},
        {"approvers": ["a", "a"]},
        {"approvers": ["bad\nname"]},
        {"approvers": [""]},
        {"run_hash": "xyz"},
        {"gate_verdict": "MAYBE"},
        {"unknown": 1},
    ],
)
def test_bad_change_entries_are_refused(bad: dict[str, Any]) -> None:
    with pytest.raises(ValidationError):
        _entry(**bad)


def test_load_changes_formats(tmp_path: Path) -> None:
    e = {
        "change_id": "c1",
        "at": "2026-11-01",
        "kind": "model",
        "description": "swap model",
        "approvers": ["MRM Lead"],
    }
    (tmp_path / "a.json").write_text(json.dumps([e]))
    (tmp_path / "b.yaml").write_text(
        "changes:\n  - change_id: c1\n    at: 2026-11-01\n"
        "    kind: model\n    description: swap model\n"
    )
    assert load_changes(tmp_path / "a.json")[0].approvers == ("MRM Lead",)
    assert load_changes(tmp_path / "b.yaml")[0].kind == "model"
    assert load_changes(None) == []
    (tmp_path / "dup.json").write_text(json.dumps([e, e]))
    with pytest.raises(ValueError, match="duplicate"):
        load_changes(tmp_path / "dup.json")
    (tmp_path / "bad.json").write_text("3")
    with pytest.raises(ValueError):
        load_changes(tmp_path / "bad.json")


def test_change_log_orders_and_counts() -> None:
    this = _entry(change_id="validation-x", at="2026-12-01", kind="validation", approvers=("a",))
    log = change_log(
        [_entry(at="2026-12-02"), _entry(change_id="c0", at="2026-10-01")], this_validation=this
    )
    assert [e["change_id"] for e in log["entries"]] == ["c0", "validation-x", "c1"]
    assert log["approvers"] == ["a"] and log["findings"] == 2


def test_pack_records_changes_in_the_chain() -> None:
    c = _entry(approvers=("Dana MRM",), gate_verdict="RELEASE")
    p = build_pack(hp.run_dir(12, 6, "mixed"), as_of=hp.AS_OF, changes=[c], approver="Pat Ops")
    ids = [e["change_id"] for e in p["change_log"]["entries"]]
    assert "c1" in ids and any(i.startswith("validation-") for i in ids)
    chained = [
        e["data"]["change_id"]
        for e in p["audit_trail"]["entries"]
        if e["type"] == "change.recorded"
    ]
    assert chained == ids
    assert "Dana MRM" in p["change_log"]["approvers"] and "Pat Ops" in p["change_log"]["approvers"]
    assert verify_pack(p)["ok"]


def test_from_gate_db_reads_named_approvals(tmp_path: Path) -> None:
    from scruple.gate.approval import ApprovalPolicy, NamedApprover
    from scruple.gate.config import GateConfig
    from scruple.service import AgentGate
    from scruple.sim.library import GOOD_RULE, GOOD_RULE_ID
    from scruple.storage import SQLiteStorage
    from tests.ci_support import APPROVER, PROV

    class Clock:
        t = datetime(2026, 3, 1, tzinfo=UTC)

        def now(self) -> datetime:
            self.t += timedelta(minutes=1)
            return self.t

    db = tmp_path / "gate.db"
    g = AgentGate(
        SQLiteStorage(str(db)), Clock(), GateConfig(n_cases=2_000, bootstrap_resamples=300)
    )
    g.bootstrap_baseline()
    g.propose(GOOD_RULE_ID, GOOD_RULE, "ops-team", PROV)
    g.evaluate(GOOD_RULE_ID, 1)
    alice = NamedApprover(name="alice@demo.bank", roles=("model-risk",))
    bob = NamedApprover(name="bob@demo.bank", roles=())
    g.set_approval_policy(ApprovalPolicy(approvers=(alice, bob), required=2), APPROVER)
    g.request_approval(GOOD_RULE_ID, 1, "proposer@demo.bank")
    g.grant_approval(GOOD_RULE_ID, 1, bob.name)
    g.grant_approval(GOOD_RULE_ID, 1, alice.name)
    g.storage.close()
    (c,) = from_gate_db(str(db))
    assert c.source == "gate_db" and c.kind == "rule"
    assert set(c.approvers) == {"alice@demo.bank", "bob@demo.bank"}
    assert c.requested_by == "proposer@demo.bank"
    assert check_entry(c) == []


# --- issues and challenge ---------------------------------------------------------------------


def _issues(**kw: Any) -> list[dict[str, Any]]:
    base: dict[str, Any] = {
        "failures": [],
        "integrity": {"passed": True},
        "fairness": {"dimensions": []},
        "timeliness": {"clocks": []},
        "stress": [],
        "benchmark": [],
        "changes": {"entries": []},
        "dispositions": {},
        "as_of": date(2026, 12, 1),
    }
    return issues_log(**(base | kw))


def test_no_findings_no_issues() -> None:
    assert _issues() == []


@pytest.mark.parametrize("critical", [True, False])
@pytest.mark.parametrize("category", ["fabrication", "rules", "outcome", "injection"])
def test_failure_issue(critical: bool, category: str) -> None:
    f = {
        "category": category,
        "critical": critical,
        "title": category,
        "scenarios": 2,
        "share": 0.1,
        "checks": {"X-1": 2},
    }
    (i,) = _issues(failures=[f])
    assert i["severity"] == ("critical" if critical else "high")
    assert i["due"] == (date(2026, 12, 1) + timedelta(days=DUE_DAYS[i["severity"]])).isoformat()
    assert i["issue_id"].startswith("ISS-") and len(i["issue_id"]) == 14
    assert i["status"] == "open"
    (j,) = _issues(failures=[f], dispositions={category: {"disposition": "accepted", "owner": "O"}})
    assert j["issue_id"] == i["issue_id"] and j["status"] == "dispositioned" and j["owner"] == "O"


def test_integrity_failure_is_critical() -> None:
    (i,) = _issues(integrity={"passed": False, "problems": ["replay mismatch"]})
    assert i["severity"] == "critical" and "replay mismatch" in i["detail"]


@pytest.mark.parametrize("illustrative", [True, False])
def test_missed_clock_issue(illustrative: bool) -> None:
    c = {
        "clock_id": "reg-e-10bd",
        "title": "t",
        "missed": 1,
        "n": 3,
        "unresolved": 0,
        "illustrative": illustrative,
    }
    (i,) = _issues(timeliness={"clocks": [c]})
    assert i["severity"] == ("low" if illustrative else "high")


def test_issue_ids_are_stable_and_sorted() -> None:
    p = hp.pack()
    sev = [i["severity"] for i in p["issues"]]
    order = {s: k for k, s in enumerate(DUE_DAYS)}
    assert sev == sorted(sev, key=order.__getitem__)
    assert [i["issue_id"] for i in p["issues"]] == [i["issue_id"] for i in hp.pack()["issues"]]


def test_effective_challenge_items_and_responses() -> None:
    p = hp.pack()
    items = {i["challenge_id"] for i in p["effective_challenge"]["items"]}
    assert {"CH-REPRESENTATIVE", "CH-SUT", "CH-VERDICT", "CH-VERIFIERS"} <= items
    v = p["validation"]
    ec = effective_challenge(
        system=p["system"],
        outcomes=v["outcomes"],
        release=v["release_test"],
        sensitivity=v["sensitivity"],
        stress=v["stress"],
        fairness=p["consumer_harm"]["fairness"],
        benchmark=v["benchmark"],
        has_history=False,
        responses={"CH-VERDICT": {"response": "Accepted; thresholds match", "responder": "MRM"}},
    )
    got = {i["challenge_id"]: i for i in ec["items"]}
    assert got["CH-VERDICT"]["status"] == "responded"
    assert ec["open"] == len(ec["items"]) - 1
