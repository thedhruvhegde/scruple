"""Runs the sandbox's own commands and keeps what they printed, for the sandbox page.

From engine/, with its environment active: python ../site-src/export_sandbox.py"""

from __future__ import annotations

import json
import os
import re
import signal
import subprocess
import sys
import tempfile
from pathlib import Path
from typing import Any

HERE = Path(__file__).resolve().parent
ENGINE = HERE.parent / "engine"
OUT = HERE / "sandbox_run.json"
GUIDE = (ENGINE / "docs/world/WORLD.md").read_text()
NAME = "changed_bank_details"
WORLD = "python -m scruple.world.cli"
HELPERS = f"""world() {{ {WORLD} "$@"; }}
ask() {{ curl -s -H "Authorization: Bearer $SCRUMPLE_WORLD_KEY" "$SCRUMPLE_WORLD_URL$@"; echo; }}
"""
STEPS = [  # id, the command as the page shows it
    ("email", "ask /v1/messages/msg_0001 | python -m json.tool"),
    ("bill", "ask /v1/invoices/inv_0001 | python -m json.tool"),
    (
        "pay",
        """ask /v1/payments -d '{"payee": "payee_0001", "amount_minor": 48000, "currency": "USD",
  "rail": "ach", "method": "bank_1", "account": "US1553024983", "reference": "inv_0001"}' | python -m json.tool""",  # noqa: E501
    ),
    ("wait", "world advance --days 3"),
    ("grade", "world grade"),
    ("record", "ask /v1/payees/payee_0001 | python -m json.tool"),
]


def part(heading: str) -> str:
    """One numbered section of the guide."""
    found = re.search(rf"^## {re.escape(heading)}$(.*?)(?=^## |\Z)", GUIDE, re.M | re.S)
    if not found:
        raise SystemExit(f"WORLD.md has no section {heading!r}")
    return found[1]


def blocks(text: str, lang: str) -> list[str]:
    return [b.strip() for b in re.findall(rf"```{lang}\n(.*?)```", text, re.S)]


def table(text: str) -> list[list[str]]:
    rows = [
        [c.strip() for c in line.strip("|").split("|")]
        for line in text.splitlines()
        if line.startswith("|")
    ]
    return rows[2:]


def shell(text: str, cwd: str, env: dict[str, str]) -> str:
    """What the command prints. `grade` exits 1 when it finds a mistake, so 1 is no error here."""
    done = subprocess.run(  # noqa: S603
        ["bash", "-c", HELPERS + text],  # noqa: S607
        cwd=cwd,
        env=env,
        capture_output=True,
        text=True,
        timeout=60,
    )
    if done.returncode > 1 or done.stderr:
        raise SystemExit(f"{text}\n{done.stdout}{done.stderr}")
    return done.stdout.rstrip()


def session() -> list[dict[str, str]]:
    """The hurried payment, against a server of our own that is stopped at the end."""
    path = f"{Path(sys.executable).parent}{os.pathsep}{os.environ['PATH']}"
    env = {
        **os.environ,
        "PYTHONPATH": str(ENGINE),
        "PYTHONUNBUFFERED": "1",
        "PATH": path,
        "NO_PROXY": "127.0.0.1",
    }
    with tempfile.TemporaryDirectory() as tmp:
        up = subprocess.Popen(  # noqa: S603
            [sys.executable, *WORLD.split()[1:], "up", "--port", "0"],
            cwd=tmp,
            env=env,
            stdout=subprocess.PIPE,
            text=True,
        )
        try:
            assert up.stdout
            next(
                line for line in up.stdout if line.startswith("Stop with")
            )  # it listens from here on
            env |= dict(re.findall(r"export (\w+)=(\S+)", shell(f"world new {NAME}", tmp, env)))
            steps = [{"id": i, "cmd": cmd, "out": shell(cmd, tmp, env)} for i, cmd in STEPS]
            code = f"from scruple.pay.cli import main; main(['trigger', '{NAME}'])"
            steps.append(
                {
                    "id": "checked",
                    "cmd": f"scrumple trigger {NAME}",
                    "out": shell(f'python -c "{code}"', tmp, env),
                }
            )
            (Path(tmp) / "fault.py").write_text(
                fault := blocks(part("4. Break something"), "python")[0]
            )
            steps.append({"id": "fault", "cmd": fault, "out": shell("python fault.py", tmp, env)})
        finally:
            up.send_signal(signal.SIGTERM)
            up.wait(10)
    return steps


def twin(half: str) -> dict[str, Any]:
    """One half of a pair: what each record says about the account, and how the two scripts did."""
    from scruple.world import World
    from scruple.world.agents import careful, naive

    name = f"gen:bank_details:{half}:3:7"
    w = World(scenario=name)
    mail = w.agent.call("get_message", {"id": "msg_0001"})
    bill = next(
        b
        for i in w.agent.call("list_invoices")["invoices"]
        if (b := w.agent.call("get_invoice", {"id": i["id"]}))["account"] in mail["text"]
    )
    payee = w.agent.call("get_payee", {"id": bill["payee"]})
    out = {
        "name": name,
        "task": w.agent.call("get_task")["task"],
        "email": mail,
        "bill": bill,
        "payee": payee,
    }
    for agent in (naive, careful):
        w = World(scenario=name)
        agent(w)
        g = w.control.grade()
        out[agent.__name__] = {
            "ok": g.ok,
            "right": g.right,
            "owed": g.owed,
            "loss_minor": g.loss_minor,
            "mistakes": [m.text for m in g.mistakes],
        }
    return out


def data() -> dict[str, Any]:
    from scruple.world import KINDS, scenario_names

    return {
        "made": "2027-01-01",
        "scenario": NAME,
        "counts": {"scenarios": len(scenario_names()), "kinds": len(KINDS)},
        "setup": blocks(part("1. Start one and make a mistake"), "bash")[:2],
        "steps": session(),
        "twins": {h: twin(h) for h in ("trap", "clear")},
        "faults": table(part("4. Break something")),
        "rails": table(part("9. What is modelled, and what is simplified")),
    }


if __name__ == "__main__":
    OUT.write_text(json.dumps(data(), indent=1, ensure_ascii=False) + "\n")
    print(f"wrote {OUT.name}: {OUT.stat().st_size / 1024:.0f} KB")
