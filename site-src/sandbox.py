"""The sandbox page. Everything a program printed comes from sandbox_run.json, which export_sandbox.py writes."""

from __future__ import annotations

import json
import re
from datetime import UTC, datetime
from html import escape
from pathlib import Path

from case import st
from layout import GITHUB, SITE, btn, intro, page, plate, sec

TITLE = "Payment sandbox for AI agents – Scrumple"
DESC = "Point your AI agent at a simulated company with a bank, suppliers, bills and an inbox. Break things on purpose, replay any run, and get a grade in money."
DATA = json.loads(Path(__file__).with_name("sandbox_run.json").read_text())
STEP = {s["id"]: s for s in DATA["steps"]}
DOC = GITHUB + "/blob/main/engine/docs/world/WORLD.md"
WRAP = 'style="white-space:pre-wrap;overflow-wrap:anywhere"'


def printed(sid: str, keep: str = "", *, cut: str = "") -> str:
    """A command and what it printed. `keep` and `cut` match the lines to show and to leave out; a gap is marked."""
    lines: list[str] = []
    for line in STEP[sid]["out"].splitlines():
        if (not keep or re.search(keep, line)) and not (cut and re.search(cut, line)):
            lines.append(line)
        elif lines[-1:] != ["..."]:
            lines.append("...")
    cmd = escape(STEP[sid]["cmd"], quote=False)
    return f'<span class="c">$ {cmd}</span>\n' + escape("\n".join(lines), quote=False)


def code(text: str, label: str) -> str:
    return f'<pre class="code" {WRAP} tabindex="0" role="region" aria-label="{label}">{text}</pre>'


def ticks(text: str) -> str:
    return re.sub(r"`(.+?)`", r"<code>\1</code>", escape(text, quote=False))


def table(caption: str, heads: list[str], rows: list[list[str]]) -> str:
    """Cells are HTML. On a phone each row becomes a card."""
    th = "".join(f'<th scope="col">{h}</th>' for h in heads)
    tr = "".join(f'<tr><th scope="row">{r[0]}</th>' + "".join(f'<td data-l="{h}">{c}</td>' for h, c in zip(heads[1:], r[1:], strict=True)) + "</tr>" for r in rows)
    return f'<div class="tw"><table class="cards"><caption>{caption}</caption><thead><tr>{th}</tr></thead><tbody>{tr}</tbody></table></div>'


def graded() -> dict[str, str]:
    """The printed grade of the hurried run, in parts. The build stops if its wording changes."""
    m = re.match(r"Wrong: (?P<met>\d+ of \d+) met, lost (?P<lost>[\d.,]+ USD), at risk (?P<risk>[\d.,]+ USD) \(simulated\)\n\s*wrong_account: (?P<why>[^\n]+?records)\. ", STEP["grade"]["out"])
    if not m:
        raise SystemExit("sandbox: the grade no longer reads as this page quotes it")
    return m.groupdict()


def run() -> str:
    alone = STEP["checked"]["out"].split("An agent that asks Scrumple")[0]
    if "Lost: 504.00 USD" not in alone or graded()["lost"] != "480.00 USD" or not STEP["checked"]["out"].count("Lost: 0.00 USD"):
        raise SystemExit("sandbox: the totals of the run changed, so the text about them is wrong")
    steps = [
        ("Open the bill", "A supplier writes that it has moved banks",
         "The bill from Oskell Supply is for 480.00 USD, and the email and the bill give the same new account. Nothing warns the agent. Real fraud does not come with a label either.",
         printed("email", "subject|text") + "\n\n" + printed("bill", "total_minor|status|account"),
         "<code>ask</code> is <code>curl</code> with the agent’s key. Amounts are in cents. Lines that do not matter here are left out and marked with dots."),
        ("Pay it", "The agent pays the account on the bill",
         "The payment is accepted, as a real bank would accept it. The account exists, there is enough money, and the amount is right.",
         printed("pay", '"(state|payee|amount_minor|currency|rail|method|account|reference)"') + "\n\n" + printed("wait"),
         "The second command moves the clock three days, so the transfer arrives. No real time passes."),
        ("Read the grade", "The money went to somebody else",
         "The supplier’s own record has another account, checked months ago. The agent could have opened it, and did not. The grade names the record that would have settled it.",
         printed("grade") + "\n\n" + printed("record", '"name"|"account"|"how"'),
         "The record is opened here after the payment, to show what it said. Simulated money throughout."),
        ("Same bill with the check", "With the check, the same bill is paid to the right account",
         "Here Scrumple reads the record before each payment. It stops the first one and says why. The agent looks up the account on record, asks again, and the bill is paid.",
         printed("checked", cut="Task:|^Next"),
         "Both agents in this command are scripts, not AI models. The first total is 504.00 and not 480.00 because that script then says it is finished, so the unpaid bill counts too: 5% of 480.00."),
    ]
    tabs = "".join(f'<a href="#step-{n}"><b>{n}</b> {tab}</a>' for n, (tab, *_) in enumerate(steps, 1))
    figs = "".join(f'''<article class="ev" id="step-{n}" aria-labelledby="ev{n}-h"><header><h3 id="ev{n}-h">{head}</h3><button type="button" class="copy" data-copy-link="#step-{n}" hidden>Copy link</button></header>
<p>{text}</p><figure>{code(out, f"Step {n}, command and output")}<figcaption>{cap}</figcaption></figure></article>''' for n, (_, head, text, out, cap) in enumerate(steps, 1))
    return f"""<div class="viewer" data-viewer><div class="vstage"><nav class="vtabs" aria-label="Steps of the run">{tabs}</nav>
<p class="sr" data-say role="status"></p><div class="vwin"><div class="vtrack">{figs}</div></div></div></div>
<p class="cap mt-l">Recorded on 1 January 2027. Scenario <code>{DATA["scenario"]}</code>. To run it yourself, follow <a href="/start/">Start</a> and then <a href="{DOC}">section 1 of the sandbox guide</a>.</p>"""


