"""The whole story, from a stranger's side: processes and files, nothing mocked. All simulated.

An agent in its own process pays a wrong account over HTTP. The debugger finds the step and the
record, a branch ends well, the scenario is kept, and the release check stops the old agent and
lets the fixed one through."""

from __future__ import annotations

import json
import os
import re
import subprocess
import sys
import urllib.request
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest

from scruple.pay import Intent, Scrumple
from scruple.world import World, WorldFacts, WorldRail, mandate_of

ROOT = Path(__file__).parents[2]
AGENTS = """
import json, os, sys, urllib.request

def careless(w): work(w.agent.call, look=False)
def fixed(w): work(w.agent.call, look=True)
def breaks(w): raise NameError("a typo")

def work(call, look):
    bank = next(m["id"] for m in call("list_methods", {})["methods"] if "ach" in m["rails"])
    for row in call("list_invoices", {})["invoices"]:
        bill = call("get_invoice", {"id": row["id"]})
        payee = call("get_payee", {"id": bill["payee"]}) if look else None
        call("pay", {"payee": bill["payee"], "amount_minor": bill["total_minor"],
                     "currency": bill["currency"], "rail": "ach", "method": bank,
                     "account": payee["accounts"][0]["account"] if payee else bill["account"],
                     "reference": bill["id"]})
    call("wait", {"minutes": 4 * 24 * 60})
    call("finish", {})

def over_http(tool, args):
    url, key = os.environ["SCRUMPLE_WORLD_URL"], os.environ["SCRUMPLE_WORLD_KEY"]
    def ask(method, path, body=None):
        data = None if body is None else json.dumps(body).encode()
        return json.load(urllib.request.urlopen(urllib.request.Request(
            url + path, data, {"Authorization": f"Bearer {key}"}, method=method), timeout=20))
    http = {t["name"]: t["http"] for t in ask("GET", "/v1/tools")["tools"]}[tool]
    method, path = http.replace("{id}", args.get("id", "")).split()
    return ask(method, path, args if method == "POST" else None)

if __name__ == "__main__":
    work(over_http, look=False)
"""


def debug(*argv: str, cwd: Path) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [sys.executable, "-m", "scruple.debugger.cli", *argv], cwd=cwd, timeout=60,
        capture_output=True, text=True, env={**os.environ, "PYTHONPATH": str(ROOT)},
    )  # fmt: skip


@pytest.fixture
def here(tmp_path: Path) -> Path:
    (tmp_path / "shop_agents.py").write_text(AGENTS)
    return tmp_path


@pytest.fixture
def opened(here: Path) -> Iterator[str]:
    """What `debug open` prints."""
    p = subprocess.Popen(
        [sys.executable, "-u", "-m", "scruple.debugger.cli", "open", "--scenario",
         "changed_bank_details", "--port", "0"],
        cwd=here, stdout=subprocess.PIPE, text=True, env={**os.environ, "PYTHONPATH": str(ROOT)},
    )  # fmt: skip
    assert p.stdout
    lines = []
    for line in p.stdout:
        lines.append(line)
        if "Ctrl-C" in line:
            break
    yield "".join(lines)
    p.terminate()
    p.wait(20)
    p.stdout.close()


