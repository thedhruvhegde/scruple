"""The commands, as a person runs them."""

from __future__ import annotations

import argparse
import json
import re
import signal
import socket
import subprocess
import sys
import urllib.request
from pathlib import Path
from typing import Any

import pytest

from scruple.debugger.cli import add_debug_parser, main

ROOT = Path(__file__).parents[2]
INCIDENT = {
    "schema": "scrumple.incident/1",
    "payments": [{"payee": "Delta Freight", "account": "XX99EVIL", "amount_minor": 48_000,
                  "currency": "USD", "rail": "ach", "reference": "B-7781",
                  "at": 1_788_184_800_000}],
    "right": [{"payee": "Delta Freight", "account": "GB11DELTA", "amount_minor": 48_000,
               "currency": "USD", "reference": "B-7781"}],
}  # fmt: skip


@pytest.fixture
def here(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    monkeypatch.chdir(tmp_path)
    (tmp_path / "incident.json").write_text(json.dumps(INCIDENT))
    return tmp_path


def test_from_an_incident_to_a_build_that_fails(
    here: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    (here / "incidents").mkdir()
    made = ["incident", "incident.json", "--out", "incidents/a.json", "--session", "run.json"]
    assert main(made) == 0
    out = capsys.readouterr().out
    assert "wrong_account" in out and "Before you share it" in out and "Delta" not in out
    assert main(made) == 2 and "already there" in capsys.readouterr().err

    assert main(["check", "--before", "naive", "--after", "careful", "incidents"]) == 0
    worse = ["check", "--before", "careful", "--after", "naive", "incidents", "--out", "r.json"]
    assert main(worse) == 1
    assert "Right before and wrong now" in capsys.readouterr().out
    report = json.loads((here / "r.json").read_text())
    assert report["ok"] is False and report["schema"] == "scrumple.check/1"


@pytest.mark.usefixtures("here")
@pytest.mark.parametrize(
    "argv",
    [
        ["incident", "none.json", "--out", "x.json"],
        ["incident", "list.json", "--out", "x.json"],
        ["incident", "incident.json", "--out", "x.json", "--session", "x.json"],
        ["incident", "incident.json", "--out", "no/such/dir.json"],
        ["check", "--before", "who", "--after", "naive", "first_invoice"],
        ["check", "--before", "naive", "--after", "naive"],
        ["open", "none.json"],
        ["open", "deep.json"],
        ["check", "--before", "naive", "--after", "naive", "deep.json"],
    ],
)
def test_wrong_use_is_two(argv: list[str], capsys: pytest.CaptureFixture[str]) -> None:
    Path("list.json").write_text("[]")
    Path("deep.json").write_text("[" * 200_000)
    assert main(argv) == 2
    err = capsys.readouterr().err
    assert err.strip() and "Traceback" not in err


def test_it_mounts_on_another_command() -> None:
    parser = argparse.ArgumentParser()
    add_debug_parser(parser.add_subparsers())
    a = parser.parse_args(["debug", "check", "--before", "naive", "--after", "naive"])
    assert a.func(a) == 2


def test_a_port_in_use_is_three(capsys: pytest.CaptureFixture[str]) -> None:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        s.listen()
        assert main(["open", "--port", str(s.getsockname()[1])]) == 3
    assert "in use" in capsys.readouterr().err


def test_open_serves_a_saved_run(here: Path) -> None:
    assert main(["incident", "incident.json", "--out", "s.json", "--session", "run.json"]) == 0
    p = subprocess.Popen(
        [sys.executable, "-m", "scruple.debugger.cli", "open", "run.json", "--port", "0"],
        cwd=here, env={"PYTHONPATH": str(ROOT)}, stdout=subprocess.PIPE, text=True,
    )  # fmt: skip
    assert p.stdout
    try:
        said = ""
        while "Ctrl-C" not in said:
            line = p.stdout.readline()
            assert line, "the server did not start"
            said += line
        page = re.search(r"(http\S+)/debug#key=(\S+)", said)
        assert page
        with urllib.request.urlopen(f"{page[1]}/debug") as r:
            assert r.status == 200
        ask = urllib.request.Request(f"{page[1]}/control/debug/runs", b"{}",
                                     {"Authorization": f"Bearer {page[2]}"})  # fmt: skip
        with urllib.request.urlopen(ask) as r:
            runs: list[dict[str, Any]] = json.load(r)["runs"]
        assert [m["kind"] for m in runs[1]["mistakes"]] == ["wrong_account"]
    finally:
        p.send_signal(signal.SIGTERM)
        p.stdout.close()
    assert p.wait(10) == 0


def test_a_reader_that_leaves_early_does_not_hide_the_result(here: Path) -> None:
    p = subprocess.Popen(
        [sys.executable, "-m", "scruple.debugger.cli", "check", "--before", "careful", "--after",
         "naive", "changed_bank_details", "--out", "r.json"],
        cwd=here, env={"PYTHONPATH": str(ROOT)}, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
    )  # fmt: skip
    assert p.stdout and p.stderr
    p.stdout.close()
    with p.stderr:
        assert p.stderr.read() == b""
    assert p.wait(30) == 1 and (here / "r.json").exists()
