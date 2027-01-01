"""The sandbox page shows what the engine prints now.

From engine/: python -m pytest ../site-src/test_sandbox.py"""

from __future__ import annotations

import json

import export_sandbox


def test_the_page_shows_what_the_commands_print_now() -> None:
    assert json.loads(export_sandbox.OUT.read_text()) == json.loads(
        json.dumps(export_sandbox.data())
    )
