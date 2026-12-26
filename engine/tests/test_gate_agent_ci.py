"""`scrumple gate ci` / `gate comment` and the GitHub composite action that calls them
(structure only: the action never runs here, and no test talks to GitHub)."""

from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Any

import pytest
import yaml

from scruple.ci.github import Response
from scruple.gate.agent_ci import MARKER, annotation_lines, comment_markdown, decide, emit_github
from scruple.suite.agents import PythonAgent, ScriptedAgent
from scruple.suite.plan import build_plan, write_plan
from scruple.suite.run import run_suite

REPO = Path(__file__).resolve().parents[2]
ACTION = REPO / "integrations" / "github-action" / "action.yml"


@pytest.fixture(scope="module")
def runs(tmp_path_factory: pytest.TempPathFactory) -> Path:
    d = tmp_path_factory.mktemp("gate")
    plan, salt = build_plan(("aml", "ach"), 30, seed=8, salt="x")
    write_plan(plan, salt, d / "plan.json")
    run_suite(d / "plan.json", ScriptedAgent("honest"), d / "honest")
    run_suite(
        d / "plan.json", PythonAgent("scruple.suite.example_agents:read_then_submit"), d / "naive"
    )
    return d


def test_verdicts_and_exit_codes(runs: Path) -> None:
    block = decide(runs / "naive", runs / "honest")
    assert block["verdict"] == "BLOCK" and block["exit_code"] == 1
    hold = decide(runs / "honest", runs / "honest")  # identical runs: no evidence either way
    assert hold["verdict"] == "HOLD" and hold["exit_code"] == 1
    assert decide(runs / "honest", runs / "honest", on_hold="pass")["exit_code"] == 0
    rel = decide(runs / "honest", None, max_fail=0.5)
    assert rel["verdict"] == "RELEASE" and rel["exit_code"] == 0
    with pytest.raises(ValueError, match="on-hold"):
        decide(runs / "honest", None, on_hold="maybe")


def test_comment_annotations_and_github_files(runs: Path, tmp_path: Path) -> None:
    dec = decide(runs / "naive", runs / "honest")
    md = comment_markdown(dec)
    assert md.startswith(MARKER) and "**BLOCK**" in md and "| aml |" in md
    assert "uv run scrumple suite replay" in md
    notes = annotation_lines(dec)
    assert notes[0].startswith("::error title=Scrumple gate BLOCK::")
    assert all("\n" not in n for n in notes)
    assert any(n.startswith("::warning title=Wrong or costly outcome::") for n in notes)
    summary, outputs = tmp_path / "summary.md", tmp_path / "out.txt"
    env = {"GITHUB_STEP_SUMMARY": str(summary), "GITHUB_OUTPUT": str(outputs)}
    emit_github(dec, summary=None, comment_out=tmp_path / "c.md", env=env)
    assert MARKER not in summary.read_text() and "BLOCK" in summary.read_text()
    assert (tmp_path / "c.md").read_text() == md
    kv = dict(line.split("=", 1) for line in outputs.read_text().splitlines())
    assert kv["verdict"] == "BLOCK" and kv["exit-code"] == "1"
    hold = decide(runs / "honest", runs / "honest", on_hold="pass")
    assert annotation_lines(hold)[0].startswith("::warning title=Scrumple gate HOLD::")
    assert "configured to **pass**" in comment_markdown(hold)


