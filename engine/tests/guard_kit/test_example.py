"""examples/guard_quickstart.py runs offline and shows what the quickstart doc says."""

from __future__ import annotations

import runpy
from pathlib import Path

import pytest

EXAMPLE = Path(__file__).resolve().parents[2] / "examples" / "guard_quickstart.py"


def test_quickstart_example(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    mod = runpy.run_path(str(EXAMPLE))
    ds = mod["main"](tmp_path)
    assert [d.verdict for d in ds] == ["allow", "deny", "allow", "step_up", "allow"]
    assert ds[1].alternative_amount_minor == 30_00
    assert {r.rule for r in ds[1].reasons} == {"G-TXN", "G-STEP"}
    assert all(d.metered == "free_tier" for d in ds)
    assert (tmp_path / "guard-usage.json").exists()
    out = capsys.readouterr().out
    assert "in-mandate alternative: 30.00 USD" in out and "10000 free" in out
