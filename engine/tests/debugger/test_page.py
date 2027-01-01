"""The page. What a browser must show is in `page_check.cjs`, run here if node and Chromium are on
this machine. The rest reads the files."""

from __future__ import annotations

import os
import re
import shutil
import subprocess
from pathlib import Path
from threading import Thread

import pytest

import scruple.debugger
from scruple.debugger.types import Session
from scruple.world import World, load_scenario
from scruple.world.agents import naive
from tests.debugger.runs import guarded

PAGE = Path(scruple.debugger.__file__).parent / "page"
NODE_PATH = os.environ.get("NODE_PATH", "/opt/node-tools/node_modules")
HOSTILE = (
    '<img src=x onerror="window.pwned=1"><script>window.pwned=1</script>\u202eylppuS\u202c\u200b'
)


def test_the_script_has_no_way_to_make_html_or_to_reach_out() -> None:
    js = (PAGE / "page.js").read_text()
    banned = (
        r"innerHTML|outerHTML|insertAdjacent|document\.write|\beval\b|new Function|http|import\("
    )
    assert re.findall(banned, js) == []
    assert re.findall(r"fetch\((.*?),", js) == ["`/control/debug/${name}`"]


def test_the_html_and_css_ask_only_this_server() -> None:
    html, css = (PAGE / "index.html").read_text(), (PAGE / "page.css").read_text()
    asked = re.findall(r'(?:src|href)="([^"]*)"', html) + re.findall(r'url\("?([^")]*)', css)
    assert len(asked) == 4
    for path in asked:
        assert (PAGE / path.removeprefix("/debug/")).is_file(), path
    # the content policy would drop these without a word
    assert not re.search(r"\sstyle=|\son\w+=|<style|<script>", html)
    assert "@import" not in css


def test_every_id_the_script_names_is_in_the_page() -> None:
    html, js = (PAGE / "index.html").read_text(), (PAGE / "page.js").read_text()
    made = set(re.findall(r'\bid(?:="|: ")([\w-]+)"', html + js))
    made.add("run-live")  # `run-${r.id}`
    assert set(re.findall(r'\$\("([\w-]+)"\)', js)) <= made


def browser_missing() -> str:
    if not shutil.which("node"):
        return "node is not on this machine"
    find = "require('fs').accessSync(require('playwright').chromium.executablePath())"
    found = subprocess.run(
        ["node", "-e", find], env=os.environ | {"NODE_PATH": NODE_PATH}, capture_output=True
    )
    return "" if found.returncode == 0 else "Playwright or its Chromium is not on this machine"


def recorded(scenario: str | dict[str, object]) -> World:
    w = World(scenario=scenario)
    naive(w)
    return w


def test_a_person_can_use_it_in_a_browser(tmp_path: Path) -> None:
    if why := browser_missing():
        pytest.skip(why)
    from scruple.debugger.server import serve

    bad = load_scenario("changed_bank_details")
    bad["records"]["payees"][0]["name"] = HOSTILE + " Oskell"
    bad["records"]["messages"][0]["text"] = HOSTILE + "\n\x07" + "A" * 400
    hostile = Session(run=recorded(bad).export(), agent=HOSTILE, said={6: HOSTILE})
    server = serve(
        port=0, scenario="changed_bank_details", sessions=[hostile, guarded("changed_bank_details")]
    )
    naive(server.worlds[0][0])
    saved = serve(port=0, sessions=[guarded("changed_bank_details")])
    for one in (server, saved):
        Thread(target=one.serve_forever, daemon=True).start()
    try:
        out = subprocess.run(
            ["node", str(Path(__file__).with_name("page_check.cjs")), server.page, str(tmp_path),
             saved.page],
            env=os.environ | {"NODE_PATH": NODE_PATH}, capture_output=True, text=True, timeout=120,
        )  # fmt: skip
    finally:
        for one in (server, saved):
            one.shutdown()
            one.server_close()
    assert out.returncode == 0, out.stdout + out.stderr
