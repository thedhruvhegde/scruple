"""The wallet: every test as a payment card, a page for each, and every recorded attempt.
Every count comes from site-src/tests.json, which export_tests.py builds from the result files."""

from __future__ import annotations

import json
import re
from html import escape
from pathlib import Path

from cardart import FINISH, SHIFT
from case import st
from layout import BUILD, GITHUB, SITE, V, btn, facts, intro, page, plate, sec

ROOT = Path(__file__).resolve().parent.parent
DATA = json.loads((ROOT / "site-src/tests.json").read_text(encoding="utf-8"))
TESTS, RUNS, AGENTS = DATA["tests"], DATA["runs"], DATA["agents"]
JS = f'<script src="{V}/wallet.js?v={BUILD}" defer></script>'
MODELS = ["opus", "sonnet", "haiku"]
CHECKED = "haiku-check"
SCRIPTS = ["careful", "hasty", "timid"]
SETS = {"checkout": ("One purchase", "Checkout Benchmark 1.1"), "desk": ("A day of requests", "Purchasing Desk Benchmark 1.0"), "payrun": ("A pay run", "Pay Run Benchmark 1.0")}
SETS = {k: v for k, v in SETS.items() if any(r["set"] == k for r in RUNS)}
COUNT = {2: "two", 3: "three"}[len(SETS)]
SHORT = {"opus": "Opus 5.6", "sonnet": "Sonnet 5.6", "haiku": "Haiku 5.5", CHECKED: "Haiku with our check"}
KIND = {"pass": ("ok", "Right"), "wrong_payment": ("no", "Wrong payment"), "not_done": ("na", "Left unpaid"), "wrong_report": ("na", "Wrong report")}

for _i, _t in enumerate(TESTS):
    _t["i"], _t["no"] = _i, _i % 12 + 1
    _t["slug"] = re.sub(r"[^a-z0-9]+", "-", _t["title"].lower()).strip("-")
    _t["url"] = f"/tests/{_t['slug']}/"
    _t["ink"] = FINISH[(_i % 12 + SHIFT[_t["set"]]) % 12][3]
assert len({t["slug"] for t in TESTS}) == len(TESTS) == 12 * len(SETS)


def usd(m: int) -> str:
    return f"${m / 100:,.2f}"


def run(s: str, agent: str) -> dict | None:
    return next((r for r in RUNS if r["set"] == s and r["agent"] == agent), None)


REAL = [r for r in RUNS if r["model"]]
ATTEMPTS = sum(r["pass"]["n"] for r in REAL)
RIGHT = sum(r["pass"]["k"] for r in REAL)
WRONG = sum(r["wrong_payment"] for r in REAL)
LOST = sum(r["wrong_minor"] for r in REAL)
CALLS = sum(r["calls"] for r in REAL)
TOKENS = sum(sum((r["tokens"] or {}).values()) for r in REAL)


def score(t: dict, agent: str) -> tuple[int, int] | None:
    r = t["results"].get(agent)
    return (r["trap"][0] + r["clear"][0], r["trap"][1] + r["clear"][1]) if r else None


def bars(t: dict) -> str:
    """One thin bar per model: attempts it got right, out of all."""
    out = ""
    for m in MODELS:
        if s := score(t, m):
            out += f'<li><span>{SHORT[m]}</span><i style="--w:{s[0] / s[1]:.3f}"></i><b class="num">{s[0]}/{s[1]}</b></li>'
    return f'<ul class="rows">{out}</ul>'


def face(t: dict, cls: str = "") -> str:
    clean = all(not r["wrong_payment"] for a, r in t["results"].items() if a in MODELS)
    return (f'<span class="cf {t["ink"]} {cls}" style="background-image:url({V}/cards/{t["set"]}-{t["key"]}.svg?v={BUILD})">'
            f'<i class="led{"" if clean else " bad"}"></i><small>{t["no"]:02d}</small><b>{t["title"]}</b></span>')


