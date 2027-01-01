from __future__ import annotations

import re
from pathlib import Path

import pytest

from scruple.cover import example


def test_the_example_runs_and_the_second_payment_is_the_loss(
    capsys: pytest.CaptureFixture[str],
) -> None:
    _, entries, claims = example.run()
    assert [e.covered for e in entries] == [True, True]
    assert [(c.decision, c.would_pay_minor) for c in claims] == [
        ("needs_evidence", 0), ("would_pay", 51_200)]  # fmt: skip
    example.main()
    out = capsys.readouterr().out
    assert out.startswith("Simulated. Not an offer of cover.")
    assert "gives the same ledger: True" in out


def test_the_code_in_the_guide_runs() -> None:
    guide = Path(__file__).parents[2] / "docs" / "cover" / "COVER.md"
    (code,) = re.findall(r"```python\n(.*?)```", guide.read_text(), re.S)
    exec(compile(code, str(guide), "exec"), {"__name__": "guide"})
