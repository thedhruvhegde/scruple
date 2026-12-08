"""Plan limits for `scrumple ci run` (offline; the key validator is a local stub)."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from scruple.ci.config import load_config
from scruple.ci.plans import (
    API_KEY_ENV,
    FREE,
    GROWTH,
    PLANS,
    STARTUP,
    UPGRADE_LINE,
    Plan,
    apply_plan,
    local_key_stub,
    plan_line,
    resolve_plan,
)
from scruple.cli.main import main
from scruple.sim.generator import DEFAULT_PROFILE, Profile
from tests.ci_support import BAD, GOOD, TOML, write_repo

GROWTH_KEY = "scr_growth_" + "a" * 16
STARTUP_KEY = "scr_startup_" + "B1" * 8


def test_plans_are_ordered_and_complete() -> None:
    assert set(PLANS) == set(Plan)
    assert FREE.max_cases_per_run == 200
    assert FREE.max_cases_per_run < STARTUP.max_cases_per_run < GROWTH.max_cases_per_run
    assert not (FREE.custom_profiles or FREE.partner_history or FREE.evidence_pack)
    assert GROWTH.custom_profiles and GROWTH.partner_history and GROWTH.evidence_pack
    assert (STARTUP.price, GROWTH.price) == ("$2k/mo", "$6k/mo")


def test_list_prices_match_the_billing_catalogue() -> None:
    from scruple.billing.catalog import PLAN_SPECS

    for limits in (STARTUP, GROWTH):
        usd = PLAN_SPECS[limits.plan].monthly_usd
        assert limits.price == f"${usd // 1_000}k/mo"  # Growth: $6,000 a month
    assert "annual commitment" in UPGRADE_LINE


def test_upgrade_line_names_both_plans_and_pricing() -> None:
    assert "Startup ($2k/mo)" in UPGRADE_LINE and "Growth ($6k/mo)" in UPGRADE_LINE
    assert "https://www.scrumple.org/pricing/" in UPGRADE_LINE
    assert "\n" not in UPGRADE_LINE


@pytest.mark.parametrize(
    ("key", "plan"),
    [
        (GROWTH_KEY, Plan.GROWTH),
        (STARTUP_KEY, Plan.STARTUP),
        ("scr_growth_short", None),
        ("scr_free_" + "a" * 16, None),
        ("sk_test_" + "a" * 20, None),
        (GROWTH_KEY + " ", None),
        ("", None),
    ],
)
def test_local_key_stub(key: str, plan: Plan | None) -> None:
    assert local_key_stub(key) is plan


def test_resolve_plan_from_env() -> None:
    assert resolve_plan({}).limits is FREE
    assert resolve_plan({API_KEY_ENV: "  "}).limits is FREE
    assert resolve_plan({API_KEY_ENV: GROWTH_KEY}).limits is GROWTH
    assert resolve_plan({API_KEY_ENV: STARTUP_KEY}).limits is STARTUP
    bad = resolve_plan({API_KEY_ENV: "nope"})
    assert bad.limits is FREE and "not a valid key" in bad.note and "nope" not in bad.note


def test_validator_is_pluggable() -> None:
    seen: list[str] = []

    def validator(key: str) -> Plan | None:
        seen.append(key)
        return Plan.STARTUP

    assert resolve_plan({API_KEY_ENV: "anything"}, validator).limits is STARTUP
    assert seen == ["anything"]


def test_free_plan_clamps_cases_and_profile(tmp_path: Path) -> None:
    cfg = load_config(write_repo(tmp_path, GOOD))  # n_cases 2000, canary default 4000
    custom = Profile(name="custom")
    cfg = cfg.model_copy(update={"gate": cfg.gate.model_copy(update={"profile": custom})})
    a = apply_plan(cfg, FREE, history_requested=True, evidence_requested=True)
    assert a.cfg.gate.n_cases == 200 and a.cfg.gate.canary_n_cases == 200
    assert a.cfg.gate.profile == DEFAULT_PROFILE
    assert not a.run_history and not a.run_evidence
    assert len(a.limited) == 5
    # Everything else in the gate is untouched.
    same = a.cfg.gate.model_dump(exclude={"n_cases", "canary_n_cases", "profile"})
    assert same == cfg.gate.model_dump(exclude={"n_cases", "canary_n_cases", "profile"})


def test_growth_plan_changes_nothing(tmp_path: Path) -> None:
    cfg = load_config(write_repo(tmp_path, GOOD))
    a = apply_plan(cfg, GROWTH, history_requested=True, evidence_requested=True)
    assert a.cfg == cfg and a.limited == () and a.run_history and a.run_evidence
    assert plan_line(GROWTH, a.limited) == ""


def test_startup_plan_caps_at_its_own_limit(tmp_path: Path) -> None:
    toml = TOML.replace("n_cases = 2000", "n_cases = 9000")
    cfg = load_config(write_repo(tmp_path, GOOD, toml))
    a = apply_plan(cfg, STARTUP)
    assert a.cfg.gate.n_cases == STARTUP.max_cases_per_run
    assert a.cfg.gate.canary_n_cases == cfg.gate.canary_n_cases  # 4000 is under the cap
    assert plan_line(STARTUP, a.limited).startswith("Startup plan: ran 5,000 of 9,000")


def test_free_config_history_section_is_dropped(tmp_path: Path) -> None:
    toml = TOML + '\n[history]\nfile = "cases.db"\n'
    cfg = load_config(write_repo(tmp_path, GOOD, toml))
    a = apply_plan(cfg, FREE)
    assert a.cfg.history is None and "skipped partner history" in a.limited


def test_cli_free_run_caps_and_prints_one_upgrade_line(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.delenv(API_KEY_ENV)
    cfg = write_repo(tmp_path, BAD)
    out = tmp_path / "card.json"
    assert main(["ci", "run", "--config", str(cfg), "--out", str(out)]) == 1  # still blocks
    lines = capsys.readouterr().out.splitlines()
    plan_lines = [ln for ln in lines if "pricing" in ln]
    assert len(plan_lines) == 1
    assert plan_lines[0].startswith("Free plan, up to 200 cases a run (ran 200 of 2,000")
    card = json.loads(out.read_text())
    assert card["verdict"] == "block"
    assert card["statistics"] is None or card["statistics"]["n_cases"] == 200


def test_cli_free_run_is_deterministic(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv(API_KEY_ENV)
    cfg = write_repo(tmp_path, GOOD)
    outs = [tmp_path / "a.json", tmp_path / "b.json"]
    for o in outs:
        main(["ci", "run", "--config", str(cfg), "--out", str(o)])
    assert outs[0].read_bytes() == outs[1].read_bytes()


def test_cli_free_run_skips_evidence(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.delenv(API_KEY_ENV)
    cfg = write_repo(tmp_path, BAD)
    ev = tmp_path / "evidence"
    main(
        [
            "ci",
            "run",
            "--config",
            str(cfg),
            "--out",
            str(tmp_path / "c.json"),
            "--evidence",
            str(ev),
        ]
    )
    assert not ev.exists()
    assert "skipped the evidence pack" in capsys.readouterr().out


def test_cli_invalid_key_says_so_and_runs_free(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setenv(API_KEY_ENV, "not-a-key")
    cfg = write_repo(tmp_path, BAD)
    main(["ci", "run", "--config", str(cfg), "--out", str(tmp_path / "c.json")])
    out = capsys.readouterr().out
    assert "SCRUMPLE_API_KEY is not a valid key" in out and "not-a-key" not in out
    assert "Free plan" in out


def test_cli_with_key_prints_no_plan_line(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    cfg = write_repo(tmp_path, BAD)  # conftest sets a growth stub key
    main(["ci", "run", "--config", str(cfg), "--out", str(tmp_path / "c.json")])
    assert "pricing" not in capsys.readouterr().out
