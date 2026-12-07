"""Sponsor-bank program view: bank -> fintech programs -> agents, risk tiers, the
attestation workflow, monitoring status, and the per-tenant hash-chained log."""

from __future__ import annotations

import itertools
import json
from datetime import date
from pathlib import Path
from typing import Any

import pytest

from scruple.bank.programs import (
    CADENCE_DAYS,
    AgentIn,
    AttestIn,
    MonitoringIn,
    ProgramIn,
    ProgramStore,
    StoreError,
    UnknownError,
    genesis,
    risk_tier,
    verify_events,
)
from tests.bank import helpers as hp

AT = "2026-12-01T00:00:00Z"


def _prog(pid: str = "p1", **kw: Any) -> ProgramIn:
    return ProgramIn.model_validate(
        {"program_id": pid, "fintech": "Fin", "owner": "Owner O", "bank_owner": "Bank B"} | kw
    )


def _store(tmp: Path, tenant: str = "bank-a") -> ProgramStore:
    return ProgramStore(tmp, tenant)


def _ready(tmp: Path, pack: dict[str, Any] | None = None) -> ProgramStore:
    s = _store(tmp)
    s.add_program(_prog(), actor="admin", at=AT)
    s.add_agent("p1", AgentIn(agent_id="a1", spec="scripted:honest"), actor="admin", at=AT)
    s.file_pack("p1", "a1", pack or _clean(), actor="fintech", at=AT)
    return s


def _clean() -> dict[str, Any]:
    """The honest agent's pack: no open critical issues."""
    return hp.pack(12, 6, "honest", None)


def _attest(**kw: Any) -> AttestIn:
    return AttestIn.model_validate(
        {"attester": "MRM Lead", "period": "2026-Q4", "statement": "Reviewed the evidence."} | kw
    )


@pytest.mark.parametrize(
    ("consumer", "money", "autonomy", "volume", "verdict", "crit", "open_crit"),
    list(
        itertools.product(
            (True, False),
            ("none", "recommend", "initiate", "execute"),
            ("advisory", "human_approved", "autonomous"),
            ("low", "medium", "high"),
            (None, "RELEASE", "HOLD", "BLOCK"),
            (0, 1),
            (0, 2),
        )
    ),
)
def test_risk_tier_table(
    consumer: bool,
    money: str,
    autonomy: str,
    volume: str,
    verdict: str | None,
    crit: int,
    open_crit: int,
) -> None:
    t = risk_tier(
        consumer_facing=consumer,
        money_movement=money,
        autonomy=autonomy,
        volume_band=volume,
        verdict=verdict,
        critical_failures=crit,
        open_critical_issues=open_crit,
    )
    assert t["score"] == sum(f["points"] for f in t["factors"])
    assert t["tier"] == (1 if t["score"] >= 9 else 2 if t["score"] >= 5 else 3)
    # monotone: more autonomy never lowers the risk
    if autonomy != "autonomous":
        more = risk_tier(
            consumer_facing=consumer,
            money_movement=money,
            autonomy="autonomous",
            volume_band=volume,
            verdict=verdict,
            critical_failures=crit,
            open_critical_issues=open_crit,
        )
        assert more["tier"] <= t["tier"]


def test_program_lifecycle(tmp_path: Path) -> None:
    s = _ready(tmp_path)
    s.report_monitoring(
        "p1",
        MonitoringIn(agent_id="a1", episodes=500, alarms=0, window_end=date(2026, 11, 30)),
        actor="ops",
        at=AT,
    )
    s.attest("p1", _attest(), actor="mrm", at=AT)
    pf = s.portfolio(date(2026, 12, 6))
    (p,) = pf["programs"]
    assert p["attestation"]["last_period"] == "2026-Q4"
    assert p["agents"][0]["monitoring"]["status"] == "ok"
    assert p["agents"][0]["latest_pack"]["pack_sha256"] == _clean()["pack_sha256"]
    assert pf["totals"]["programs"] == 1 and pf["log"]["ok"]
    nxt = date.fromisoformat(p["attestation"]["next_due"])
    assert (nxt - date(2026, 12, 1)).days == CADENCE_DAYS[p["risk_tier"]]["attest"]


def test_attestation_refusals(tmp_path: Path) -> None:
    s = _store(tmp_path)
    s.add_program(_prog(), actor="admin", at=AT)
    with pytest.raises(StoreError, match="no agents"):
        s.attest("p1", _attest(), actor="mrm", at=AT)
    s.add_agent("p1", AgentIn(agent_id="a1", spec="x"), actor="admin", at=AT)
    with pytest.raises(StoreError, match="no evidence pack"):
        s.attest("p1", _attest(), actor="mrm", at=AT)
    s.file_pack("p1", "a1", _clean(), actor="f", at=AT)
    with pytest.raises(StoreError, match="separation of duties"):
        s.attest("p1", _attest(attester="Owner O"), actor="mrm", at=AT)
    s.attest("p1", _attest(), actor="mrm", at=AT)
    with pytest.raises(StoreError, match="already attested"):
        s.attest("p1", _attest(), actor="mrm", at=AT)
    with pytest.raises(UnknownError):
        s.attest("nope", _attest(), actor="mrm", at=AT)