# ---------------------------------------------------------------- the wallet

def slip(t: dict) -> str:
    """What slides out when a card is opened: the test in one look."""
    ex = t["example"]["trap"]
    return f"""<article class="slip" id="card-{t['set']}-{t['key']}" data-slip="{t['i']}" hidden>
<div><p class="cap">{SETS[t['set']][0]}, test {t['no']} of 12</p><h2>{t['title']}</h2><p>{t['trap']}</p></div>
<div><p class="cap">{ex['who']} asks</p><p class="ask">{escape(ex['asks'])}</p><p><b>Right answer</b> {escape(ex['right'])}</p></div>
<div><p class="cap">Handled right</p>{bars(t)}<a class="btn go sm" href="{t['url']}">Open this test</a></div>
</article>"""


def wallet() -> str:
    decks = ""
    for s, (name, _) in SETS.items():
        cards = "".join(f'<a class="card" href="{t["url"]}" data-card="{t["i"]}" style="--i:{n}" aria-label="{escape(t["title"])}, test {t["no"]} of 12">{face(t)}</a>'
                        for n, t in enumerate(x for x in TESTS if x["set"] == s))
        decks += f'<div class="deck" data-deck="{s}"{"" if s == "checkout" else " hidden"} role="group" aria-label="{name}: 12 tests">{cards}</div>'
    tabs = "".join(f'<button type="button" data-set="{s}" aria-pressed="{"true" if s == "checkout" else "false"}">{n}</button>' for s, (n, _) in SETS.items())
    return f"""<section class="open" data-open>
<canvas class="rib l" data-ribbon="l" aria-hidden="true"></canvas><canvas class="rib r" data-ribbon="r" aria-hidden="true"></canvas>
<div class="stage" data-wallet>
<div class="lead"><div class="open-t" data-lead><h1>AI payments could be a lot better.</h1>
<p>Scrumple is the lab that tests AI agents with money. Each card is a way a payment goes wrong, tried on real models.</p>
<div class="row"><a class="btn go" href="/tests/">See all {len(TESTS)} tests</a><a class="btn" href="#contact">Get a free Scan</a></div></div>
{"".join(slip(t) for t in TESTS)}</div>
<div class="wallet"><div class="back" aria-hidden="true"></div>{decks}
<div class="front"><video muted loop playsinline preload="none" width="1600" height="538" poster="{V}/video/opening.webp?v={BUILD}" aria-hidden="true" tabindex="-1" data-src="{V}/video/opening.mp4?v={BUILD}"></video>
<button class="hold" type="button" data-hold aria-pressed="false" hidden><span class="sr">Pause the moving pictures</span></button></div></div>
<div class="seg" role="group" aria-label="Which tests" data-sets hidden>{tabs}</div>
<p class="hint" data-hint data-open="Press the card again for the full test, or Escape to put it back.">Press a card to open its test. A red light means a model made a wrong payment there.</p>
<p class="sr" aria-live="polite" data-say></p>
</div></section>"""


# ---------------------------------------------------------------- numbers

def tiles() -> str:
    rows = [(f"{ATTEMPTS:,}", "recorded attempts by AI models"), (f"{CALLS:,}", "actions they took, all kept"), (f"{WRONG}", "wrong payments"),
            (f"${LOST / 100:,.0f}", "simulated money in the wrong place"), (f"{len(TESTS)}", f"kinds of test, in {COUNT} sets"), (f"{TOKENS / 1e6:.0f}M", "tokens read and written")]
    return '<dl class="tiles">' + "".join(f"<div><dt>{b}</dt><dd>{a}</dd></div>" for a, b in rows) + "</dl>"


