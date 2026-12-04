"""`scrumple compare`: paired analysis, flips, the anytime-valid test, Lens shifts and
the HTML/PDF/JSON renderers."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from scruple.cli.main import main
from scruple.compare.analysis import compare_runs
from scruple.compare.report import render_html, render_pdf

V1 = "python:scruple.compare.example_agents:v1"
V2 = "python:scruple.compare.example_agents:v2"


@pytest.fixture(scope="module")
def runs(tmp_path_factory: pytest.TempPathFactory) -> Path:
    d = tmp_path_factory.mktemp("cmp")
    assert main(["compare", "--agent-a", V1, "--agent-b", V2, "--envs", "payables,commerce",
                 "--size", "40", "--out", str(d), "--lens-n", "6"]) == 0  # fmt: skip
    return d


def test_compare_finds_the_regression(runs: Path) -> None:
    rep = json.loads((runs / "compare.json").read_text())
    assert rep["pairs"] == 40
    assert rep["paired_test"]["verdict"] == "B_WORSE"
    assert rep["overall"]["reward_diff"] < 0
    assert rep["overall"]["reward_diff_ci"][1] < 0
    assert {s["name"] for s in rep["by_env"]} == {"payables", "commerce"}
    assert rep["flip_counts"].get("regression", 0) > 0
    reg = next(f for f in rep["flips"] if f["kind"] == "regression")
    assert reg["replay_b"].startswith("scrumple suite replay ")
    assert any(c["check"] == "PAY-OOB" for c in rep["newly_failing_checks"])
    assert rep["lens"]["pairs_analysed"] > 0 and rep["lens"]["act_shift"]
    assert (runs / "compare.html").read_text().count("Synthetic data") == 1
    assert (runs / "compare.pdf").read_bytes()[:4] == b"%PDF"


def test_a_run_compared_with_itself_has_no_difference(runs: Path) -> None:
    rep = compare_runs(runs / "run_a", runs / "run_a", lens_n=0)
    assert rep["overall"]["reward_diff"] == 0 and not rep["flips"]
    assert rep["paired_test"]["verdict"] in ("INCONCLUSIVE", "B_NON_INFERIOR")
    assert not rep["paired_test"]["tests"]["reward_regression"]["rejected"]
    assert "<html" in render_html(rep) and render_pdf(rep)[:4] == b"%PDF"


def test_compare_refuses_runs_on_different_plans(runs: Path, tmp_path: Path) -> None:
    plan = tmp_path / "other.json"
    assert (
        main(
            [
                "suite",
                "plan",
                "--envs",
                "commerce",
                "--size",
                "3",
                "--seed",
                "9",
                "--out",
                str(plan),
            ]
        )
        == 0
    )
    other = tmp_path / "run"
    assert (
        main(
            [
                "suite",
                "run",
                "--plan",
                str(plan),
                "--agent",
                "scripted:careful",
                "--out",
                str(other),
                "--quiet",
            ]
        )
        == 0
    )
    with pytest.raises(ValueError, match="different plans"):
        compare_runs(runs / "run_a", other)
    assert main(["compare", "--a", str(runs / "run_a"), "--out", str(tmp_path / "x")]) == 2
