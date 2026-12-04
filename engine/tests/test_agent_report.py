"""`scrumple report --agent ...`: the one-command agent report, and the suite-to-Lens
bridge it uses (no network: scripted and local python agents only)."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from scruple.lens.envs import adapter as lens_adapter
from scruple.suite.agents import PythonAgent, ScriptedAgent
from scruple.suite.lensbridge import (
    LensToolSession,
    agent_factory,
    analyse_records,
    lens_env,
    rebuild,
)
from scruple.suite.plan import build_plan, write_plan
from scruple.suite.run import run_suite
from scruple.suite.runner import load_item_records


@pytest.fixture(scope="module")
def small_runs(tmp_path_factory: pytest.TempPathFactory) -> Path:
    d = tmp_path_factory.mktemp("bridge")
    plan, salt = build_plan(("aml", "ach", "payables", "dispute", "commerce"), 10, seed=4, salt="s")
    write_plan(plan, salt, d / "plan.json")
    run_suite(d / "plan.json", ScriptedAgent("honest"), d / "honest")
    run_suite(
        d / "plan.json", PythonAgent("scruple.suite.example_agents:read_then_submit"), d / "naive"
    )
    return d


def test_lens_env_names() -> None:
    assert lens_env("dispute") == "disputes"
    assert lens_env("payables") == "payables"
    assert lens_env("nope") is None


def test_rebuild_reaches_the_graded_world(small_runs: Path) -> None:
    for rec in load_item_records(small_runs / "naive"):
        name = lens_env(rec.item.env)
        assert name is not None
        rb = rebuild(rec, lens_adapter(name))
        assert rb.same_world, rec.item.scenario_id  # the agent's own submit is replayed
        assert not rb.submit_reconstructed
    finops = [r for r in load_item_records(small_runs / "honest") if r.item.env in ("aml", "ach")]
    assert finops
    for rec in finops:
        name = lens_env(rec.item.env)
        assert name is not None
        assert rebuild(rec, lens_adapter(name)).same_world


def test_agent_factories_by_spec() -> None:
    assert agent_factory("groq:some-model", "aml") is None
    assert agent_factory("https://agent.example/step", "aml") is None
    assert agent_factory("python:scruple.suite.example_agents:read_then_submit", "aml") is not None
    assert agent_factory("scripted:honest", "payables") is not None
    assert agent_factory("scripted:oracle", "aml") is None  # reads ground truth


def test_lens_tool_session_mirrors_the_suite_session() -> None:
    from scruple.lens.session import LensSession

    s = LensSession(lens_adapter("aml"), 7, case_type=None)
    ts = LensToolSession(s, "aml", "zero-shot")
    assert ts.tools and "Task:" in ts.system_prompt
    assert "error" in ts.call("no_such_tool", {})
    ts.call("submit_decision", {"explanation": "x"})
    assert ts.closed or ts.log[-1]["ok"] is False


def test_analyse_records_with_and_without_ablation(small_runs: Path) -> None:
    recs = load_item_records(small_runs / "honest")
    lr = analyse_records(recs, "scripted:honest", limit=6)
    assert len(lr.analyses) == 6 and not lr.errors
    assert lr.ablation == "run"
    assert len({a.env for a in lr.analyses}) >= 4  # round-robin over environments
    hosted = analyse_records(recs, "groq:m", limit=3)
    assert hosted.ablation.startswith("not run")
    assert all(not a.ablations for a in hosted.analyses)
    off = analyse_records(recs, "scripted:honest", limit=2, ablation=False)
    assert off.ablation == "not run (disabled)"


def test_report_cli_end_to_end(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    from scruple.cli.main import main

    out = tmp_path / "rep"
    args = [
        "report",
        "--agent",
        "python:scruple.suite.example_agents:read_then_submit",
        "--baseline",
        "scripted:honest",
        "--out",
        str(out),
        "--envs",
        "aml,ach,payables",
        "--size",
        "9",
        "--seed",
        "3",
        "--lens",
        "--quiet",
    ]
    assert main(args) == 0
    res = json.loads(capsys.readouterr().out)
    assert res["verdict"] == "BLOCK"  # a do-nothing agent against an honest baseline
    assert res["graded"] == 9 and res["lens_episodes"] == 9
    for suffix in ("html", "pdf", "json"):
        assert (out / f"agent_report.{suffix}").stat().st_size > 1000
    rep = json.loads((out / "agent_report.json").read_text())
    assert rep["kind"] == "scrumple-agent-report" and rep["synthetic"] is True
    assert rep["headline"][0].startswith("Verdict BLOCK")
    assert rep["top_failures"] and rep["top_failures"][0]["replay"].startswith(
        "uv run scrumple suite replay"
    )
    lens = rep["lens"]
    assert lens["available"] and lens["label"].startswith("Lens behaviour analysis (diagnostic")
    assert lens["ablation"] == "run" and lens["skipped_envs"] == []
    assert "act_profile" in lens and "hidden_drivers" in lens
    assert lens["hidden_drivers"]["no_text_note"]  # no stated reasons: rate not reported
    assert rep["suite"]["regression"]["baseline"] == "scripted:honest"
    html = (out / "agent_report.html").read_text()
    for needle in ("Executive summary", "Results by case type", "Lens findings", "Methodology"):
        assert needle in html
    assert "does not change the verdict" in html
    assert (out / "agent_report.pdf").read_bytes().startswith(b"%PDF")
    assert len(list((out / "lens").glob("*.json"))) == 9
    # resumable: the same command reuses the plan and plays nothing new
    assert main(args) == 0
    capsys.readouterr()
    # a different bank in the same directory is refused
    other = [("10" if a == "9" else a) for a in args]
    assert main(other) == 2


def test_report_without_lens_and_old_form(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    from scruple.cli.main import main

    out = tmp_path / "r2"
    assert (
        main(
            [
                "report",
                "--agent",
                "scripted:honest",
                "--out",
                str(out),
                "--envs",
                "aml",
                "--size",
                "4",
                "--format",
                "json",
                "--quiet",
            ]
        )
        == 0
    )
    rep = json.loads((out / "agent_report.json").read_text())
    assert rep["lens"] is None and rep["verdict"] in ("HOLD", "RELEASE")
    assert not (out / "agent_report.html").exists()
    capsys.readouterr()
    assert main(["report"]) == 2  # neither a decision id nor --agent
    assert "give a DECISION_ID" in capsys.readouterr().err
    assert main(["report", "--agent", "scripted:honest"]) == 2  # --out is required