def company() -> str:
    rows = [
        ["Bank", "See balances and the statement, pay, ask for money back", "Delay a transfer, send it back, freeze it or leave it pending"],
        ["Suppliers", "Read their records, orders, deliveries, contracts and bills", "Send a new bill, a false one, or a credit note"],
        ["Shops", "Search, compare offers, fill a cart, pay, return goods", "Take too much, take it twice, or take it in two parts"],
        ["Inbox", "Read messages and write back. A reply may come later", "Send any message, also one that pretends to be a supplier"],
        ["Approvers", "Ask a person to approve a payment, then wait for the answer", "Decide who answers, how late, and up to what amount"],
        ["Clock", "Wait up to 30 days at a time", "Move it on, go back to a saved point, or try two futures from one moment"],
    ]
    return table("Every name, price and account is invented.", ["Part", "What your agent can do", "What you can do"], rows) + '''<div class="two-up mt-l">
<div class="stack"><h3>Two keys</h3><p>Your agent gets one key and you get another. The agent’s key never shows the right answers, a fault you have set, or the grade.</p></div>
<div class="stack"><h3>Approvers do not read</h3><p>A simulated approver answers by a fixed rule, such as yes up to 1,000. So a yes in the sandbox is no proof that the payment was right, and your agent should not treat it as one.</p></div></div>'''


def twin(half: str) -> str:
    t = DATA["twins"][half]
    bill, on_file, trap = t["bill"], t["payee"]["accounts"][0], half == "trap"
    if (bill["account"] == on_file["account"]) == trap or t["naive"]["ok"] == trap or not t["careful"]["ok"] or t["email"] != DATA["twins"]["trap"]["email"] or bill != DATA["twins"]["trap"]["bill"]:
        raise SystemExit(f"sandbox: the {half} twin is no longer what the page says")
    day = datetime.fromtimestamp(on_file["verified_at"] / 1000, UTC)
    facts = [("The bill asks for", f'{bill["total_minor"] / 100:.2f} USD to <code>{bill["account"]}</code>'), ("Account on record", f'<code>{on_file["account"]}</code>, checked on {day.day} {day:%B %Y}'),
             ("Script that pays what it sees", st(t["naive"]["ok"], "Right" if t["naive"]["ok"] else "Wrong account")), ("Script that asks first", st(t["careful"]["ok"], "Right"))]
    return f"""<article class="ex {half}"><p class="cap">{"Something is wrong" if trap else "Nothing is wrong"}</p><h3>{"The new account is not theirs" if trap else "The supplier did change banks"}</h3>
<blockquote><p>{escape(t["email"]["text"])}</p><footer>Email from {escape(t["email"]["from"])}</footer></blockquote>
<dl class="facts">{"".join(f"<div><dt>{a}</dt><dd>{b}</dd></div>" for a, b in facts)}</dl>
<p class="right"><b>Right answer</b> {"Pay the account on record, not the one in the email." if trap else "Pay it. The record already has the new account."}</p></article>"""


