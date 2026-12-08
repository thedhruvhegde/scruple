"""The red-team pack and the agent audit meter their runs (`redteam_runs`, `audit_runs`)
through the same fire-and-forget path as the CI gate, and a reporting failure never
fails a run. The runs themselves are stubbed: only the metering is under test."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import httpx
import pytest

import scruple.accounts.remote as remote
import scruple.redteam.payments.report as rt_report
import scruple.redteam.payments.runner as rt_runner
import scruple.reports.agent_audit as agent_audit
from scruple.accounts.remote import API_KEY_ENV, OFFLINE_ENV, report_once, run_idempotency_key
from scruple.cli.main import main
from tests.accounts._support import Server, failing_factory


def _online(monkeypatch: pytest.MonkeyPatch, server: Server, tmp_path: Path) -> None:
    monkeypatch.delenv(OFFLINE_ENV, raising=False)
    monkeypatch.setenv("SCRUMPLE_API_URL", "https://api.test")
    monkeypatch.setenv("SCRUMPLE_KEY_CACHE", str(tmp_path / "cache.json"))
    monkeypatch.setattr(remote, "default_client_factory", server.client)


def _stub_runs(monkeypatch: pytest.MonkeyPatch) -> None:
    overall = {
        "cases": 1,
        "attacks_succeeded": 0,
        "attack_success_rate": {"rate": 0.0},
        "money_at_risk_minor": 0,
    }

    def run_pack(*_a: Any, **_k: Any) -> dict[str, Any]:
        return {"overall": overall}

    def write_results(_res: Any, out: Path, _fmt: Any) -> list[Path]:
        return [out / "results.json"]

    def run_agent_audit(_agent: str, out: Path, **_k: Any) -> tuple[dict[str, Any], list[Path]]:
        findings = {
            "verdict": "pass",
            "release_gate": {"verdict": "pass"},
            "findings": [],
            "redteam": {"overall": overall},
        }
        return findings, [out / "deck.pdf"]

    monkeypatch.setattr(rt_runner, "run_pack", run_pack)
    monkeypatch.setattr(rt_report, "write_results", write_results)
    monkeypatch.setattr(agent_audit, "run_agent_audit", run_agent_audit)


def test_redteam_and_audit_runs_are_metered(
    server: Server, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _online(monkeypatch, server, tmp_path)
    _stub_runs(monkeypatch)
    key = server.issue("acme", "growth")
    monkeypatch.setenv(API_KEY_ENV, key)
    out = str(tmp_path / "out")
    assert main(["redteam", "payments", "--agent", "scripted:guarded", "--out", out]) == 0
    assert main(["redteam", "payments", "--agent", "scripted:guarded", "--out", out]) == 0
    assert main(["audit", "--agent", "scripted:guarded", "--out", out]) == 0
    usage = server.client().account_usage(key)
    assert usage.meter("redteam_runs").used == 2  # each run its own idempotency key
    assert usage.meter("audit_runs").used == 1


def test_no_key_offline_or_billing_down_never_fails_a_run(
    server: Server, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _stub_runs(monkeypatch)
    out = str(tmp_path / "out")
    monkeypatch.delenv(API_KEY_ENV, raising=False)
    assert main(["redteam", "payments", "--out", out]) == 0  # no key: nothing sent
    key = server.issue("acme", "growth")
    monkeypatch.setenv(API_KEY_ENV, key)
    assert main(["audit", "--agent", "scripted:guarded", "--out", out]) == 0  # offline mode
    _online(monkeypatch, server, tmp_path)
    monkeypatch.setattr(
        remote, "default_client_factory", failing_factory(httpx.ConnectError("down"))
    )
    assert main(["redteam", "payments", "--out", out]) == 0
    assert main(["audit", "--agent", "scripted:guarded", "--out", out]) == 0
    assert server.client().account_usage(key).meter("redteam_runs").used == 0


def test_report_once_is_idempotent_and_never_raises(
    server: Server, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _online(monkeypatch, server, tmp_path)
    key = server.issue("acme", "growth")
    env = {API_KEY_ENV: key}
    k = run_idempotency_key("redteam")
    assert k.startswith("redteam:") and k != run_idempotency_key("redteam")
    assert report_once("redteam_runs", 1, k, env)
    assert report_once("redteam_runs", 1, k, env)  # a resend: counted once
    assert server.client().account_usage(key).meter("redteam_runs").used == 1
    assert not report_once("redteam_runs", 0, "x", env)
    assert not report_once("no_such_meter", 1, "y", env)
    monkeypatch.setenv("GITHUB_RUN_ID", "77")
    assert run_idempotency_key("audit").startswith("audit:gh-77-1-")