def test_open_critical_issues_need_exceptions(tmp_path: Path) -> None:
    p = hp.pack()
    crit = [i["issue_id"] for i in p["issues"] if i["severity"] == "critical"]
    assert crit, "the mixed agent's pack carries critical issues"
    s = _ready(tmp_path, p)
    with pytest.raises(StoreError, match="exceptions"):
        s.attest("p1", _attest(), actor="mrm", at=AT)
    s.attest("p1", _attest(exceptions=tuple(crit)), actor="mrm", at=AT)


def test_unverified_pack_is_refused(tmp_path: Path) -> None:
    s = _store(tmp_path)
    s.add_program(_prog(), actor="a", at=AT)
    s.add_agent("p1", AgentIn(agent_id="a1", spec="x"), actor="a", at=AT)
    p = hp.pack()
    p["validation"]["outcomes"]["overall"]["gate_pass"] += 1
    with pytest.raises(StoreError, match="does not verify"):
        s.file_pack("p1", "a1", p, actor="f", at=AT)
    with pytest.raises(UnknownError):
        s.file_pack("p1", "a2", hp.pack(), actor="f", at=AT)


def test_duplicates_are_refused(tmp_path: Path) -> None:
    s = _store(tmp_path)
    s.add_program(_prog(), actor="a", at=AT)
    with pytest.raises(StoreError):
        s.add_program(_prog(), actor="a", at=AT)
    s.add_agent("p1", AgentIn(agent_id="a1", spec="x"), actor="a", at=AT)
    with pytest.raises(StoreError):
        s.add_agent("p1", AgentIn(agent_id="a1", spec="x"), actor="a", at=AT)


@pytest.mark.parametrize(
    ("days", "alarms", "want"), [(5, 0, "ok"), (45, 0, "stale"), (5, 2, "alarm")]
)
def test_monitoring_status(tmp_path: Path, days: int, alarms: int, want: str) -> None:
    from datetime import timedelta

    s = _ready(tmp_path)
    end = date(2026, 12, 6) - timedelta(days=days)
    s.report_monitoring(
        "p1",
        MonitoringIn(agent_id="a1", episodes=10, alarms=alarms, window_end=end),
        actor="ops",
        at=AT,
    )
    (p,) = s.portfolio(date(2026, 12, 6))["programs"]
    assert p["agents"][0]["monitoring"]["status"] == want


def test_overdue_attestation(tmp_path: Path) -> None:
    s = _ready(tmp_path)
    (p,) = s.portfolio(date(2027, 6, 1))["programs"]
    assert p["attestation"]["overdue"]
    assert s.portfolio(date(2027, 6, 1))["totals"]["attestations_overdue"] == 1


def test_tenants_are_isolated(tmp_path: Path) -> None:
    a = _ready(tmp_path)
    b = _store(tmp_path, "bank-b")
    assert b.state() == {} and b.portfolio(date(2026, 12, 6))["programs"] == []
    with pytest.raises(UnknownError):
        b.add_agent("p1", AgentIn(agent_id="x", spec="x"), actor="b", at=AT)
    # a log copied into another tenant does not verify there
    (tmp_path / "bank-b").mkdir(exist_ok=True)
    (tmp_path / "bank-b" / "programs.jsonl").write_bytes(a.path.read_bytes())
    assert not b.verify()["ok"]
    with pytest.raises(StoreError, match="does not verify"):
        b.add_program(_prog("p2"), actor="b", at=AT)


@pytest.mark.parametrize("tenant", ["../x", "a/b", "", ".hidden", "x" * 300])
def test_unsafe_tenant_names_are_refused(tmp_path: Path, tenant: str) -> None:
    with pytest.raises(ValueError):
        ProgramStore(tmp_path, tenant)


def test_log_tamper_is_detected(tmp_path: Path) -> None:
    s = _ready(tmp_path)
    lines = s.path.read_text().splitlines()
    for i in range(len(lines)):
        ev = [json.loads(x) for x in lines]
        ev[i]["actor"] = "mallory"
        assert verify_events(ev, "bank-a") == i
    ev = [json.loads(x) for x in lines]
    assert verify_events(ev, "bank-a") is None
    assert verify_events(ev[1:], "bank-a") == 0
    assert verify_events(ev, "bank-b") == 0
    assert genesis("bank-a") != genesis("bank-b")


@pytest.mark.parametrize(
    "bad",
    [{"program_id": "bad id"}, {"owner": ""}, {"money_movement": "teleport"}, {"x": 1}],
)
def test_bad_program_input(bad: dict[str, Any]) -> None:
    with pytest.raises(ValueError):
        _prog(**bad)


@pytest.mark.parametrize("period", ["2026-Q1", "2026-H2", "2026-12", "2026-FY"])
def test_periods(period: str) -> None:
    assert _attest(period=period).period == period


@pytest.mark.parametrize("period", ["2026", "Q1-2026", "2026-Q5", "26-Q1"])
def test_bad_periods(period: str) -> None:
    with pytest.raises(ValueError):
        _attest(period=period)