def test_cli_github_format(
    runs: Path, tmp_path: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    from scruple.cli.main import main

    out = tmp_path / "gh_output"
    monkeypatch.setenv("GITHUB_OUTPUT", str(out))
    monkeypatch.delenv("GITHUB_STEP_SUMMARY", raising=False)
    code = main(
        [
            "gate",
            "ci",
            "--candidate",
            str(runs / "naive"),
            "--baseline",
            str(runs / "honest"),
            "--format",
            "github",
            "--summary",
            str(tmp_path / "s.md"),
            "--comment-out",
            str(tmp_path / "c.md"),
            "--report",
            str(tmp_path / "report"),
        ]
    )
    assert code == 1
    text = capsys.readouterr().out
    assert text.startswith("::error title=Scrumple gate BLOCK::")
    assert (tmp_path / "report" / "report.html").exists()
    assert "verdict=BLOCK" in out.read_text()
    assert (
        main(
            [
                "gate",
                "ci",
                "--candidate",
                str(runs / "honest"),
                "--format",
                "json",
                "--max-fail",
                "0.5",
            ]
        )
        == 0
    )
    assert json.loads(capsys.readouterr().out)["verdict"] == "RELEASE"
    assert main(["gate", "ci", "--candidate", str(tmp_path)]) == 2  # not a run


class FakeGitHub:
    def __init__(self) -> None:
        self.comments: list[dict[str, Any]] = [{"id": 5, "body": "<!-- scruple-gate -->\nrules"}]
        self.calls: list[tuple[str, str]] = []

    def request(
        self, method: str, url: str, headers: dict[str, str], body: bytes | None
    ) -> Response:
        self.calls.append((method, url))
        if method == "GET":
            return Response(200, json.dumps(self.comments))
        payload = json.loads(body or b"{}")
        if method == "POST":
            self.comments.append({"id": 77, "body": payload["body"]})
            return Response(201, json.dumps({"id": 77}))
        cid = int(url.rsplit("/", 1)[1])
        next(c for c in self.comments if c["id"] == cid)["body"] = payload["body"]
        return Response(200, "{}")


def test_gate_comment_keeps_its_own_marker(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    from scruple.cli.main import main

    fake = FakeGitHub()
    monkeypatch.setattr("scruple.ci.cli.make_transport", lambda: fake)
    monkeypatch.setenv("GITHUB_TOKEN", "t")
    body = tmp_path / "c.md"
    body.write_text("hello")
    assert main(["gate", "comment", "--body", str(body), "--repo", "a/b", "--pr", "3"]) == 0
    assert "created comment 77" in capsys.readouterr().out
    body.write_text("again")
    assert main(["gate", "comment", "--body", str(body), "--repo", "a/b", "--pr", "3"]) == 0
    assert fake.comments[0]["body"] == "<!-- scruple-gate -->\nrules"  # the rule gate's, untouched
    assert fake.comments[1]["body"] == f"{MARKER}\nagain"
    assert all(u.startswith("https://api.github.com/repos/a/b/") for _, u in fake.calls)


# --- the composite action ----------------------------------------------------------------


@pytest.fixture(scope="module")
def action() -> dict[str, Any]:
    data = yaml.safe_load(ACTION.read_text())
    assert isinstance(data, dict)
    return data


def test_action_lives_outside_workflows() -> None:
    assert ACTION.exists()
    assert ".github" not in ACTION.parts


def test_action_shape(action: dict[str, Any]) -> None:
    assert {"name", "description", "inputs", "outputs", "runs"} <= set(action)
    assert action["runs"]["using"] == "composite"
    assert action["inputs"]["agent"]["required"] is True
    for name, spec in action["inputs"].items():
        assert re.fullmatch(r"[a-z][a-z0-9-]*", name), name
        assert spec.get("description"), name
        if name != "agent":
            assert isinstance(spec.get("default"), str), name


def test_action_references_resolve(action: dict[str, Any]) -> None:
    text = ACTION.read_text()
    for ref in re.findall(r"inputs\.([a-z0-9-]+)", text):
        assert ref in action["inputs"], ref
    steps = action["runs"]["steps"]
    ids = {s["id"] for s in steps if "id" in s}
    for ref in re.findall(r"steps\.([a-z0-9_-]+)\.outputs", text):
        assert ref in ids, ref
    for spec in action["outputs"].values():
        assert spec["description"] and "steps." in spec["value"]


def test_action_steps_are_safe_and_call_the_cli(action: dict[str, Any]) -> None:
    steps = action["runs"]["steps"]
    for s in steps:
        assert ("run" in s) != ("uses" in s), s
        if "run" in s:
            assert s["shell"] == "bash"
            assert "${{" not in s["run"], s.get("name")  # inputs reach scripts through env only
    uses = [s["uses"] for s in steps if "uses" in s]
    assert all(re.fullmatch(r"[\w.-]+/[\w.-]+@[0-9a-f]{40}", u) for u in uses)  # SHA pins
    scripts = "\n".join(s.get("run", "") for s in steps)
    assert "suite plan" in scripts and "suite run" in scripts
    assert "gate ci" in scripts and "--format github" in scripts
    assert "gate comment" in scripts
    assert steps[-1]["run"].strip() == 'exit "$SCRUMPLE_EXIT"'
    comment = next(s for s in steps if s.get("name") == "comment on the pull request")
    assert comment["continue-on-error"] is True


def test_action_checks_the_key_before_running_the_agent(action: dict[str, Any]) -> None:
    assert action["inputs"]["api-key"]["required"] is True
    steps = action["runs"]["steps"]
    key = next(i for i, s in enumerate(steps) if s.get("run", "") == "scrumple gate key")
    runs = [i for i, s in enumerate(steps) if "suite run" in s.get("run", "")]
    assert len(runs) == 2 and key < min(runs)
    # The agent's own code runs in the suite steps: they never see the Scrumple key.
    holders = [s["name"] for s in steps if "SCRUMPLE_API_KEY" in s.get("env", {})]
    assert holders == ["check the API key", "gate"]


@pytest.mark.parametrize("key", [None, "nope", "scr_free_0123456789abcdef_" + "A" * 43])
def test_gate_needs_a_paid_plan(
    runs: Path,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    key: str | None,
) -> None:
    from scruple.cli.main import main

    if key is None:
        monkeypatch.delenv("SCRUMPLE_API_KEY")
    else:
        monkeypatch.setenv("SCRUMPLE_API_KEY", key)
    report = tmp_path / "report"
    argv = ["gate", "ci", "--candidate", str(runs / "honest"), "--report", str(report)]
    for cmd in (["gate", "key"], argv):
        assert main(cmd) == 2
        out = capsys.readouterr()
        assert "needs a paid plan" in out.err and "nope" not in out.err and out.out == ""
    assert not report.exists()


def test_gate_key_names_the_plan(capsys: pytest.CaptureFixture[str]) -> None:
    from scruple.cli.main import main

    assert main(["gate", "key"]) == 0  # conftest sets a growth stub key
    assert "growth plan" in capsys.readouterr().out


def test_action_flags_exist_in_the_cli(action: dict[str, Any]) -> None:
    """Every flag the action passes is one the CLI accepts."""
    from scruple.cli.main import build_parser

    p = build_parser()
    scripts = "\n".join(s.get("run", "") for s in action["runs"]["steps"])
    flags = set(re.findall(r"(--[a-z][a-z-]+)", scripts))
    sub = p._subparsers._group_actions[0].choices  # type: ignore[union-attr]
    known: set[str] = set()
    for cmd in ("suite", "gate"):
        for sp in sub[cmd]._subparsers._group_actions[0].choices.values():  # type: ignore[index]
            known |= {o for a in sp._actions for o in a.option_strings}
    assert flags <= known, flags - known
