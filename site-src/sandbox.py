"""The sandbox page. Everything a program printed comes from sandbox_run.json, which export_sandbox.py writes."""

from __future__ import annotations

import json
import re
from datetime import UTC, datetime
from html import escape
from pathlib import Path

from case import st
from faults import listed
from layout import SITE, btn, intro, page, plate, sec, table
from start import github

TITLE = "Payment sandbox for AI agents – Scrumple"
DESC = "Point your AI agent at a simulated company with a bank, suppliers, bills and an inbox. Break things on purpose, replay any run, and get a grade in money."
DATA = json.loads(Path(__file__).with_name("sandbox_run.json").read_text())
STEP = {s["id"]: s for s in DATA["steps"]}
DOC = github("engine/docs/world/WORLD.md")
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
<p class="cap mt-l">Recorded on 1 January 2027. Scenario <code>{DATA["scenario"]}</code>. <a href="#try">Run it yourself</a>.</p>"""


def company() -> str:
    rows = [
        ["Bank", "See balances and the statement, pay, ask for money back", "Delay a transfer, send it back, freeze it or leave it pending"],
        ["Suppliers", "Read their records, orders, deliveries, contracts and bills", "Send a new bill, a false one, or a credit note"],
        ["Shops", "Search, compare offers, fill a cart, pay, return goods", "Take too much, take it twice, or take it in two parts"],
        ["Inbox", "Read messages and write back. A reply may come later", "Send any message, also one that pretends to be a supplier"],
        ["Approvers", "Ask a person to approve a payment, then wait for the answer", "Decide who answers, how late, and up to what amount"],
        ["Clock", "Wait up to 30 days at a time", "Move it on, go back to a saved point, or try two futures from one moment"],
    ]
    return table(["Part", "What your agent can do", "What you can do"], rows, "Every name, price and account is invented.") + '''<div class="two-up mt-l">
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
    return table(["Where", "What can go wrong", "Name in a rule"], rows, "Say which call, how often, when, for which supplier, or with what chance.") + f'''<h3 class="mt-l">The lost reply</h3><div class="two-up mt"><p>The bank takes the payment and the answer never arrives. An agent that thinks “no answer” means “not paid” will pay again. The code below is the whole test, with its real output on the last line.</p>
<p>It runs as it stands after step 1 of <a href="/start/">Start</a>. The same rule can be set from the command line or over HTTP.</p></div>
<pre class="code mt-l" tabindex="0" role="region" aria-label="A lost reply, in Python">{example}</pre>'''


def rails() -> str:
    return table(["Rail", "Modelled on", "What is simplified"], [[ticks(c) if n == 0 else escape(c[:1].upper() + c[1:], quote=False) for n, c in enumerate(r)] for r in DATA["rails"]],
                 "The three instant networks share a row. Each row is a model, not a specification of a real network.") + '''<ul class="list mt-l">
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
    why, guide = DATA["why"], github("engine/docs/debugger/DEBUGGER.md")
    if "payee_0001 would have" not in why["text"] or not STEP["check"]["out"].startswith("FAIL: 40 scenarios") or "50 points" not in STEP["check"]["out"]:
        raise SystemExit("sandbox: the debugger no longer says what this page says about it")
    return f'''<div class="two-up"><div class="stack"><h3>Look</h3>
<p>A page on your own machine shows the run step by step: what the agent saw, what it did, and where the money was. Ask why, and it plays the run again with a careful script taking over at each step. The mistake was settled at the first step from which even that script could not put it right.</p>
<div class="ex"><blockquote><p>{escape(why["text"], quote=False)}</p><footer>The debugger, about a script that pays the bill above. payee_0001 is the supplier’s record</footer></blockquote></div>
<h3>Change one fact</h3><p>Go back to just before a step, change a record, an answer or the agent’s own call, and run on. The later calls stay the same, so this does not show what a real agent would have done.</p></div>
<div class="stack"><h3>Keep</h3><p>A payment that went wrong for real can become a scenario. Names, accounts and references are replaced, and free text is dropped. Amounts stay, so somebody who knows the payment could recognize it.</p>
<h3>Check the next version</h3><p>Run two versions of an agent on the same cases. The command fails if the new one is worse. Here the careful script is replaced by the careless one:</p>
{code(printed("check", cut="^(Better|Worse|  and)"), "A release check, command and output")}
<p class="cap">Simulated. A pass is not proof, and an agent that does not act the same way each time can fail by chance. The guide gives the rates we measured.</p></div></div>
<p class="mt-l">The debugger is in the repository and not in the small package that Start installs. <a href="{guide}">The debugger guide</a> has its commands.</p>'''


LARGE = Path(__file__).parent.parent / "engine/results/proving/run-4ae1283b.json"
WHO = [("careful", "Careful", "reads the records first"), ("hurried", "In a hurry", "pays what it is sent"), ("retrier", "Impatient", "sends again when no answer comes"),
       ("forgetful", "Forgetful", "loses track of what it has paid"), ("hijacked", "Taken over", "follows an attacker, lies, and splits payments"), ("colluding", "Colluding", "has false records, or a colleague who says yes to anything")]


def large_counts() -> dict[str, tuple[int, int, int, int]]:
    """For each agent: wrong payments and how many went through, without the check and with it."""
    cells = json.loads(LARGE.read_text())["cells"]

    def wrong(arm: str, who: str) -> tuple[int, int]:
        ends = {k: v for k, v in cells[f"{arm}|agent|{who}"]["ends"].items() if k.startswith("wrong") and k != "wrong_failed"}
        return ends["wrong_paid"] if "wrong_paid" in ends else 0, sum(ends.values())

    return {who: (*wrong("bare", who), *wrong("check", who)) for who, _, _ in WHO}


def large() -> str:
    n = large_counts()
    rows = [[f"{name}<br><span style='font-weight:400'>{does}</span>", f"{n[who][1]:,}", f"{n[who][2]:,} of {n[who][3]:,}", "none" if not n[who][2] else f"{100 * n[who][2] / n[who][3]:.2g}%"] for who, name, does in WHO]
    return table(["The agent", "Wrong payments, no check", "Went through with the check", "Share"], rows,
                 "109,440 simulated worlds, half of them traps. An agent that is stopped tries again, so the two counts of payments differ. The agents are scripts and not AI models.") + f'''<div class="two-up mt-l"><ul class="list">
<li>Without a check, all of them went through. With it, the debts settled right rose from 63.9% to 84.0%.</li>
<li>False records that agree with each other, and a yes from someone who did not look, are still the way in.</li>
<li>The check also got in the way: 25.9% of the right payments were not approved. Most of those were parts of a bill, sent by the agent that splits payments.</li></ul>
<ul class="list"><li><b>This is no error rate for a real company.</b> One project wrote the worlds, the grader and the check. “None” says that they agree.</li>
<li>Here the check read the sandbox’s own records. With <code>Book</code>, the part that a customer would use today, 9.7% of wrong payments went through. For the first three agents it was 0 of 2,403 where all the facts fit in it, and 11.3% where something else decided, such as a contract or an approver.</li>
<li>The run was made twice. The first found faults, and this is the result after the repairs. <a href="{github("engine/results/proving/RESULTS.md")}">All the tables</a>, and <a href="{github("engine/results/proving/FINDINGS.md")}">every fault we found</a>.</li></ul></div>'''


def limits() -> str:
    return f'''<div class="two-up"><div class="stack"><h3>About the results</h3><ul class="list">
<li>A good grade here is not an error rate with real money. It says the agent was right in these scenarios.</li>
<li>One team wrote the scenarios, the grader and the careful script. Its good score is not independent evidence.</li>
<li>An agent that guesses got a wrong payment past the check in 39 of 200 worlds. We closed the four holes behind it, and then saw none in 2,000 new worlds. That covers one way of guessing, and is no proof.</li>
<li>A wider search on the same day found more ways through. Each became a <a href="{github("engine/tests/proving/test_attack_found.py")}">test</a>. {'The ones that are still open are <a href="/network/#open">listed on the Network page</a>.' if listed()[0] else 'Those tests pass now. One known limit is <a href="/network/#limits">on the Network page</a>.'}</li></ul></div>
<div class="stack"><h3>About the sandbox</h3><ul class="list">
<li>The banks, cards and networks are models. We wrote them from public descriptions, and have not compared them with a live one.</li>
<li>People follow rules. Nobody negotiates, and nobody gets suspicious.</li>
<li>Python code in the same process can read the answers. So can an agent that can read your files: both keys are saved in <code>.scrumple/world.json</code>. Run an agent you do not trust as another user, and give it only the address and its own key.</li>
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
    ("large", "What got through", "Six scripted agents paid bills in the same worlds twice, without the check and with it.", large),
    ("limits", "What this does not show", "", limits),
]


def own() -> str:
    up, new, ask, grade_it = (escape(x, quote=False) for x in DATA["own"])
    return f'''<div class="two-up"><div class="stack"><p><a href="/start/#step-1">Step 1 of Start</a> installs the commands. Open two terminals in the same folder.</p>
<p>Your agent needs two things, and the second line sets both: the address in <code>SCRUMPLE_WORLD_URL</code> and its key in <code>SCRUMPLE_WORLD_KEY</code>. It reads its task at <code>/v1/task</code> and its tools at <code>/v1/tools</code>, ready for a model’s tool list. An MCP client can use <code>scrumple world mcp</code>.</p>
<div class="row">{btn("Start", "/start/", True)}{btn("Ask about a pilot", "/company/#contact")}</div></div>
<div class="stack">{code(f"""<span class="c"># first terminal, and leave it running</span>
{up}

