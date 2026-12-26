"""The one plan table feeds the CI gate and the Guard kit unchanged; the account CLI
(`scrumple keys --api`, `scrumple usage`) drives the API."""

from __future__ import annotations

import json
from typing import Any

import pytest

from scruple.accounts import plans as table
from scruple.accounts.plans import PLAN_TABLE, Meter, PlanName, plan_spec
from scruple.ci import plans as ci
from scruple.cli.main import main
from scruple.guard.kit import plans as guard
from tests.accounts._support import Server


def test_table_is_complete_and_ordered() -> None:
    assert list(PLAN_TABLE) == list(PlanName)
    for spec in PLAN_TABLE.values():
        assert set(spec.monthly) == set(Meter)
    caps = [PLAN_TABLE[p].ci_max_cases_per_run for p in PlanName]
    assert caps == sorted(caps) and len(set(caps)) == len(caps)
    assert plan_spec("growth") is table.GROWTH
    with pytest.raises(ValueError, match="unknown plan"):
        plan_spec("platinum")
    with pytest.raises(ValueError, match="no allowance"):
        table.PlanSpec(PlanName.FREE, "$0", 1, False, False, False, {Meter.CI_CASES: 1})


def test_ci_and_guard_read_the_table() -> None:
    assert set(ci.PLANS) == set(ci.Plan) - {ci.Plan.FREE}  # no free plan for the gate
    assert table.FREE.ci_max_cases_per_run == table.FREE.included(Meter.CI_CASES) == 0
    for p in ci.PLANS:
        spec, lim = PLAN_TABLE[PlanName(p.value)], ci.PLANS[p]
        assert (lim.max_cases_per_run, lim.price) == (spec.ci_max_cases_per_run, spec.price)
        assert (lim.custom_profiles, lim.partner_history, lim.evidence_pack) == (
            spec.ci_custom_profiles,
            spec.ci_partner_history,
            spec.ci_evidence_pack,
        )
    assert guard.DEVELOPER.free_checks_per_month == table.GUARD_FREE_CHECKS_PER_MONTH
    assert guard.DEVELOPER.price_per_check_usd == table.GUARD_PRICE_PER_CHECK_USD


def _patch_clients(monkeypatch: pytest.MonkeyPatch, server: Server) -> None:
    import scruple.accounts.cli as cli

    def client(base_url: str, api_key: str | None) -> Any:
        return server.client(base_url, api_key=api_key)

    monkeypatch.setattr(cli, "_client", client)


def test_keys_cli_against_the_api(
    server: Server, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    _patch_clients(monkeypatch, server)
    monkeypatch.delenv("SCRUMPLE_ADMIN_KEY", raising=False)
    assert main(["keys", "create", "--api", "--account", "acme"]) == 2
    assert "SCRUMPLE_ADMIN_KEY" in capsys.readouterr().err
    monkeypatch.setenv("SCRUMPLE_ADMIN_KEY", server.admin["X-API-Key"])
    assert main(["keys", "create", "--api"]) == 2  # needs --account
    capsys.readouterr()
    assert main(["keys", "create", "--api", "--account", "acme", "--plan", "startup"]) == 0
    out = capsys.readouterr()
    secret = out.out.strip()
    assert secret.startswith("scr_startup_") and "only time" in out.err
    assert main(["keys", "list", "--api", "--json"]) == 0
    (listed,) = json.loads(capsys.readouterr().out)
    assert listed["account_id"] == "acme" and secret not in json.dumps(listed)
    assert main(["keys", "list", "--api"]) == 0
    assert "active" in capsys.readouterr().out
    assert main(["keys", "revoke", listed["key_id"], "--api"]) == 0
    assert "revoked" in capsys.readouterr().out
    assert main(["keys", "revoke", listed["key_id"], "--api", "--admin-key", "nope"]) == 2
    monkeypatch.setenv("SCRUMPLE_ADMIN_KEY", server.reader["X-API-Key"])
    assert main(["keys", "list", "--api"]) == 2  # not an admin
    # Without --api, `keys create` still needs --subject (the local gate keys).
    assert main(["keys", "create", "--db", ":memory:"]) == 2


def test_keys_partner_cli_sets_the_design_partner_flag(
    server: Server, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    _patch_clients(monkeypatch, server)
    monkeypatch.setenv("SCRUMPLE_ADMIN_KEY", server.admin["X-API-Key"])
    assert main(["keys", "partner", "acme"]) == 2  # needs --api
    assert "--api" in capsys.readouterr().err
    assert main(["keys", "partner", "acme", "--api"]) == 2  # no such account yet
    server.issue("acme", "startup")
    capsys.readouterr()
    assert main(["keys", "partner", "acme", "--api"]) == 0
    assert "acme (startup plan) is a design partner" in capsys.readouterr().out
    assert main(["keys", "partner", "acme", "--api", "--off", "--json"]) == 0
    assert json.loads(capsys.readouterr().out)["design_partner"] is False
    monkeypatch.setenv("SCRUMPLE_ADMIN_KEY", server.reader["X-API-Key"])
    assert main(["keys", "partner", "acme", "--api"]) == 2  # not an admin


def test_usage_cli(
    server: Server, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    _patch_clients(monkeypatch, server)
    secret = server.issue("acme", "growth")
    server.http.post(
        "/v1/usage",
        json={
            "events": [
                {
                    "meter": "ci_cases",
                    "quantity": 1200,
                    "occurred_at": "2026-12-02T00:00:00Z",
                    "idempotency_key": "r1",
                }
            ]
        },
        headers={"X-Scrumple-Key": secret},
    )
    monkeypatch.setenv("SCRUMPLE_API_KEY", secret)
    assert main(["usage"]) == 0
    out = capsys.readouterr().out
    assert "account acme (growth plan), 2026-12" in out and "1,200" in out
    assert main(["usage", "--month", "2026-11", "--json"]) == 0
    rep = json.loads(capsys.readouterr().out)
    assert rep["month"] == "2026-11" and all(m["used"] == 0 for m in rep["meters"])
    monkeypatch.setenv("SCRUMPLE_API_KEY", "")
    assert main(["usage"]) == 2
    monkeypatch.setenv("SCRUMPLE_API_KEY", "scr_growth_0123456789abcdef_" + "A" * 43)
    assert main(["usage"]) == 2
    assert "invalid account key" in capsys.readouterr().err