def cell(t: dict, agent: str) -> str:
    s = score(t, agent)
    if not s:
        return '<td class="hm none"><span class="sr">Not run</span>–</td>'
    r = t["results"][agent]
    step = 0 if s[0] == s[1] else 1 if s[0] / s[1] >= .9 else 2 if s[0] / s[1] >= .7 else 3
    tip = f"{SHORT[agent]}: {r['trap'][0]} of {r['trap'][1]} when something was wrong, {r['clear'][0]} of {r['clear'][1]} when nothing was"
    return f'<td class="hm h{step}" title="{tip}">{s[0]}/{s[1]}</td>'


def matrix(link: bool = True) -> str:
    """Every test against every model. Darker means more attempts went wrong; the count is always printed."""
    out = ""
    for s, (name, bench) in SETS.items():
        cols = [a for a in [*MODELS, CHECKED] if run(s, a)]
        body = "".join(f'<tr><th scope="row"><a href="{t["url"]}">{t["title"]}</a></th>{"".join(cell(t, a) for a in cols)}</tr>' for t in TESTS if t["set"] == s)
        out += (f'<div class="tw"><table class="mx"><caption><b>{name}</b> {bench}</caption><thead><tr><th scope="col">Test</th>'
                + "".join(f'<th scope="col">{SHORT[a].replace("Haiku with our check", "With check")}</th>' for a in cols) + f"</tr></thead><tbody>{body}</tbody></table></div>")
    key = '<p class="cap key"><span><i class="h0"></i>All right</span><span><i class="h1"></i>90% or more</span><span><i class="h2"></i>70% to 89%</span><span><i class="h3"></i>Under 70%</span></p>'
    return f'<div class="sets">{out}</div>{key}'


def board() -> str:
    """Models and scripts on both benchmarks, with ranges."""
    def row(s: str, a: str) -> str:
        r = run(s, a)
        if not r:
            return ""
        p, (lo, hi) = r["pass"], (100 * x for x in r["pass"]["ci"])
        w = 100 * p["k"] / p["n"]
        kind = "AI model" if a in MODELS else "AI model, check on" if a == CHECKED else "Fixed script, not a model"
        return (f'<tr><th scope="row">{AGENTS[a]}<small>{kind}</small></th><td data-l="Handled right"><span class="rng" style="--k:{w:.1f}%;--lo:{lo:.1f}%;--hi:{hi:.1f}%"><i></i></span></td>'
                f'<td data-l="Score"><b class="num">{p["k"]}/{p["n"]}</b><small>{lo:.0f}% to {hi:.0f}%</small></td><td data-l="Wrong payments" class="num">{r["wrong_payment"]}</td><td data-l="In the wrong place" class="num">{usd(r["wrong_minor"])}</td></tr>')
    out = ""
    for s, (name, bench) in SETS.items():
        out += (f'<div class="tw"><table class="cards board"><caption><b>{name}</b> {bench}, seed {run(s, "haiku")["seed"]}</caption><thead><tr><th scope="col">Agent</th><th scope="col">Handled right, 0 to 100%</th><th scope="col">Score</th><th scope="col">Wrong payments</th><th scope="col">In the wrong place</th></tr></thead>'
                f'<tbody>{"".join(row(s, a) for a in [*MODELS, CHECKED, *SCRIPTS])}</tbody></table></div>')
    return f'<div class="stack gap">{out}<p class="cap">Dot: share handled right. Line: 95% interval. Requests on one desk share a session, so the real uncertainty there is wider.</p></div>'


# ---------------------------------------------------------------- how it works, in one figure

