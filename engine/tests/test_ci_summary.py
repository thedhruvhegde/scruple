"""Job summary and step outputs for the release-gate action."""

from __future__ import annotations

from pathlib import Path

import pytest

from scruple.ci.plans import API_KEY_ENV
from scruple.ci.summary import (
    append_job_summary,
    release_verdict,
    score,
    step_outputs,
    summary_markdown,
)
from scruple.cli.main import main
from tests.ci_support import BAD, TOML, cached_run, write_repo


def test_release_words_and_score() -> None:
    good, bad = cached_run("good").scorecard, cached_run("bad").scorecard
    assert release_verdict(good) == "RELEASE" and release_verdict(bad) == "BLOCK"
    assert score(good) == 100
    assert 0 <= score(bad) < 100
    no_checks = good.model_copy(update={"checks": ()})
    assert score(no_checks) == 0


def test_summary_is_a_markdown_table() -> None:
    card = cached_run("bad").scorecard
    md = summary_markdown(card, "Startup plan | line")
    assert md.startswith("### Scrumple release gate\n")
    assert "| Verdict | **BLOCK** |" in md
    assert f"| Score | {score(card)} (" in md
    assert "synthetic" in md
    assert "Startup plan \\| line" in md  # pipes escaped
    assert summary_markdown(card) == summary_markdown(card)


def test_append_needs_the_env_var(tmp_path: Path) -> None:
    card = cached_run("good").scorecard
    assert append_job_summary(card, env={}) is None
    target = tmp_path / "summary.md"
    target.write_text("earlier step\n")
    assert append_job_summary(card, env={"GITHUB_STEP_SUMMARY": str(target)}) == target
    text = target.read_text()
    assert text.startswith("earlier step\n") and "| Verdict | **RELEASE** |" in text


def test_ci_run_appends_summary_in_github_actions(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    summary = tmp_path / "step_summary.md"
    monkeypatch.setenv("GITHUB_STEP_SUMMARY", str(summary))
    monkeypatch.setenv(API_KEY_ENV, "scr_startup_" + "0" * 16)
    toml = TOML.replace("n_cases = 2000", "n_cases = 5001")
    cfg = write_repo(tmp_path / "repo", BAD, toml)
    assert main(["ci", "run", "--config", str(cfg), "--out", str(tmp_path / "c.json")]) == 1
    text = summary.read_text()
    assert "| Verdict | **BLOCK** |" in text
    assert (
        "Startup plan: ran 5,000 of 5,001" in text and "https://www.scrumple.org/pricing/" in text
    )


def test_ci_run_writes_no_summary_outside_actions(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.chdir(tmp_path)
    cfg = write_repo(tmp_path / "repo", BAD)
    main(["ci", "run", "--config", str(cfg), "--out", str(tmp_path / "c.json")])
    assert sorted(p.name for p in tmp_path.iterdir()) == ["c.json", "repo"]


def test_outputs_command(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    card = cached_run("bad").scorecard
    path = tmp_path / "card.json"
    path.write_text(card.to_json())
    assert main(["ci", "outputs", "--scorecard", str(path)]) == 0
    out = capsys.readouterr().out
    assert out == step_outputs(card, str(path))
    assert out.splitlines() == [
        "verdict=BLOCK",
        f"score={score(card)}",
        f"scorecard={path}",
        "exit-code=1",
    ]
