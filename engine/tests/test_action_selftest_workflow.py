"""The action self-test workflow (.github/workflows/action-selftest.yml): it parses, runs
the root action in report mode on a committed fixture config that exists and loads, pins
its actions to SHAs, and its verdict check accepts only RELEASE, HOLD or BLOCK. The
fixture itself is run once here, offline."""

from __future__ import annotations

import os
import re
import shutil
import subprocess
from pathlib import Path
from typing import Any

import pytest
import yaml

from scruple.ci.config import load_config
from scruple.ci.plans import STARTUP, resolve_plan

REPO = Path(__file__).resolve().parents[2]
WORKFLOW = REPO / ".github" / "workflows" / "action-selftest.yml"
ACTION = REPO / "action.yml"


@pytest.fixture(scope="module")
def wf() -> dict[str, Any]:
    data = yaml.safe_load(WORKFLOW.read_text())
    assert isinstance(data, dict)
    return data


def _on(wf: dict[str, Any]) -> dict[str, Any]:
    raw: dict[Any, Any] = wf
    on = raw.get("on", raw.get(True))  # PyYAML reads a bare `on` key as True
    assert isinstance(on, dict)
    return on


def _steps(wf: dict[str, Any]) -> list[dict[str, Any]]:
    steps = wf["jobs"]["selftest"]["steps"]
    assert isinstance(steps, list)
    return steps


def _gate(wf: dict[str, Any]) -> dict[str, Any]:
    return next(s for s in _steps(wf) if s.get("uses") == "./")


def test_triggers(wf: dict[str, Any]) -> None:
    on = _on(wf)
    assert "workflow_dispatch" in on
    paths = on["pull_request"]["paths"]
    assert {"action.yml", "engine/scruple/ci/**"} <= set(paths)
    assert wf["permissions"] == {"contents": "read"}


def test_runs_the_root_action_in_report_mode(wf: dict[str, Any]) -> None:
    gate = _gate(wf)
    action = yaml.safe_load(ACTION.read_text())
    assert set(gate["with"]) <= set(action["inputs"])
    assert gate["with"]["mode"] == "report" and gate["with"]["comment"] == "false"
    assert gate["id"] == "gate"
    # The gate needs a key: a stand-in, read offline by its shape.
    env = {**wf["jobs"]["selftest"]["env"], "SCRUMPLE_API_KEY": gate["with"]["api-key"]}
    assert env["SCRUMPLE_OFFLINE_KEYS"] == "1"
    assert resolve_plan(env).limits is STARTUP


def test_fixture_config_exists_and_loads(wf: dict[str, Any]) -> None:
    cfg_path = REPO / _gate(wf)["with"]["config"]
    assert cfg_path.is_file()
    assert cfg_path.is_relative_to(REPO / "engine" / "tests" / "fixtures")
    cfg = load_config(cfg_path)
    assert cfg.resolve(cfg.candidate.file).is_file()
    assert cfg.gate.n_cases <= 200  # fast in CI


def test_actions_are_pinned_to_shas(wf: dict[str, Any]) -> None:
    for s in _steps(wf):
        if "uses" in s and s["uses"] != "./":
            assert re.fullmatch(r"[\w.-]+/[\w.-]+@[0-9a-f]{40}", s["uses"]), s["uses"]
    assert any(s.get("uses", "").startswith("actions/checkout@") for s in _steps(wf))


def test_paths_it_names_exist(wf: dict[str, Any]) -> None:
    for p in _on(wf)["pull_request"]["paths"]:
        base = p.split("*", 1)[0].rstrip("/")
        assert (REPO / base).exists(), p


@pytest.mark.skipif(shutil.which("bash") is None, reason="needs bash")
@pytest.mark.parametrize(
    ("verdict", "code"), [("RELEASE", 0), ("HOLD", 0), ("BLOCK", 0), ("ERROR", 1), ("", 1)]
)
def test_verdict_check_script(wf: dict[str, Any], tmp_path: Path, verdict: str, code: int) -> None:
    check = next(s for s in _steps(wf) if s.get("name") == "check the verdict")
    assert "${{" not in check["run"]
    card = tmp_path / "card.json"
    card.write_text("{}")
    env = {**os.environ, "VERDICT": verdict, "SCORE": "88", "SCORECARD": str(card)}
    r = subprocess.run(["bash", "-c", check["run"]], env=env, capture_output=True, text=True)
    assert r.returncode == code, r.stdout + r.stderr


def test_fixture_gives_a_verdict(
    wf: dict[str, Any], tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """What the action's gate step does, offline: `scrumple ci run` on the fixture, then
    `scrumple ci outputs` (the lines it appends to $GITHUB_OUTPUT)."""
    from scruple.cli.main import main

    out = tmp_path / "card.json"
    cfg = REPO / _gate(wf)["with"]["config"]
    assert main(["ci", "run", "--config", str(cfg), "--out", str(out)]) in (0, 1)
    capsys.readouterr()
    assert main(["ci", "outputs", "--scorecard", str(out)]) == 0
    lines = dict(x.split("=", 1) for x in capsys.readouterr().out.splitlines() if "=" in x)
    assert lines["verdict"] in ("RELEASE", "HOLD", "BLOCK")