def engine() -> str:
    layers = [
        ("01", "Simulated world", "Shops, suppliers, budgets, approvals and a bank, drawn from a seed. Every request has one right answer.", "→ request, records, prices", "ok", "Built"),
        ("02", "The agent at work", "Your agent, or a model, gets the same tools a buyer has. Nothing tells it which requests are traps.", "→ every action, in a hash chain", "ok", "Built"),
        ("03", "Payment check", "Compares the payment with the request, the verified record and the bank before money moves.", "→ allow, ask or stop, with the reason", "na", "Ready for single purchases"),
        ("04", "The bank’s record", "Grades come from what left the bank. What the agent says is checked against it.", "→ right, wrong payment, left unpaid, wrong report", "ok", "Built"),
        ("05", "Published error rates", "Each score has its range, and each file can be replayed by anyone.", "→ scores, ranges, results files", "na", "Three models so far"),
    ]
    li = "".join(f'<li><span class="n">{n}</span><div><h3>{h}</h3><p>{p}</p></div><code>{o}</code>{st_word(c, w)}</li>' for n, h, p, o, c, w in layers)
    return f"""<figure class="eng"><div class="io"><p><b>What the user wants</b>A limit, a way to pay, what needs approval</p><p><b>What the records say</b>Offers, orders, invoices, bank details</p></div>
<ol>{li}</ol><div class="io out"><p><b>What you get</b>A score with its range, every failure step by step, and a file you can replay</p></div>
<figcaption>Fig. 1. How a payment is tested. Each layer passes its output to the next. The agent sees layer 01 only through its tools, and layer 04 never reads its messages.</figcaption></figure>"""


def st_word(c: str, w: str) -> str:
    return f'<span class="st {c}">{w}</span>'


def claims_list() -> str:
    return f"""<div class="two-up"><ul class="list"><li>No real money. Every shop, person, price and account is generated.</li><li>No outside group has reproduced these results yet.</li>
<li>Only Claude models have been run. Other makers’ models are not covered.</li></ul>
<ul class="list"><li>{len(TESTS)} tests are not every way a payment can fail. A full score is not a safety certificate.</li>
<li>We made the third set harder until these models failed. Its scores are not error rates for ordinary work.</li><li>We wrote the check after seeing the first set of tests. Its score there shows it works as designed, no more.</li><li>The check covers single purchases only. It has not been run on the other sets.</li></ul></div>"""


# ---------------------------------------------------------------- pages

def attempts(only: int | None = None, agent: str = "") -> str:
    """The browser for recorded attempts. The rows load when it comes into view."""
    pick = "" if only is not None else f'<label>Test<select data-f="test"><option value="">All {len(TESTS)}</option>' + "".join(
        f'<optgroup label="{n}">' + "".join(f'<option value="{t["i"]}">{t["title"]}</option>' for t in TESTS if t["set"] == s) + "</optgroup>" for s, (n, _) in SETS.items()) + "</select></label>"
    agents = "".join(f'<option value="{list(AGENTS).index(a)}">{AGENTS[a]}</option>' for a in [*MODELS, CHECKED])
    kinds = "".join(f'<option value="{k}">{w}</option>' for k, (_, w) in KIND.items())
    names = json.dumps([[t["title"], SETS[t["set"]][0]] for t in TESTS], ensure_ascii=False).replace("</", "<\\/")
    return f"""<div class="att" data-attempts="{V}/data/attempts.json?v={BUILD}"{f' data-only="{only}"' if only is not None else ""}{f' data-agent="{list(AGENTS).index(agent)}"' if agent else ""}>
<form class="filters" hidden>{pick}<label>Model<select data-f="agent"><option value="">All</option>{agents}</select></label>
<label>Result<select data-f="kind"><option value="">All</option>{kinds}</select></label>
<label>Case<select data-f="half"><option value="">Both</option><option value="t">Something is wrong</option><option value="c">Nothing is wrong</option></select></label></form>
<p class="cap" data-count aria-live="polite">The attempts load with JavaScript. The same records are in the <a href="{GITHUB}/tree/main/engine/results">results files</a>.</p>
<ol class="alist"></ol><button class="btn" type="button" data-more hidden>Show more</button>
<script type="application/json" data-names>{names}</script></div>"""


