"""The repository-root release-gate action (action.yml): structure, the flags it passes,
and the mode step run locally with bash. No network, no runner."""

from __future__ import annotations

import re
import shutil
import subprocess
from pathlib import Path
from typing import Any

import pytest
import yaml

from scruple.cli.main import build_parser

REPO = Path(__file__).resolve().parents[2]
ACTION = REPO / "action.yml"


@pytest.fixture(scope="module")
def action() -> dict[str, Any]:
    data = yaml.safe_load(ACTION.read_text())
    assert isinstance(data, dict)
    return data


def _steps(action: dict[str, Any]) -> list[dict[str, Any]]:
    steps = action["runs"]["steps"]
    assert isinstance(steps, list)
    return steps


def _step(action: dict[str, Any], name: str) -> dict[str, Any]:
    return next(s for s in _steps(action) if s.get("name") == name)


def test_marketplace_metadata(action: dict[str, Any]) -> None:
    assert {"name", "description", "author", "branding", "inputs", "outputs", "runs"} <= set(action)
    assert len(action["description"]) <= 125
    assert action["runs"]["using"] == "composite"


def test_inputs_and_outputs(action: dict[str, Any]) -> None:
    assert {"config", "candidate", "mode", "api-key", "comment"} <= set(action["inputs"])
    assert {"verdict", "score", "scorecard"} <= set(action["outputs"])
    for name, spec in action["inputs"].items():
        assert re.fullmatch(r"[a-z][a-z0-9-]*", name), name
        assert spec.get("description") and isinstance(spec["default"], str), name
    assert action["inputs"]["mode"]["default"] == "gate"
    assert action["inputs"]["api-key"]["default"] == ""
    ids = {s["id"] for s in _steps(action) if "id" in s}
    for name, spec in action["outputs"].items():
        for ref in re.findall(r"steps\.([a-z0-9_-]+)\.outputs", spec["value"]):
            assert ref in ids, (name, ref)


def test_scripts_take_inputs_through_env_only(action: dict[str, Any]) -> None:
    for step in _steps(action):
        assert ("run" in step) != ("uses" in step), step
        if "run" in step:
            assert step["shell"] == "bash"
            assert "${{" not in step["run"], step.get("name")
    uses = [s["uses"] for s in _steps(action) if "uses" in s]
    assert all(re.fullmatch(r"[\w.-]+/[\w.-]+@[0-9a-f]{40}", u) for u in uses)


def test_installs_the_engine_shipped_at_the_same_ref(action: dict[str, Any]) -> None:
    env = _step(action, "install the Scrumple engine")["env"]
    assert env["SCRUMPLE_SRC"] == "${{ github.action_path }}/engine"
    assert (REPO / "engine" / "pyproject.toml").is_file()


def test_api_key_reaches_the_engine_as_env(action: dict[str, Any]) -> None:
    assert _step(action, "run the gate")["env"]["SCRUMPLE_API_KEY"] == "${{ inputs.api-key }}"


def test_every_cli_flag_it_passes_exists(action: dict[str, Any]) -> None:
    parser = build_parser()
    scripts = "\n".join(s.get("run", "") for s in _steps(action))
    calls = {
        "run": ["--config", "--out", "--candidate"],
        "outputs": ["--scorecard"],
        "comment": ["--scorecard", "--repo", "--pr"],
    }
    for sub, flags in calls.items():
        assert f"ci {sub}" in scripts or f"(ci {sub}" in scripts, sub
        for flag in flags:
            assert flag in scripts
        args = ["ci", sub, *[x for f in flags for x in (f, "1")]]
        parser.parse_args(args)  # raises SystemExit on an unknown flag


@pytest.mark.skipif(shutil.which("bash") is None, reason="needs bash")
@pytest.mark.parametrize(
    ("mode", "verdict", "exit_code", "expected"),
    [
        ("gate", "RELEASE", "0", 0),
        ("gate", "HOLD", "0", 0),
        ("gate", "HOLD", "1", 1),
        ("gate", "BLOCK", "1", 1),
        ("report", "BLOCK", "1", 0),
        ("report", "HOLD", "1", 0),
        ("report", "ERROR", "2", 2),
        ("gate", "ERROR", "2", 2),
        ("enforce", "BLOCK", "1", 2),
    ],
)
def test_mode_step(
    action: dict[str, Any], mode: str, verdict: str, exit_code: str, expected: int
) -> None:
    script = _step(action, "apply the mode")["run"]
    env = {"SCRUMPLE_MODE": mode, "SCRUMPLE_VERDICT": verdict, "SCRUMPLE_EXIT": exit_code}
    done = subprocess.run(
        ["bash", "-c", script],
        env=env,
        capture_output=True,
        text=True,
        check=False,
    )
    assert done.returncode == expected, done.stdout + done.stderr
