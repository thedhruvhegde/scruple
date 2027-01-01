"""The page a stranger starts from: its commands run, and its tables are complete."""

from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

from scruple.net import demo
from scruple.net.routes import status_of

ENGINE = Path(__file__).parents[2]
DOC = (ENGINE / "docs/net/API.md").read_text()


@pytest.mark.skipif(not shutil.which("curl"), reason="the page uses curl")
def test_the_first_payment_works_as_written(tmp_path: Path) -> None:
    blocks = re.findall(r"^```(\w+)\n(.*?)^```", DOC, re.S | re.M)
    script = "set -e\n" + "".join(text for kind, text in blocks if kind == "sh")
    offline = next(text for kind, text in blocks if kind == "python" and "answer.json" in text)
    with demo.service(tmp_path, payer="default") as (url, keys):
        env = {**os.environ, "URL": url, "no_proxy": "127.0.0.1", "PYTHONPATH": str(ENGINE),
               "AGENT": keys["agent"], "OWNER": keys["risk_admin"],
               "RECORDS": keys["records"], "APPROVER": keys["approver"]}  # fmt: skip
        subprocess.run(["bash", "-c", script], cwd=tmp_path, env=env, check=True, timeout=60)
    answer = json.loads((tmp_path / "answer.json").read_text())
    desk = json.loads((tmp_path / "desk.json").read_text())
    for said in (answer, desk):
        assert (said["status"], said["fresh"]) == ("approved", True)
    done = subprocess.run([sys.executable, "-c", offline], cwd=tmp_path, env=env, text=True,
                          capture_output=True, check=True, timeout=60)  # fmt: skip
    assert done.stdout == "True ()\n"


def test_every_route_and_its_permission_is_listed() -> None:
    table = {p: row for row in DOC.splitlines() if row.startswith("| ")
             for p in re.findall(r"`((?:GET|PUT|POST) [^`]+)`", row)}  # fmt: skip
    api = json.loads((ENGINE / "docs/net/openapi.json").read_text())
    routes = {
        f"{method.upper()} {path}": route.get("x-permission")
        for path, methods in api["paths"].items()
        for method, route in methods.items()
    }
    assert set(table) == set(routes)
    for name, permission in routes.items():
        assert permission is None or table[name].startswith(f"| `{permission}` |"), name


def test_every_error_code_is_listed_with_its_status() -> None:
    listed = dict(re.findall(r"^\| `(\w+)` \| (\d{3}) \|", DOC, re.M))
    core = [ENGINE / f"scruple/pay/{name}.py" for name in ("model", "records", "state")]
    source = "".join(p.read_text() for p in [*(ENGINE / "scruple/net").glob("*.py"), *core])
    used = set(re.findall(r'PayError\(\s*"(\w+)"', source)) | set(
        re.findall(r'"(bad_(?:currency|limit|period))"', source)
    )
    # no caller can meet these: one stops the service from starting, one is a broken promise,
    # and the rest only ever mean "decide again"
    hidden = {"receipt_keys", "unknown_intent", "state_amount", "state_currency", "state_scale"}
    assert used - set(listed) <= hidden
    assert {c: int(s) for c, s in listed.items()} == {c: status_of(c) for c in listed}