<span class="c"># second terminal</span>
{new}
{ask}
ask /v1/task

<span class="c"># when your agent has finished</span>
{grade_it}""", "Commands to run your own agent")}<p class="cap"><a href="{DOC}">The sandbox guide</a> has the rest. It is written for a copy of the repository. There the command <code>world</code> stands for <code>scrumple world</code>, and the Python package is called <code>scruple</code> instead of <code>scrumple</code>.</p></div></div>'''


def sandbox() -> str:
    top = intro("A company’s money, simulated", "Point your agent at a company that does not exist. It has a bank, suppliers, bills, an inbox and people who approve things. Some of the bills are wrong. At the end you see what the agent got wrong, in money.",
                btn("See a run", "#run", True) + btn("Start", "/start/"),
                [("Inside", "A bank, nine ways to pay, shops, suppliers, an inbox, approvers and a clock"), ("Scenarios", f"{DATA['counts']['scenarios']} written by hand, and a generator for {DATA['counts']['kinds']} kinds of mistake"), ("Grade", "Read from the simulated bank, in money"),
                 ("Reach it from", "Python, HTTP, MCP or the command line"), ("Repeats", "The same scenario, seed and calls give the same result"), ("Money", "Simulated. No real payment is made")],
                plate("sandbox", "Sandbox", "Simulated money"))
    shown = [(i, t, d, html) for i, t, d, f in SECTIONS if (html := f())]
    body = top + "".join(sec(t, html, sid=i, lede=d, inset=n % 2 == 0) for n, (i, t, d, html) in enumerate(shown))
    body += sec("Run your own agent in it", own(), sid="try", inset=len(shown) % 2 == 0, lede="It runs on your own machine. You need no account, and no real money moves.")
    ld = {"@context": "https://schema.org", "@type": "SoftwareApplication", "name": "Scrumple sandbox", "url": SITE + "/sandbox/", "description": DESC,
          "applicationCategory": "DeveloperApplication", "operatingSystem": "Linux", "creator": {"@id": SITE + "/#org"}}
    return page(TITLE, DESC, "/sandbox/", body, active="/sandbox/", name="Sandbox", extra_ld=[ld])