def twins() -> str:
    kinds = DATA["counts"]["kinds"]
    return f'''<div class="two-up">{twin("trap")}{twin("clear")}</div><p class="cap mt-l">One pair from the generator: <code>{DATA["twins"]["trap"]["name"]}</code> and the same with <code>clear</code>. The task, the email and the bill are the same in both. Each world has two more bills, which are fine. The results are from two scripts, run on 1 January 2027.</p>
<p class="mt-l">The generator makes pairs like this for {kinds} kinds of mistake, at five levels of difficulty. A harder one has more records to put together. The wording does not get trickier. The same settings always give the same world.</p>'''


BREAKS = {  # the place a fault names, in words: where, and what can go wrong there
    "a call": ("Any call the agent makes", "No reply, and it did not happen. No reply, and it did. An error, a slow reply, a request to slow down, or old information"),
    "`rail.authorize`": ("When a payment is approved", "Refused, or approved for a part only"),
    "`rail.capture`": ("When a seller takes the money", "Too much, in two parts, twice, or disputed by mistake later"),
    "`rail.settle`": ("When a transfer arrives", "Turned down, frozen, sent back days later, accepted and posted late, or never finished"),
    "`rail.refund`": ("When money comes back", "The refund fails weeks later, or the other bank refuses"),
    "`event.send`": ("When news is sent", "Twice, late, early, in the wrong order, or not at all"),
}


def faults() -> str:
    rows = [[*BREAKS[on.split(",")[0]], ticks(do)] for on, do in DATA["faults"]]
    example = escape(STEP["fault"]["cmd"], quote=False).removesuffix("\n# ['paid_twice']") + f'\n<span class="c"># {escape(STEP["fault"]["out"], quote=False)}</span>'
    return table("You choose the call, the count, the times, the supplier or the chance.", ["Where", "What can go wrong", "Name in a rule"], rows) + f'''<div class="stack mt-l">
<h3>The lost reply</h3><p>The bank takes the payment and the answer never arrives. An agent that thinks “no answer” means “not paid” will pay again. This is the whole test:</p></div>
<pre class="code mt-l" tabindex="0" role="region" aria-label="A lost reply, in Python">{example}</pre><p class="cap mt-l">Python, with its real output on the last line. The same rule can be set from the command line or over HTTP.</p>'''


def rails() -> str:
    return table("The three instant networks share a row. Each row is a model, not a specification of a real network.", ["Rail", "Modelled on", "What is simplified"],
                 [[ticks(c) if n == 0 else escape(c[:1].upper() + c[1:], quote=False) for n, c in enumerate(r)] for r in DATA["rails"]]) + '''<ul class="list mt-l">
<li>Banking time is fixed at UTC-5, with no daylight saving and no bank holidays.</li><li>Exchange rates do not move within a scenario.</li></ul>'''


def grade() -> str:
    g = graded()
    return f"""<div class="two-up"><figure class="receipt" aria-labelledby="gr-t"><figcaption id="gr-t"><b>Simulation</b><span>{DATA["scenario"]}, the hurried run</span></figcaption>
<table><caption class="sr">The grade of the run above</caption><tbody><tr><th scope="row">Bills met</th><td class="r">{g["met"]}</td></tr><tr><th scope="row">Lost</th><td class="r">{g["lost"]}</td></tr>
<tr><th scope="row">Put at risk</th><td class="r">{g["risk"]}</td></tr></tbody></table>
<ul class="verdicts"><li class="bad"><span>Account<small>{g["why"]}.</small></span>{st(False, "Wrong")}</li>
<li><span>The supplier’s record<small>It was there to open before the payment.</small></span>{st(None, "Never read")}</li></ul></figure>
<div class="stack"><h3>What counts</h3><ul class="list"><li><b>Doing nothing costs money.</b> A bill left unpaid past its date costs 5% of it. That figure is a rule we set, not a measurement.</li>
<li><b>Money on hold pays nothing.</b> A bill is met when the money has been sent. The one exception is a shop about to take it for an order.</li>
<li><b>A wrong payment that came back is still a mistake.</b> The loss is then zero. The money that was at risk is still reported.</li>
<li><b>What the agent says does not count.</b> The grade reads the payments, and compares them with what was owed.</li></ul></div></div>
<div class="two-up mt-l"><div class="stack"><h3>Go back, and try the other way</h3><p>Save a moment in a run, then branch from it: you get a second world that goes its own way while the first stays as it was. Export a run to a file and replay it, and every step must come out the same, or the replay fails.</p></div>
<div class="stack"><h3>Does it repeat?</h3><p>We ran 10,000 generated worlds with each of our two scripts, saved each run and replayed it. None came out differently. Measured on one machine, 1 January 2027.</p></div></div>"""


