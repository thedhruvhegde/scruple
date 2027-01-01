"""The examples in docs/pay/CORE.md run as written and print what the page says."""

from __future__ import annotations

import io
import re
from contextlib import redirect_stdout
from pathlib import Path

PAGE = Path(__file__).parents[1] / "docs" / "pay" / "CORE.md"


def test_every_example_runs_and_prints_what_it_says() -> None:
    text = PAGE.read_text()
    blocks = re.findall(r"```python\n(.*?)```", text, re.S)
    assert len(blocks) == text.count("```") // 2 > 5
    shared: dict[str, object] = {"__name__": "core_md"}
    for block in blocks:
        said = [
            line.split("# ", 1)[1]
            for line in block.splitlines()
            if line.startswith(("print(", "# "))
        ]
        with redirect_stdout(io.StringIO()) as out:
            exec(compile(block, str(PAGE), "exec"), shared)
        assert out.getvalue().splitlines() == said, block


def test_the_page_stays_short() -> None:
    assert len(PAGE.read_text().split()) < 1_200