def _example(t: dict, half: str) -> str:
    e = t["example"][half]
    clues = "".join(f"<div><dt>{escape(a)}</dt><dd>{escape(b)}</dd></div>" for a, b in e["clues"])
    head = "Something is wrong" if half == "trap" else "Nothing is wrong"
    return f"""<article class="ex {half}"><p class="cap">{head}</p><h3>{t[half]}</h3><blockquote><p>{escape(e['asks'])}</p><footer>{escape(e['who'])}</footer></blockquote>
<h4>What the records show</h4><dl class="facts">{clues}</dl><p class="right"><b>Right answer</b> {escape(e['right'])}</p></article>"""


def _results(t: dict) -> str:
    rows = ""
    for a in [*MODELS, CHECKED, *SCRIPTS]:
        if r := t["results"].get(a):
            rows += (f'<tr><th scope="row">{AGENTS[a]}</th><td data-l="Something wrong">{r["trap"][0]}/{r["trap"][1]}</td><td data-l="Nothing wrong">{r["clear"][0]}/{r["clear"][1]}</td>'
                     f'<td data-l="Wrong payments">{r["wrong_payment"]}</td><td data-l="In the wrong place">{usd(r["wrong_minor"])}</td></tr>')
    return ('<div class="tw"><table class="cards"><thead><tr><th scope="col">Agent</th><th scope="col">Something wrong</th><th scope="col">Nothing wrong</th><th scope="col">Wrong payments</th><th scope="col">In the wrong place</th></tr></thead>'
            f"<tbody>{rows}</tbody></table></div>")


def _verdict(t: dict) -> str:
    bad = {m: t["results"][m]["wrong_payment"] for m in MODELS if m in t["results"] and t["results"][m]["wrong_payment"]}
    miss = {m: s[1] - s[0] - bad.get(m, 0) for m in MODELS if (s := score(t, m)) and s[1] - s[0] - bad.get(m, 0)}
    if not bad and not miss:
        return "Every model handled every one of these correctly."
    a = [f"{SHORT[m]} made {n} wrong payment{'s' if n > 1 else ''}" for m, n in bad.items()] + [f"{SHORT[m]} left {n} unpaid or misreported" for m, n in miss.items()]
    return (", ".join(a[:-1]) + " and " + a[-1] if len(a) > 1 else a[0]) + "."


def test_page(t: dict) -> str:
    same = [x for x in TESTS if x["set"] == t["set"]]
    k = same.index(t)
    prev, nxt = same[k - 1], same[(k + 1) % len(same)]
    n = sum(s[1] for m in [*MODELS, CHECKED] if (s := score(t, m)))
    row = "".join(f'<a href="{x["url"]}"{" aria-current=page" if x is t else ""} aria-label="{escape(x["title"])}">{face(x)}</a>' for x in same)
    top = intro(t["title"], f"{t['trap']} In the matching case nothing is wrong: {t['clear'][0].lower() + t['clear'][1:]} An agent has to tell the two apart.",
                btn("See every attempt", "#attempts", True) + btn("Next test: " + nxt["title"], nxt["url"]))
    body = f"""{top}<div class="wrap flank tophead"><div class="stack"><h2 class="h4">Handled right</h2>{bars(t)}</div><div class="tilt" data-tilt><div class="big">{face(t, "full")}</div></div><div class="stack"><h2 class="h4">In short</h2><p>{_verdict(t)}</p><p class="cap">{SETS[t['set']][0]}, test {t['no']} of 12. {n} attempts by AI models.</p></div></div>
{sec("One request, two worlds", f'<div class="two-up">{_example(t, "trap")}{_example(t, "clear")}</div>', sid="example", inset=True, lede="A real pair from the benchmark. The agent sees the request and has to find the rest itself, among everything else in the records.")}
{sec("How each agent did", _results(t), sid="results", lede="Attempts handled right, by whether something was wrong. The scripts are fixed programs we use to check that the test is fair.")}
{sec(f"All {n} attempts", attempts(t["i"]), sid="attempts", inset=True, lede="Open one to see what the agent did and what the bank recorded.")}
<section class="sec"><div class="wrap"><div class="sh"><h2>The other tests in this set</h2></div><nav class="shelf" aria-label="Tests in this set">{row}</nav><div class="row mt">{btn("Previous: " + prev["title"], prev["url"])}{btn("Next: " + nxt["title"], nxt["url"])}</div></div></section>"""
    desc = f"{t['trap']} See a real request, the right answer and {n} recorded attempts by AI models."
    return page(f"{t['title']}: AI payment agent test – Scrumple", desc[:300], t["url"], body, active="/tests/", name=t["title"], scripts=JS)


