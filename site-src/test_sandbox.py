"""The sandbox page shows what the engine prints now.

From engine/: python -m pytest ../site-src/test_sandbox.py"""

from __future__ import annotations

import json
from html import escape
from pathlib import Path

import export_sandbox
import faults
import pytest
import sandbox


def test_the_page_shows_what_the_commands_print_now() -> None:
    assert json.loads(export_sandbox.OUT.read_text()) == json.loads(
        json.dumps(export_sandbox.data())
    )


def test_the_page_gives_the_commands_and_names_open_faults_only_while_they_are_open(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    assert all(escape(c, quote=False) in sandbox.sandbox() for c in export_sandbox.OWN)
    for names, is_open in ([], False), (["test_a_lease_cannot_be_voided_like_a_payment"], True):
        (tmp_path / "open.json").write_text(json.dumps(names))
        monkeypatch.setattr(faults, "OPEN", tmp_path / "open.json")
        assert ("/network/#open" in sandbox.limits()) is is_open
    assert faults.listed() == ([dict((min(t), s) for s, t in faults.FOUND)[names[0]]], 0)
