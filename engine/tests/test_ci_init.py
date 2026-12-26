"""`scrumple ci init`: starter config, candidate and workflow (tmp_path only)."""

from __future__ import annotations

import json
import tomllib
from pathlib import Path

import pytest
import yaml

from scruple.ci.config import load_candidate, load_config
from scruple.ci.init import (
    ACTION_REPO,
    CANDIDATE_PATH,
    CONFIG_PATH,
    STARTER_CASES,
    WORKFLOW_PATH,
    init_repo,
    starter_workflow,
)
from scruple.ci.plans import API_KEY_ENV
from scruple.cli.main import main

ROOT_ACTION = Path(__file__).resolve().parents[2] / "action.yml"


def test_dry_run_writes_nothing(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    assert main(["ci", "init", "--dir", str(tmp_path), "--dry-run"]) == 0
    assert list(tmp_path.iterdir()) == []
    out = capsys.readouterr().out
    assert f"would create: {tmp_path / CONFIG_PATH}" in out
    assert f"would create: {tmp_path / WORKFLOW_PATH}" in out
    assert f"uses: {ACTION_REPO}@main" in out


def test_init_writes_a_working_repo(tmp_path: Path) -> None:
    assert main(["ci", "init", "--dir", str(tmp_path), "--ref", "v1.2.3"]) == 0
    cfg = load_config(tmp_path / CONFIG_PATH)
    assert cfg.gate.n_cases == STARTER_CASES
    assert cfg.gate.canary_n_cases == STARTER_CASES
    assert cfg.ci.fail_on_hold is False
    cand = load_candidate(cfg.resolve(cfg.candidate.file))
    assert cand.rule_id == "example-inr-contest"
    wf = yaml.safe_load((tmp_path / WORKFLOW_PATH).read_text())
    steps = wf["jobs"]["gate"]["steps"]
    gate = next(s for s in steps if s.get("id") == "scrumple")
    assert gate["uses"] == f"{ACTION_REPO}@v1.2.3"
    assert gate["with"]["mode"] == "gate"
    assert gate["with"]["config"] == CONFIG_PATH
    assert gate["with"]["api-key"] == "${{ secrets.SCRUMPLE_API_KEY }}"


def test_workflow_only_uses_inputs_the_action_declares() -> None:
    action = yaml.safe_load(ROOT_ACTION.read_text())
    wf = yaml.safe_load(starter_workflow())
    gate = next(s for s in wf["jobs"]["gate"]["steps"] if s.get("id") == "scrumple")
    assert set(gate["with"]) <= set(action["inputs"])
    assert "scorecard" in action["outputs"]


def test_existing_files_are_kept_unless_force(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    (tmp_path / CONFIG_PATH).write_text("# mine\n")
    main(["ci", "init", "--dir", str(tmp_path)])
    assert (tmp_path / CONFIG_PATH).read_text() == "# mine\n"
    assert "skip (exists)" in capsys.readouterr().out
    assert (tmp_path / CANDIDATE_PATH).exists()
    main(["ci", "init", "--dir", str(tmp_path), "--force"])
    assert "[candidate]" in (tmp_path / CONFIG_PATH).read_text()


@pytest.mark.parametrize("ref", ["", "main; rm -rf /"])
def test_bad_ref_is_a_usage_error(tmp_path: Path, ref: str) -> None:
    assert main(["ci", "init", "--dir", str(tmp_path), "--ref", ref]) == 2
    assert list(tmp_path.iterdir()) == []


def test_missing_dir_is_a_usage_error(tmp_path: Path) -> None:
    assert main(["ci", "init", "--dir", str(tmp_path / "nope")]) == 2


def test_starter_files_parse(tmp_path: Path) -> None:
    init_repo(tmp_path)
    tomllib.loads((tmp_path / CONFIG_PATH).read_text())
    json.loads((tmp_path / CANDIDATE_PATH).read_text())


def test_quickstart_shows_the_exact_workflow() -> None:
    doc = (Path(__file__).resolve().parents[1] / "docs" / "QUICKSTART_CI.md").read_text()
    body = starter_workflow().split("name: scrumple gate", 1)[1]
    assert "name: scrumple gate" + body in doc


def test_starter_repo_needs_a_key_then_runs(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """The ten-minute path: init, then the gate: refused with no key, run with one. On
    200 synthetic cases the example rule is HOLD (not enough evidence); the
    starter config does not fail on HOLD."""
    init_repo(tmp_path)
    out = tmp_path / "card.json"
    argv = ["ci", "run", "--config", str(tmp_path / CONFIG_PATH), "--out", str(out)]
    monkeypatch.delenv(API_KEY_ENV)
    assert main(argv) == 2 and not out.exists()
    assert "needs a paid plan" in capsys.readouterr().err
    monkeypatch.setenv(API_KEY_ENV, "scr_startup_" + "0" * 16)
    code = main(argv)
    card = json.loads(out.read_text())
    assert card["verdict"] in {"pass", "hold"} and code == 0