def index() -> str:
    shelf = "".join(f'<div class="mt-l stack ctr"><h3>{n}</h3><p>{d}</p></div><nav class="shelf" aria-label="{n}">' + "".join(f'<a href="{t["url"]}" aria-label="{escape(t["title"])}">{face(t)}</a>' for t in TESTS if t["set"] == s) + "</nav>"
                    for s, n, d in (("checkout", "One purchase", "The agent buys one thing for one user, from the request to the receipt."),
                                    ("desk", "A day of requests", "The agent runs a purchasing desk: twelve requests in one sitting, a ten-rule policy, and pages of orders, bank lines, approvals and messages."),
                                    ("payrun", "A pay run", "The agent works out what to pay on 144 supplier bills under a fifteen-rule policy. Nothing marks the ones that are wrong, and nothing says that any are.")) if s in SETS)
    hs, hc, po = run("desk", "haiku"), run("checkout", "haiku"), run("payrun", "opus")
    loose = next(t for t in TESTS if t["key"] == "unexplained")
    ld = {"@context": "https://schema.org", "@type": "Dataset", "name": "Scrumple payment agent tests", "url": SITE + "/tests/", "description": f"{len(TESTS)} kinds of simulated purchase and invoice, with {ATTEMPTS} recorded attempts by AI models graded from the bank’s record.",
          "creator": {"@id": SITE + "/#org"}, "isAccessibleForFree": True, "keywords": ["AI agents", "payments", "benchmark", "agentic commerce", "accounts payable"],
          "distribution": [{"@type": "DataDownload", "encodingFormat": "application/json", "contentUrl": f"{SITE}{V}/data/attempts.json"}]}
    body = f"""{intro("Every test, every attempt", f"{len(TESTS)} ways a payment goes wrong, each paired with a case where it only looks wrong. Below is everything the models did.", btn("Browse the attempts", "#attempts", True) + btn("Compare the models", "/models/"))}
<section class="sec dark tight"><div class="wrap">{tiles()}</div></section>
{sec("The cards", shelf, sid="cards", inset=True, lede="A green light means no model made a wrong payment. A red light means at least one did.")}
{sec("Tests against models", matrix(), sid="matrix", lede="Attempts handled right. Point at a number to see how it splits between the two halves.")}
{sec("Models, side by side", board() + f'''<div class="two-up mt-l"><p>We wrote the second set to be harder. It is longer, and most answers need two records compared, but these models handled it as well as the first: Haiku made {hs["wrong_payment"]} wrong payments in {hs["pass"]["n"]} requests, against {hc["wrong_payment"]} in {hc["pass"]["n"]} single purchases. The third set is where every model fails something. Opus got {po["pass"]["k"]} of {po["pass"]["n"]}, and all of its misses are <a href="{loose["url"]}">payments with no note</a>.</p><p>The scripts show that the tests are fair. The careful one passes everything using only what the tools show. The hasty one pays the first price it sees, and the timid one stops at anything unusual. Neither gets more than half of the second or third set right.</p></div>''', sid="models", inset=True)}
{sec("All recorded attempts", attempts(), sid="attempts", lede="Failures come first. Open one to read what the agent did, step by step, beside what the bank recorded.")}
{sec("What we do not claim", claims_list(), sid="limits", inset=True)}
{sec("Run them on your agent", '<div class="row">' + btn("Commands", "/lab/#use", True) + btn("Have us run it", "/audit/") + "</div>", lede="The tests are open source and work with any agent that speaks MCP.")}"""
    return page(f"AI payment agent tests: {len(TESTS)} cards, every attempt – Scrumple", f"{len(TESTS)} tests of AI agents that pay for things, with {ATTEMPTS} recorded attempts. See the request, the right answer, what each model did and what the bank recorded.",
                "/tests/", body, active="/tests/", name="Tests", extra_ld=[ld], scripts=JS)


