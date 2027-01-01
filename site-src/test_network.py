"""The demo on /network/ gives Python's answers, and the page says what the code does.

Run from engine/: python -m pytest ../site-src/test_network.py
The browser tests need Node's `playwright`, and are skipped without it."""

from __future__ import annotations

import json
import re
import shutil
import subprocess
import sys
import threading
from collections.abc import Iterator
from functools import partial
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any, get_args

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent))
import export_network as made
import faults
import network

from scruple.pay.canon import plain
from scruple.pay.decide import AUTHORITY, KNOWN
from scruple.pay.model import Kind
from scruple.pay.receipt import body_for, verify

pytestmark = pytest.mark.skipif(not shutil.which("node"), reason="needs Node")


def test_every_combination_gets_pythons_answer() -> None:
    got = made.node(
        """const out = {};
        for (const k of Object.keys(data.cases)) out[k] = (await Scrumple.decideDemo(data, k.split("-").map(Number))).decision;
        return out;"""
    )
    want = {k: plain(d) for k, d in made.answers().items()}
    assert len(want) == 72
    assert got == want
    assert {d["verdict"] for d in got.values()} == {"approve", "hold", "stop"}


def test_every_answer_can_be_printed() -> None:
    shown = made.node(
        "return Promise.all(Object.keys(data.cases).map(async k => Scrumple.show(await Scrumple.decideDemo(data, k.split('-').map(Number)))))"
    )
    accounts = (made.KNOWN, made.NEW)
    for s in shown:
        assert not re.search(r"undefined|NaN|\[object", s["paper"] + s["answer"])
        assert not any(a in s["paper"] for a in accounts)


def test_the_line_gives_the_reason_that_stops_and_a_limit_is_no_problem() -> None:
    hold, stop = made.node(
        "return Promise.all([[2,0,0,0,0], [2,1,0,0,0]].map(async p => Scrumple.show(await Scrumple.decideDemo(data, p))))"
    )
    assert "need a person." in hold["answer"]
    assert "Needs a person" in hold["paper"]
    assert "Problem" not in hold["paper"]
    assert "not the account we verified" in stop["answer"]
    assert "And 1 more." in stop["answer"]


def test_the_checked_in_files_are_what_the_export_makes(tmp_path: Path) -> None:
    (tmp_path / "pay.js").write_text(made.compiled())
    assert (tmp_path / "pay.js").read_text() == made.JS.read_text()
    assert made.export(tmp_path / "pay.js") == made.OUT.read_text()


def test_the_open_faults_on_the_site_are_the_ones_that_still_fail() -> None:
    assert faults.failing() == json.loads(faults.OPEN.read_text()), "run faults.py, then build.py"
    sources = "".join((faults.ENGINE / f).read_text() for f in faults.FILES)
    assert all(f"def {t}(" in sources for _, tests in faults.FOUND for t in tests)


def test_the_tables_name_what_the_code_knows() -> None:
    for label, facts, sources, *_ in network.SETTLES:
        for fact in facts:
            assert AUTHORITY.get(fact, KNOWN) == sources, label
    assert set(AUTHORITY) <= {f for _, facts, *_ in network.SETTLES for f in facts}
    assert set(network.FOUND) == set(get_args(Kind))


@pytest.fixture(scope="module")
def site() -> Iterator[str]:
    class Quiet(SimpleHTTPRequestHandler):
        def log_message(self, *_: Any) -> None: ...

        def do_GET(self) -> None:
            if self.path != "/network/":
                return super().do_GET()
            page = network.network().encode()  # as the source is now, built or not
            self.send_response(200)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.end_headers()
            self.wfile.write(page)

    server = ThreadingHTTPServer(("127.0.0.1", 0), partial(Quiet, directory=str(made.ROOT)))
    threading.Thread(target=server.serve_forever, daemon=True).start()
    yield f"http://127.0.0.1:{server.server_port}/network/"
    server.shutdown()


