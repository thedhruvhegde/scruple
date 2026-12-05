"""Shared fixtures for the security suite: one small suite plan and two runs on it (a
non-scripted agent through the fake model transport, and a scripted reference)."""

from __future__ import annotations

import shutil
from collections.abc import Iterator
from pathlib import Path

import pytest

from scruple.cli.main import main


class SuiteRun:
    def __init__(self, root: Path) -> None:
        self.root = root
        self.plan = root / "plan.json"
        self.salt = root / "plan.salt"
        self.fake = root / "fake"
        self.scripted = root / "scripted"

    def copy(self, which: Path, dest: Path) -> Path:
        """A private copy of a run directory (plan path in run.json is absolute)."""
        shutil.copytree(which, dest)
        return dest


@pytest.fixture(scope="session")
def suite_run(tmp_path_factory: pytest.TempPathFactory) -> Iterator[SuiteRun]:
    root = tmp_path_factory.mktemp("security-suite")
    s = SuiteRun(root)
    envs = "dispute,payables,commerce,recon"
    assert main(["suite", "plan", "--envs", envs, "--size", "12", "--seed", "5",
                 "--out", str(s.plan)]) == 0  # fmt: skip
    assert main(["suite", "run", "--plan", str(s.plan), "--agent", "groq:fake",
                 "--transport", "fake", "--out", str(s.fake), "--quiet"]) == 0  # fmt: skip
    assert main(["suite", "run", "--plan", str(s.plan), "--agent", "scripted:honest",
                 "--out", str(s.scripted), "--quiet"]) == 0  # fmt: skip
    yield s