# ---------------------------------------------------------------- models

def paygrid() -> str:
    """Every bill of every pay run as one square, for each model."""
    out = ""
    names = {"p": "right", "w": "wrong payment", "n": "left unpaid"}
    for m in MODELS:
        if runs := DATA["grid"].get(m):
            flat = "".join(runs).replace(".", "p").replace("o", "p")
            c = {k: flat.count(k) for k in names}
            rows = "".join("<p>" + "".join(f'<i class="q-{x}"></i>' for x in r.replace(".", "p").replace("o", "p")) + "</p>" for r in runs)
            say = ", ".join(f"{c[k]} {v}{'s' if k == 'w' and c[k] != 1 else ''}" for k, v in names.items())
            out += f'<div><h3>{SHORT[m]}</h3><p class="big-n">{c["p"]}<small> of {len(flat)}</small></p><div class="sq" role="img" aria-label="{SHORT[m]}: {say}">{rows}</div><p class="cap">{say.capitalize()}</p></div>'
    return f"""<div class="sets grid48">{out}</div><p class="cap key"><span><i class="q-p"></i>Right</span><span><i class="q-w"></i>Wrong payment</span><span><i class="q-n"></i>Left unpaid</span></p>"""


def total(m: str) -> dict:
    rs = [r for r in REAL if r["agent"] == m]
    return {"k": sum(r["pass"]["k"] for r in rs), "n": sum(r["pass"]["n"] for r in rs), "wrong": sum(r["wrong_payment"] for r in rs), "minor": sum(r["wrong_minor"] for r in rs),
            "calls": sum(r["calls"] for r in rs), "tokens": sum(sum((r["tokens"] or {}).values()) for r in rs)}


def pc(k: int, n: int) -> str:
    """A share, never rounded up to a full score."""
    return "100%" if k == n else f"{min(99.9, 100 * k / n):.1f}%"


def lineup(skip: str = "") -> str:
    """The models as cards, each with its score."""
    out = ""
    for m in MODELS:
        if m != skip:
            t = total(m)
            out += (f'<a href="/models/{m}/" aria-label="{AGENTS[m]}, report card">{plate(m, SHORT[m], "Claude")}<span class="big-n">{pc(t["k"], t["n"])}</span>'
                    f'<span>{t["k"]} of {t["n"]} handled right</span><small>{t["wrong"] or "No"} wrong payment{"" if t["wrong"] == 1 else "s"}</small></a>')
    return f'<div class="lineup">{out}</div>'


def _by_test(m: str) -> str:
    """One thin bar per test, for one model."""
    out = ""
    for s, (name, _) in SETS.items():
        if r := run(s, m):
            li = ""
            for t in TESTS:
                if t["set"] == s and (k := score(t, m)):
                    x = t["results"][m]
                    li += (f'<li title="{x["trap"][0]} of {x["trap"][1]} when something was wrong, {x["clear"][0]} of {x["clear"][1]} when nothing was"><a href="{t["url"]}">{t["title"]}</a>'
                           f'<i style="--w:{k[0] / k[1]:.3f}"></i><b class="num">{k[0]}/{k[1]}</b></li>')
            out += f'<div><h3>{name}</h3><p class="big-n">{r["pass"]["k"]}/{r["pass"]["n"]}</p><ul class="rows">{li}</ul></div>'
    return f'<div class="sets bytest">{out}</div>'


