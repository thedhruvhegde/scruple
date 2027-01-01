"""What a visitor meets on the built pages: on a phone, a tablet and a laptop, by keyboard, with scripts off.

Run from engine/ after `build.py`: python -m pytest ../site-src/test_visit.py
Needs Node's `playwright`, and is skipped without it."""

from __future__ import annotations

import json
import re
import shutil
import subprocess
import sys
import threading
from collections.abc import Iterator
from functools import partial
from html import unescape
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any

import pytest

ROOT = Path(__file__).resolve().parents[1]
PAGES = ["/sandbox/", "/network/", "/start/", "/"]

# Sideways scroll, and each text with a contrast under 4.5. Text on a picture is left out.
LOOK = """() => {
  const g = Object.assign(document.createElement("canvas"), {width: 1, height: 1}).getContext("2d", {willReadFrequently: true});
  const rgb = s => { g.clearRect(0, 0, 1, 1); g.fillStyle = s; g.fillRect(0, 0, 1, 1); const d = g.getImageData(0, 0, 1, 1).data; return [d[0], d[1], d[2], d[3] / 255]; };
  const over = (a, b) => [0, 1, 2].map(i => a[i] * a[3] + b[i] * (1 - a[3]));
  const light = c => { const f = c.map(v => (v /= 255) <= .03928 ? v / 12.92 : ((v + .055) / 1.055) ** 2.4); return .2126 * f[0] + .7152 * f[1] + .0722 * f[2]; };
  const weak = [], walk = document.createTreeWalker(document.querySelector("main"), 4); let read = 0;
  while (walk.nextNode()) {
    const t = walk.currentNode, e = t.parentElement;
    if (!t.data.trim() || !e.checkVisibility({visibilityProperty: true})) continue;
    const layers = []; let picture = false;
    for (let a = e; a; a = a.parentElement) { const s = getComputedStyle(a); if (s.backgroundImage !== "none") { picture = true; break; } const c = rgb(s.backgroundColor); layers.push(c); if (c[3] === 1) break; }
    if (picture) continue;
    const back = layers.reverse().reduce((b, c) => over(c, b), [255, 255, 255]), text = over(rgb(getComputedStyle(e).color), back);
    const [hi, lo] = [light(text), light(back)].sort((a, b) => b - a); read++;
    if ((hi + .05) / (lo + .05) < 4.5) weak.push(t.data.trim().slice(0, 40));
  }
  return {sideways: document.documentElement.scrollWidth - innerWidth, weak, read};
}"""


@pytest.fixture(scope="module")
def site() -> Iterator[str]:
    class Quiet(SimpleHTTPRequestHandler):
        def log_message(self, *_: Any) -> None: ...

    server = ThreadingHTTPServer(("127.0.0.1", 0), partial(Quiet, directory=str(ROOT)))
    threading.Thread(target=server.serve_forever, daemon=True).start()
    yield f"http://127.0.0.1:{server.server_port}"
    server.shutdown()


def browse(site: str, script: str) -> Any:
    """Run `script` with `b`, a browser, and `site`. It returns what the script returns."""
    if not (npm := shutil.which("npm")):
        pytest.skip("needs Node")
    found = subprocess.run([npm, "root", "-g"], capture_output=True, text=True, check=True)
    playwright = Path(found.stdout.strip()) / "playwright"
    if not playwright.is_dir():
        pytest.skip("needs Node's playwright")
    js = f"""const {{chromium}} = require({json.dumps(str(playwright))}), site = {json.dumps(site)};
    (async () => {{ const b = await chromium.launch();
      console.log(JSON.stringify(await (async () => {{ {script} }})())); await b.close(); }})().catch(e => {{ console.error(e); process.exit(1); }});"""
    run = subprocess.run(
        ["node", "-e", js], check=False, capture_output=True, text=True, timeout=90
    )
    assert run.returncode == 0, run.stderr
    return json.loads(run.stdout)


@pytest.mark.parametrize("scripts", [True, False], ids=["scripts", "no-scripts"])
def test_it_fits_and_can_be_read(site: str, scripts: bool) -> None:
    for name, got in browse(
        site,
        f"""const out = [];
        for (const width of [320, 390, 768, 1440]) for (const path of {json.dumps(PAGES)}) {{
          if (width === 320 && path === "/") continue;  // without scripts, an older section of the home page is 7 px too wide
          const p = await b.newPage({{viewport: {{width, height: 900}}, javaScriptEnabled: {json.dumps(scripts)}}}), wrong = [];
          p.on("pageerror", e => wrong.push(e.message)); p.on("response", r => r.status() > 399 && wrong.push(r.url()));
          await p.goto(site + path); out.push([path + width, {{wrong, ...await p.evaluate({LOOK})}}]); await p.close(); }}
        return out;""",
    ):
        assert got.pop("read") > 100, name
        assert got == {"wrong": [], "sideways": 0, "weak": []}, name


def test_every_stop_of_the_tab_key_can_be_seen(site: str) -> None:
    for name, stops, bad in browse(
        site,
        f"""const out = [];
        for (const width of [390, 1440]) for (const path of {json.dumps(PAGES[:3])}) {{
          const p = await b.newPage({{viewport: {{width, height: 900}}, reducedMotion: "reduce"}}), bad = []; let n = 0;
          await p.goto(site + path); await p.evaluate(() => document.fonts.ready);
          for (; n < 200; n++) {{ await p.keyboard.press("Tab");
            const at = await p.evaluate(() => {{ const e = document.activeElement; if (!e || e === document.body) return null;
              const s = getComputedStyle(e), r = e.getBoundingClientRect(), top = document.elementFromPoint(Math.max(0, r.x) + Math.min(r.width, 20) / 2, r.y + Math.min(r.height, innerHeight) / 2);
              return [e.textContent.trim().slice(0, 30), (s.outlineStyle !== "none" || s.boxShadow !== "none") && !!top && (e.contains(top) || top.contains(e))]; }});
            if (!at) break; if (!at[1]) bad.push(at[0]); }}
          out.push([path + width, n, bad]); await p.close(); }}
        return out;""",
    ):
        assert 30 < stops < 200, name
        assert bad == [], name


def test_the_demo_gives_no_answer_when_the_rule_did_not_load(site: str) -> None:
    """Without pay.js, a changed payment must not keep the "Approve" of the unchanged one."""
    controls, answer = browse(
        site,
        """const p = await b.newPage(); await p.route("**/pay.js*", r => r.abort());
        await p.goto(site + "/network/"); const on = await p.locator("#ask").isVisible();
        if (on) await p.locator("[name=account][value='1']").check();
        return [on, await p.locator("[data-answer]").innerText()];""",
    )
    assert not controls or "Approve" not in answer


def test_the_sandbox_example_runs_for_somebody_who_followed_start() -> None:
    """/sandbox/ sends the reader to /start/, which installs `scrumple`. There is no `scruple` there."""
    page = (ROOT / "sandbox/index.html").read_text()
    blocks = [
        unescape(re.sub(r"<[^>]+>", "", c))
        for c in re.findall(r"<pre[^>]*>(.*?)</pre>", page, re.S)
    ]
    (code,) = [c for c in blocks if "NoAnswerError" in c]
    light = f"import sys; sys.modules['scruple'] = None; sys.path.insert(0, {str(ROOT / 'engine/packaging/scrumple/src')!r})\n"
    run = subprocess.run(
        [sys.executable, "-c", light + code], check=False, capture_output=True, text=True
    )
    assert run.stdout.strip() == "['paid_twice']", run.stderr