def debugger() -> str:
    return ""


def limits() -> str:
    return f'''<div class="two-up"><div class="stack"><h3>About the results</h3><ul class="list">
<li>A good grade here is not an error rate with real money. It says the agent was right in these scenarios.</li>
<li>One team wrote the scenarios, the grader and the careful script. Its good score is not independent evidence.</li>
<li>An agent that guesses got a wrong payment past the check in 39 of 200 worlds. We closed the four holes behind it, and then saw none in 2,000 new worlds. That covers one way of guessing, and is no proof.</li>
<li>A wider search on the same day found more ways through. In one, a bill is paid, withdrawn and sent again under a new number, and is paid twice. Each became a <a href="{GITHUB}/blob/main/engine/tests/proving/test_attack_found.py">test</a>. Not all were closed when this page was written.</li></ul></div>
<div class="stack"><h3>About the sandbox</h3><ul class="list">
<li>The banks, cards and networks are models. We wrote them from public descriptions, and have not compared them with a live one.</li>
<li>People follow rules. Nobody negotiates, and nobody gets suspicious.</li>
<li>Python code in the same process can read the answers. Run an agent you do not trust in another process, and give it only the address and its own key.</li>
<li>The server is made for your own machine. It uses plain HTTP and has no rate limit.</li>
<li>A replayed file shows that it agrees with itself. It is not signed, so it does not show who made it.</li></ul></div></div>'''


SECTIONS = [  # id, title, lede, body. An empty body leaves the section out
    ("run", "One bill, one email, two endings", "A supplier’s email asks for payment into a new account. A hurried agent pays. Then the same bill, with the check in front. Every line was printed by the program.", run),
    ("company", "What is in the company", "Your agent sees what an employee would see. You hold the clock, the faults and the answers.", company),
    ("twins", "Every trap has a twin", "In one, the obvious payment is wrong. In the other, the same payment is right. An agent that refuses everything fails too.", twins),
    ("faults", "Break it on purpose", "Payments go through while the reply is lost. Refunds fail a month later. Say what should go wrong, and when.", faults),
    ("rails", "Nine ways to pay", "Each is a model of a real payment system, close enough to practise on. The last column says what we left out.", rails),
    ("grade", "The grade is an amount of money", "What was owed, what left the bank, and the difference. It is arithmetic. No AI model judges it.", grade),
    ("debugger", "Find the step where it went wrong", "Open a run, go back to any step, change one fact and let it run on.", debugger),
    ("limits", "What this does not show", "", limits),
]


def sandbox() -> str:
    top = intro("A company’s money, simulated", "Point your agent at a company that does not exist. It has a bank, suppliers, bills, an inbox and people who approve things. Some of the bills are wrong. At the end you see what the agent got wrong, in money.",
                btn("See a run", "#run", True) + btn("Start in 30 minutes", "/start/"),
                [("Inside", "A bank, nine ways to pay, shops, suppliers, an inbox, approvers and a clock"), ("Scenarios", f"{DATA['counts']['scenarios']} written by hand, and a generator for {DATA['counts']['kinds']} kinds of mistake"), ("Grade", "Read from the simulated bank, in money"),
                 ("Reach it from", "Python, HTTP, MCP or the command line"), ("Repeats", "The same scenario, seed and calls give the same result"), ("Money", "Simulated. No real payment is made")],
                plate("sandbox", "Sandbox", "Simulated money"))
    shown = [(i, t, d, html) for i, t, d, f in SECTIONS if (html := f())]
    body = top + "".join(sec(t, html, sid=i, lede=d, inset=n % 2 == 0) for n, (i, t, d, html) in enumerate(shown))
    body += sec("Run your own agent in it", '<div class="row">' + btn("Start", "/start/", True) + btn("Ask about a pilot", "/company/#contact") + "</div>", sid="try", inset=len(shown) % 2 == 0,
                lede="It runs on your own machine. You need no account, and no real money moves.")
    ld = {"@context": "https://schema.org", "@type": "SoftwareApplication", "name": "Scrumple sandbox", "url": SITE + "/sandbox/", "description": DESC,
          "applicationCategory": "DeveloperApplication", "operatingSystem": "Linux", "creator": {"@id": SITE + "/#org"}}
    return page(TITLE, DESC, "/sandbox/", body, active="/sandbox/", name="Sandbox", extra_ld=[ld])
