"""The cover paper prints what the result files say."""

from __future__ import annotations

import re
import subprocess
import sys
from pathlib import Path

PAPER = Path(__file__).resolve().parents[2] / "docs/paper/cover"


def test_the_generated_numbers_are_up_to_date() -> None:
    script = [sys.executable, str(PAPER / "make_numbers.py"), "--check"]
    r = subprocess.run(script, capture_output=True, text=True, check=False)
    assert r.returncode == 0, r.stdout + r.stderr


def test_every_value_in_the_paper_exists() -> None:
    numbers = (PAPER / "generated/numbers.tex").read_text()
    known = set(re.findall(r"csname val@(.+?)\\endcsname", numbers))
    used = set(re.findall(r"\\val\{(.+?)\}", (PAPER / "cover.tex").read_text()))
    assert len(used) > 80
    assert used <= known