def browse(url: str, script: str) -> Any:
    """Run `script` in a browser at three widths. It gets `page`, which has loaded and answered."""
    npm = shutil.which("npm")
    root = (
        npm
        and subprocess.run(
            [npm, "root", "-g"], capture_output=True, text=True, check=True
        ).stdout.strip()
    )
    if not root or not (Path(root) / "playwright").is_dir():
        pytest.skip("needs Node's playwright")
    js = f"""const {{chromium}} = require({json.dumps(root + "/playwright")});
    (async () => {{ const b = await chromium.launch(), out = [];
      for (const width of [1440, 768, 390]) {{
        const page = await b.newPage({{viewport: {{width, height: 900}}}}), wrong = [];
        page.on("pageerror", e => wrong.push(e.message));
        await page.goto({json.dumps(url)}); await page.evaluate(() => document.fonts.ready);
        await page.locator("[data-seal] .st").waitFor();
        out.push({{wrong, got: await (async () => {{ {script} }})()}}); await page.close(); }}
      await b.close(); console.log(JSON.stringify(out)); }})().catch(e => {{ console.error(e); process.exit(1); }});"""
    run = subprocess.run(
        ["node", "-e", js], check=False, capture_output=True, text=True, timeout=60
    )
    assert run.returncode == 0, run.stderr
    found = json.loads(run.stdout)
    assert [f["wrong"] for f in found] == [[], [], []]
    return [f["got"] for f in found]


SIZE = "() => [document.querySelector('.demo').offsetHeight, document.documentElement.scrollWidth - innerWidth]"


def test_each_control_by_keyboard(site: str) -> None:
    """Tab to a group, arrow through it. Nothing below the demo moves, whatever is picked."""
    for got in browse(
        site,
        f"""const size = {SIZE}, out = [], first = JSON.stringify(await page.evaluate(size));
        await page.locator("#ask input").first().focus();
        for (const c of ["amount", "account", "seller", "paid", "email"]) {{
          const n = await page.locator(`#ask [name=${{c}}]`).count();
          for (let i = 1; i <= n; i++) {{ await page.keyboard.press("ArrowDown");
            await page.waitForFunction(() => document.querySelector("[data-seal] .ok"));
            out.push([c, await page.evaluate(c => +new FormData(document.getElementById("ask")).get(c), c), i % n, JSON.stringify(await page.evaluate(size)) === first]); }}
          await page.keyboard.press("Tab"); }}
        return out;""",
    ):
        assert len(got) == 12
        assert all(at == want and still for _, at, want, still in got), got


def test_no_answer_moves_the_page(site: str) -> None:
    for got in browse(
        site,
        f"""return page.evaluate(async () => {{ const size = {SIZE}, data = JSON.parse(document.getElementById("demo-data").textContent), seen = new Set([size().join()]);
          for (const k of Object.keys(data.cases)) {{ const s = Scrumple.show(await Scrumple.decideDemo(data, k.split("-").map(Number)));
            document.querySelector("[data-answer]").innerHTML = s.answer; document.querySelector("[data-paper]").innerHTML = s.paper; seen.add(size().join()); }}
          return [...seen]; }});""",
    ):
        assert len(got) == 1, got
        assert got[0].endswith(",0")  # no sideways scroll


def test_a_receipt_from_the_page_verifies_in_python(site: str) -> None:
    for before, after, seal in browse(
        site,
        """const data = () => page.locator("[data-json]").evaluate(e => JSON.parse(e.textContent));
        await page.getByLabel("A new one").check(); await page.getByLabel("“We have a new account”").check();
        await page.waitForFunction(() => JSON.parse(document.querySelector("[data-json]").textContent).receipt.body.decision.findings.some(f => f.source === "message"));
        const before = await data(); await page.locator("[data-change]").click(); await page.locator("[data-seal] .no").waitFor();
        return [before, await data(), await page.locator("[data-amount]").textContent()];""",
    ):
        assert verify(before["receipt"], before["public_key"])
        intent, _ = made.case((0, 1, 0, 0, 1))
        decision = made.answers()["0-1-0-0-1"]
        assert before["receipt"]["body"] == body_for(
            intent, decision, tenant="demo", seq=0, prev="0" * 64, mode="enforce"
        )
        assert not verify(after["receipt"], after["public_key"])
        assert seal == "980.00 USD"


def test_the_page_is_whole_before_any_script_runs() -> None:
    html = network.network()
    table = html.split('<div id="alone">')[1].split("</table>")[0]
    assert table.count("<tr>") == 1 + len(made.table())
    assert "The payment may go." in html
    ask = made.MANDATE.ask_over_minor or 0
    assert f"{made.MANDATE.per_payment_minor // 100:,} USD a payment" in html
    assert f"above {ask // 100:,} USD" in html
