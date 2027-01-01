"""The start page says what START.md says. Run from engine/: python -m pytest ../site-src/test_start.py"""

from __future__ import annotations

import re
import sys
from html import unescape
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent))
import start


def text(html: str) -> str:
    return re.sub(r"\s+", "", unescape(re.sub(r"<[^>]+>", "", html)))


def test_every_command_and_time_is_on_the_page() -> None:
    page = text(start.start())
    source = start.SOURCE.read_text()
    code = re.findall(r"^    (.+)$", source, re.M) + re.findall(
        r"^```\w*\n(.*?)^```$", source, re.M | re.S
    )
    assert len(code) > 20
    assert [c for c in code if text(c) not in page] == []
    assert all(t.replace(" ", "") in page for t in re.findall(r"[\d.]+ (?:s|min)\b", source))


def test_every_heading_is_on_the_page() -> None:
    page = start.start()
    assert [n for n in range(1, 10) if f'id="step-{n}"' not in page] == []
    assert [
        h
        for h in start.PARTS
        if h not in ("Frameworks",) and text(start.inline(h)) not in text(page)
    ] == []


def test_a_missing_heading_stops_the_build() -> None:
    with pytest.raises(SystemExit, match="no heading"):
        start.section(10)


def test_inline_markup() -> None:
    assert start.inline('**"a"** isn\'t `x="<b>"`') == '<b>“a”</b> isn’t <code>x="&lt;b&gt;"</code>'
    with pytest.raises(SystemExit, match="missing file"):
        start.inline("[x](../nope.md)")


def test_a_url_fragment_is_not_a_comment() -> None:
    assert "span" not in start.render("    pip install git+https://x@y#subdirectory=z")
    assert '<span class="c"># why</span>' in start.render("    f()  # why")