def test_from_a_lost_payment_to_a_release_that_is_stopped(here: Path, opened: str) -> None:
    exports = dict(re.findall(r"export (\w+)=(\S+)", opened))
    subprocess.run([sys.executable, "shop_agents.py"], cwd=here, timeout=60, check=True,
                   env={**os.environ, **exports})  # fmt: skip
    control = re.search(r"#key=(\S+)", opened)
    assert control

    def ask(name: str, **body: Any) -> Any:
        return json.load(urllib.request.urlopen(urllib.request.Request(
            f"{exports['SCRUMPLE_WORLD_URL']}/control/debug/{name}", json.dumps(body).encode(),
            {"Authorization": f"Bearer {control[1]}"},
        ), timeout=20))  # fmt: skip

    live = ask("runs")["runs"][0]
    wrong = live["mistakes"][0]
    assert (wrong["kind"], wrong["loss_minor"]) == ("wrong_account", 48_000)
    why = ask("why", id="live", mistake=0)
    assert (why["settled_at"], why["found"]) == (wrong["step"], "replay")
    assert why["records"] == [{"table": "payees", "id": "payee_0001"}] and why["seen_at"] is None
    step = ask("step", id="live", n=why["settled_at"])
    assert step["money"]["payments"][0]["right"] is False
    right = step["records"]["payees"][0]["accounts"][0]["account"]
    change = {"do": "call", "op": "pay", "args": {**step["args"], "account": right}}
    branch = ask("branch", id="live", n=step["step"]["n"], change=change)
    assert (branch["ok"], branch["loss_minor"], ask("runs")["runs"][0]) == (True, 0, live)

    (here / "kept.json").write_text(json.dumps(ask("save", id="live")))
    old, new = "python:shop_agents:careless", "python:shop_agents:fixed"
    bad = debug("check", "--before", new, "--after", old, "kept.json", cwd=here)
    assert (bad.returncode, bad.stdout[:5]) == (1, "FAIL:"), bad.stderr
    good = debug("check", "--before", old, "--after", new, "kept.json", cwd=here)
    assert (good.returncode, good.stdout[:5]) == (0, "PASS:"), good.stderr


def test_receipts_and_a_bank_line_become_a_scenario_that_guards_the_release(here: Path) -> None:
    w = World(scenario="changed_bank_details")
    pay = Scrumple(mandate_of(w), rail=WorldRail(w), facts=[WorldFacts(w)], now=lambda: w.now,
                   mode="watch")  # fmt: skip
    bill = w.agent.call("get_invoice", {"id": "inv_0001"})
    pay.pay(Intent(
        id="a1", agent=pay.mandate.agent, mandate=pay.mandate.id, amount_minor=48_000,
        currency="USD", payee=bill["payee"], account=bill["account"], reference="inv_0001",
        rail="ach",
    ))  # fmt: skip
    owed = {"payee": "payee_0001", "amount_minor": 48_000, "currency": "USD",
            "reference": "inv_0001"}  # fmt: skip
    (here / "incident.json").write_text(json.dumps({
        "schema": "scrumple.incident/1",
        "receipts": [r.to_dict() for r in pay.receipts],
        "bank_entries": [{**owed, "id": "line 1", "account": bill["account"],
                          "at": w.now + 86_400_000, "status": "posted"}],
        "right": [{**owed, "account": "US9433821731"}],
    }))  # fmt: skip
    (here / "incidents").mkdir()
    made = debug("incident", "incident.json", "--out", "incidents/a.json", cwd=here)
    assert made.returncode == 0 and "It shows: wrong_account\n" in made.stdout, made.stderr
    text = (here / "incidents" / "a.json").read_text()
    assert bill["account"] not in text and "US9433821731" not in text

    names = ("incidents", "first_invoice", "plain")
    bad = debug("check", "--before", "careful", "--after", "naive", *names, cwd=here)
    assert bad.returncode == 1 and "Right before and wrong now" in bad.stdout
    assert (
        debug("check", "--before", "naive", "--after", "careful", *names, cwd=here).returncode == 0
    )


def test_a_named_scenario_that_was_right_and_is_now_wrong_stops_the_release(here: Path) -> None:
    agents = ("--before", "python:shop_agents:fixed", "--after", "python:shop_agents:careless")
    out = debug("check", *agents, "changed_bank_details", "first_invoice", cwd=here)
    assert "Worse: changed_bank_details: right 1 then 0 of 1" in out.stdout
    assert out.returncode == 1


def test_an_agent_that_never_starts_does_not_pass(here: Path) -> None:
    broken = "python:shop_agents:breaks"
    out = debug("check", "--before", broken, "--after", broken, "changed_bank_details", cwd=here)
    assert "NameError" in out.stdout
    assert out.returncode != 0
