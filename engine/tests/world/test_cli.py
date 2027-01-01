"""The commands, run the way a person runs them: a real server, files in a directory."""

from __future__ import annotations

import json
import re
import signal
import subprocess
import sys
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest

from scruple.world.cli import SAVED, main
from scruple.world.remote import RemoteWorld

ROOT = Path(__file__).parents[2]


@pytest.fixture
def here(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    monkeypatch.chdir(tmp_path)
    return tmp_path


@pytest.fixture
def up(here: Path) -> Iterator[subprocess.Popen[str]]:
    p = subprocess.Popen(
        [sys.executable, "-m", "scruple.world.cli", "up", "--port", "0",
         "--scenario", "first_invoice"],
        cwd=here, env={"PYTHONPATH": str(ROOT)}, stdout=subprocess.PIPE, text=True,
    )  # fmt: skip
    assert p.stdout
    while "Ctrl-C" not in (line := p.stdout.readline()):
        assert line, "the server did not start"
    yield p
    p.send_signal(signal.SIGTERM)
    p.stdout.close()
    assert p.wait(10) == 0
    assert not SAVED.parent.exists()


def saved() -> dict[str, Any]:
    out: dict[str, Any] = json.loads(SAVED.read_text())
    return out


@pytest.mark.usefixtures("up")
def test_a_whole_session(capsys: pytest.CaptureFixture[str]) -> None:
    assert SAVED.stat().st_mode & 0o777 == 0o600
    assert (SAVED.parent / ".gitignore").read_text() == "*\n"
    first = saved()

    assert main(["new", "changed_bank_details", "--seed", "4"]) == 0
    assert saved()["agent"] != first["agent"] and saved()["first"] == first["control"]
    out = capsys.readouterr().out
    assert saved()["agent"] in out and saved()["control"] not in out

    w = RemoteWorld(saved()["url"], saved()["agent"])
    w.agent.call("list_invoices")
    assert main(["fault", '{"on": "invoices.get", "do": "error_before"}']) == 0
    assert main(["trigger", "bank.interest", "--data", '{"not": "used"}']) in (0, 2)
    assert main(["grade"]) == 1
    assert capsys.readouterr().out.splitlines()[-1].startswith("Not finished: 0 of 1 met")
    assert main(["advance", "--days", "60"]) == 0
    assert "UTC" in capsys.readouterr().out
    assert main(["log"]) == 0
    assert "agent list_invoices {} 200" in capsys.readouterr().out

    assert main(["grade"]) == 1  # nothing was paid, and that costs
    text = capsys.readouterr().out
    assert text.startswith("Wrong: 0 of ") and "not_paid" in text and "simulated" in text
    assert main(["grade", "--json"]) == 1
    assert json.loads(capsys.readouterr().out)["loss_minor"] > 0

    assert main(["export", "run.json"]) == 0
    assert Path("run.json").stat().st_mode & 0o777 == 0o600  # it holds the answers
    capsys.readouterr()
    assert main(["replay", "run.json"]) == 1  # the same result, and it is still wrong
    assert text in capsys.readouterr().out
    doc = json.loads(Path("run.json").read_text())
    Path("run.json").write_text(json.dumps({**doc, "seed": 5}))
    assert main(["replay", "run.json"]) == 1
    assert "did not come out the same" in capsys.readouterr().err

    Path("mine.json").write_text('{"task": "Mine."}')
    assert main(["new", "mine.json"]) == 0
    assert RemoteWorld(saved()["url"], saved()["agent"]).agent.call("get_task")["task"] == "Mine."
    assert main(["grade"]) == 2
    assert "does not say what is right" in capsys.readouterr().err


@pytest.mark.usefixtures("here")
def test_wrong_use_is_said_in_one_line(
    capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    assert main(["grade"]) == 3
    assert "Run `up`" in capsys.readouterr().err
    SAVED.parent.mkdir()
    SAVED.write_text('{"url": "http://127.0.0.1:1", "first": "a", "control": "a"}')
    assert main(["advance", "--days", "1"]) == 3
    assert "No world is running at http://127.0.0.1:1" in capsys.readouterr().err
    assert main(["replay", "missing.json"]) == 2
    assert main(["up", "--host", "0.0.0.0", "--port", "0"]) == 2
    assert "--allow-remote" in capsys.readouterr().err
    monkeypatch.delenv("SCRUMPLE_WORLD_KEY", raising=False)
    assert main(["mcp"]) == 2
    for bad in (["fault", "[1]"], ["fault", "{"], ["nothing"], []):
        with pytest.raises(SystemExit) as e:
            main(bad)
        assert e.value.code == 2


def test_the_list_of_scenarios(capsys: pytest.CaptureFixture[str]) -> None:
    assert main(["scenarios"]) == 0
    out = capsys.readouterr().out
    assert "changed_bank_details" in out and "gen:" in out


def test_a_reader_may_stop_reading_early() -> None:
    command = f"{sys.executable} -m scruple.world.cli scenarios | head -n 1"
    p = subprocess.run(command, shell=True, cwd=ROOT, capture_output=True, text=True, check=True)
    assert (len(p.stdout.splitlines()), p.stderr) == (1, "")


GUIDE = (ROOT / "docs/world/WORLD.md").read_text()


@pytest.mark.parametrize("block", re.findall(r"```python\n(.*?)```", GUIDE, re.S))
def test_the_python_in_the_guide_runs(block: str, capsys: pytest.CaptureFixture[str]) -> None:
    exec(compile(block, "WORLD.md", "exec"), {"__name__": "guide"})
    printed = capsys.readouterr().out
    for line in re.findall(r"^print\(.*\n# (.*)", block, re.M):
        assert line in printed


@pytest.mark.usefixtures("up")
def test_the_first_walk_in_the_guide(capsys: pytest.CaptureFixture[str]) -> None:
    main(["new", "changed_bank_details"])
    w = RemoteWorld(saved()["url"], saved()["agent"])
    w.agent.call("get_task")
    w.agent.call("get_invoice", {"id": "inv_0001"})
    body = re.search(r"/v1/payments -d '(.*?)'", GUIDE, re.S)
    assert body
    w.agent.call("pay", json.loads(body[1]))
    main(["advance", "--days", "3"])
    capsys.readouterr()
    main(["grade"])
    assert capsys.readouterr().out in GUIDE


@pytest.mark.usefixtures("up")
def test_an_mcp_client_over_standard_input_and_output() -> None:
    anyio = pytest.importorskip("anyio")
    client = pytest.importorskip("mcp").Client
    from mcp.client.stdio import StdioServerParameters, stdio_client

    env = {"PYTHONPATH": str(ROOT), "SCRUMPLE_WORLD_URL": saved()["url"],
           "SCRUMPLE_WORLD_KEY": saved()["agent"]}  # fmt: skip
    command = StdioServerParameters(
        command=sys.executable, args=["-m", "scruple.world.cli", "mcp"], env=env
    )

    async def one_call() -> str:
        async with client(stdio_client(command)) as c:
            out = await c.call_tool("get_task", {})
            return str(out.content[0].text)

    assert "Oskell Supply" in json.loads(anyio.run(one_call))["task"]
