"""The examples in examples/pay, each run as its reader would run it, against the world."""

from __future__ import annotations

import json
import os
import re
import shlex
import subprocess
import sys
from pathlib import Path

import pytest

from scruple.pay.cli.main import parser
from scruple.world import load_scenario

ROOT = Path(__file__).resolve().parent.parent
EXAMPLES = ROOT / "examples" / "pay"
PLUGIN = ROOT / "plugins" / "claude-code"
SKILL = PLUGIN / "skills" / "scrumple-payments" / "SKILL.md"
# Each example shows one payment go through and one held or stopped, in these words.
SAYS = {
    "invoice_payer": ["Sent: pay_0001", "Stopped. This is not an account", "already paid"],
    "metered_api": ["usage_2: 0.55 USD, approve", "usage_2: 0.69 USD, stop", ": 7500 millionths"],
    "shopping_agent": [", approve", ", stop", "care_plan"],
    "subscription_manager": ["monthly, 45.00 USD, approve", "yearly, 432.00 USD, stop",
                             "sub_old: cancelled", "after 40 days: 2"],
    "treasury_transfer": [", approve", ", hold", "said yes: approve",
                          "never answered: 1. Payments: 2"],
}  # fmt: skip


def run(path: Path, cwd: Path) -> subprocess.CompletedProcess[str]:
    env = {**os.environ, "PYTHONPATH": str(ROOT / "packaging" / "scrumple" / "src")}
    return subprocess.run(
        [sys.executable, str(path)], cwd=cwd, env=env, capture_output=True, text=True, timeout=60
    )


def test_every_example_is_listed() -> None:
    assert {p.stem for p in EXAMPLES.glob("*.py")} == set(SAYS)


@pytest.mark.parametrize("name", SAYS)
def test_example_pays_the_right_things(name: str, tmp_path: Path) -> None:
    done = run(EXAMPLES / f"{name}.py", tmp_path)
    assert done.returncode == 0, done.stdout + done.stderr
    assert done.stderr == ""
    for text in [*SAYS[name], " 0 mistakes"]:
        assert text in done.stdout
    assert list(tmp_path.iterdir()) == []  # an example leaves nothing behind


@pytest.mark.parametrize("name", SAYS)
def test_the_same_agent_goes_wrong_without_the_check(name: str, tmp_path: Path) -> None:
    """Watch mode lets every payment through. If the grade were still good, the example would
    show nothing."""
    text = (EXAMPLES / f"{name}.py").read_text()
    watching = text.replace("now=lambda: world.now)", 'now=lambda: world.now, mode="watch")')
    assert watching != text
    copy = tmp_path / f"{name}.py"
    copy.write_text(watching)
    done = run(copy, tmp_path)
    assert done.returncode == 1, done.stdout + done.stderr
    assert "Traceback" not in done.stderr
    assert " 0 mistakes" not in done.stdout


def test_each_example_is_short_and_says_what_is_real() -> None:
    for path in EXAMPLES.glob("*.py"):
        text = path.read_text()
        assert len(text.splitlines()) < 100
        words = " ".join(text.split('"""')[1].split())
        assert "the world is simulated: no model is called, no money moves" in words


def test_the_skill_names_only_commands_that_exist() -> None:
    said = re.findall(r"`scrumple ([a-z][^`]*)`", SKILL.read_text())
    assert {"init --dry-run", "init --yes", "init --undo", "test", "doctor"} <= set(said)
    for line in said:
        if line not in ("approve", "settle"):  # named only to forbid it
            a = parser().parse_args(shlex.split(line))
            if scenario := getattr(a, "scenario", None):
                assert load_scenario(scenario)


def test_the_skill_leaves_the_decisions_to_the_user() -> None:
    text = " ".join(SKILL.read_text().split())
    for words in ("Never run `scrumple approve` or `scrumple settle`",
                  "Moving from `watch` to `enforce`",
                  "Do not open, print, copy or replace", "Never run the user's payment function",
                  "is not a security boundary"):  # fmt: skip
        assert words in text


def test_the_setup_command_uses_the_skill() -> None:
    assert "`scrumple-payments` skill" in (PLUGIN / "commands" / "scrumple-setup.md").read_text()
    front = SKILL.read_text().split("---\n")[1]
    assert f"name: {SKILL.parent.name}\n" in front
    manifest = json.loads((PLUGIN / ".claude-plugin" / "plugin.json").read_text())
    assert manifest["version"] == "0.2.0"
