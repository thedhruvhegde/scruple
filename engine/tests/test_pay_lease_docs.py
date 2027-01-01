"""The example in docs/pay/LEASES.md runs as written and prints what the page says."""

from __future__ import annotations

import io
import re
from contextlib import redirect_stdout
from pathlib import Path

PAGE = Path(__file__).parents[1] / "docs" / "pay" / "LEASES.md"


def test_the_example_runs_and_prints_what_it_says() -> None:
    (block,) = re.findall(r"```python\n(.*?)```", PAGE.read_text(), re.S)
    with redirect_stdout(io.StringIO()) as out:
        exec(compile(block, str(PAGE), "exec"), {"__name__": "leases_md"})
    assert out.getvalue().splitlines() == re.findall(r"^# (.*)$", block, re.M)