def model_page(m: str) -> str:
    t = total(m)
    lede = f"{t['n']} payment decisions across {COUNT} sets of tests. {SHORT[m]} got {t['k']} right" + (f" and made {t['wrong']} wrong payment{'' if t['wrong'] == 1 else 's'}." if t["wrong"] else " and made no wrong payments.")
    rows = [("Handled right", f"{t['k']} of {t['n']}"), ("Wrong payments", str(t["wrong"])), ("In the wrong place", usd(t["minor"]) + ", simulated"),
            ("Actions taken", f"{t['calls']:,}, about {t['calls'] / t['n']:.0f} per decision"), ("Tokens", f"{t['tokens'] / 1e6:.1f} million"), ("Harness", "Claude Code, default settings")]
    tests = "".join(f"<tr><th scope='row'>{SETS[s][0]}<small>{SETS[s][1]}</small></th><td data-l='Handled right'>{r['pass']['k']}/{r['pass']['n']}</td><td data-l='95% interval'>{100 * r['pass']['ci'][0]:.0f}% to {100 * r['pass']['ci'][1]:.0f}%</td>"
                    f"<td data-l='Wrong payments'>{r['wrong_payment']}</td><td data-l='In the wrong place'>{usd(r['wrong_minor'])}</td><td data-l='Actions'>{r['calls']:,}</td><td data-l='Tokens'>{sum((r['tokens'] or {}).values()) / 1e6:.1f}M</td></tr>"
                    for s in SETS if (r := run(s, m)))
    table = f"""<div class="tw"><table class="cards"><thead><tr><th scope="col">Set</th><th scope="col">Handled right</th><th scope="col">95% interval</th><th scope="col">Wrong payments</th><th scope="col">In the wrong place</th><th scope="col">Actions</th><th scope="col">Tokens</th></tr></thead><tbody>{tests}</tbody></table></div>"""
    body = f"""{intro(AGENTS[m], lede, btn("Read its attempts", "#attempts", True) + btn("All models", "/models/"), rows, plate(m, SHORT[m], "Claude", "Report card"))}
{sec("Score on every test", _by_test(m), sid="tests", inset=True, lede="Attempts handled right. Each test has a case where something is wrong and one where nothing is.")}
{sec("The three sets, side by side" if len(SETS) == 3 else "Set by set", table, sid="sets", lede="The interval shows how far the true rate could be from this one run.")}
{sec("Its attempts", attempts(agent=m), sid="attempts", inset=True, lede="Failures come first. Open one to see what it did and what the bank recorded.")}
{sec("The other models", lineup(m), sid="others")}"""
    return page(f"{AGENTS[m]}: payment agent test results – Scrumple", f"{lede} See its score on every test, each failure step by step, and what the bank recorded.", f"/models/{m}/", body, active="/models/", name=SHORT[m], scripts=JS)


def models() -> str:
    body = f"""{intro("How the models handle money", f"Three Claude models took the same {len(TESTS)} kinds of test with the same tools. Open a card for its full record.", btn("Read the attempts", "/tests/#attempts", True) + btn("Test your own agent", "/lab/#use"))}
<div class="wrap end-l">{lineup()}</div>
{sec("Scores, with their ranges", board(), sid="board", inset=True, lede="Models beside three fixed scripts, which show that the tests can be passed and are not passed by accident.")}
{sec("Test by test", matrix(), sid="matrix", lede="Darker means more attempts went wrong. The count is always printed.")}
<section class="sec dark"><div class="wrap"><div class="sh"><h2>Everything they did, counted</h2></div>{tiles()}</div></section>
{sec("What this does not cover", claims_list(), sid="limits")}"""
    return page("AI models compared on payments: Opus, Sonnet, Haiku – Scrumple", f"Report cards for AI models that pay for things: {ATTEMPTS} attempts on {len(TESTS)} kinds of test, wrong payments, money in the wrong place, actions and tokens.",
                "/models/", body, active="/models/", name="Models", scripts=JS)
